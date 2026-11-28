"""Idempotent, versioned projection of Activity/Challenge events into DynamoDB (ADR-008).

Reliability design (at-least-once, unordered delivery):

1. **Authoritative entity state is versioned.** A closed occurrence ("fact") is written with a
   conditional put that only succeeds when
   the stored ``state_version`` is lower; challenges and participations use ``entity_version`` the
   same way. An older event can never overwrite newer state; an equal version with different content
   is a conflict (permanent, reported, never applied).
2. **Aggregates are never incremented.** The habit summary, the cohort user-week and the cohort
   member are recomputed from the stored
   facts after every applied change and written with compare-and-set on ``rev``; two concurrent
   writers converge because each one recomputes from the latest facts and retries when it loses the
   race.
3. **Acknowledgement is last.** An event-processing record is claimed (``IN_PROGRESS`` with the
   payload hash) before any projection write and
   marked ``DONE`` only after EVERY projection write finished. A crash anywhere in between leaves
   the record ``IN_PROGRESS``; the redelivery repeats the (idempotent) steps and completes them, so
   a half-applied fan-out can never be hidden. Only a ``DONE`` record short-circuits a duplicate.
   The same event id with a different payload is a conflict.
4. **Time-dependent windows** (28-day consistency, 8-week trend) are recomputed when the date
   changes even without events (read-repair and
   the operator refresh), never served stale.

``DASH.version`` is a freshness/ETag token that ``ADD`` increments on each applied change; it is not
an analytic and may over-count on redelivery, which only means a harmless extra token change.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from habitloop_common.clock import Clock
from habitloop_common.logging import audit, correlation_id_var
from habitloop_common.metrics import Metrics
from pydantic import ValidationError

from . import domain
from .contracts import (
    IGNORED_TYPES,
    MODELS,
    PARTICIPATION_TYPES,
    SUPPORTED,
    Envelope,
)
from .store import ConditionFailed, Store, challenge_pk, cohort_pk, user_pk

log = logging.getLogger("habitloop.analytics.projector")
MARKER_TTL_DAYS = 14
CAS_ATTEMPTS = 25


class ConcurrentUpdateError(Exception):
    """Compare-and-set kept losing; the event stays unacknowledged and is redelivered."""


class ConflictingEventError(Exception):
    """Same identity, different content: permanent, never applied."""


class NeedsRebuildError(Exception):
    """The event predates a contract extension and cannot be attributed; use the snapshot."""


@dataclass(frozen=True)
class Outcome:
    kind: str  # APPLIED | STALE | DUPLICATE | IGNORED | INVALID | CONFLICT
    event_type: str | None = None
    detail: str | None = None


def canonical_hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _dt(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) else None


def facts_from(items: list[dict[str, Any]]) -> list[domain.Fact]:
    return [
        domain.Fact(
            local_date=date.fromisoformat(i["local_date"]),
            status=i["status"],
            completed_at=_dt(i.get("completed_at")),
            timezone=i.get("timezone"),
            schedule_version_id=i.get("schedule_version_id"),
            late=bool(i.get("late", False)),
        )
        for i in items
    ]


def current_version(
    versions: list[dict[str, Any]], superseded: set[str], now: datetime
) -> dict[str, Any] | None:
    live = [
        v
        for v in versions
        if v["schedule_version_id"] not in superseded
        and datetime.fromisoformat(v["effective_from_utc"]) <= now
    ]
    return max(live, key=lambda v: (v["effective_from_utc"], v["version_number"]), default=None)


class Projector:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        metrics: Metrics,
        *,
        after_step: Callable[[str], None] | None = None,
    ) -> None:
        self.store = store
        self._clock = clock
        self._metrics = metrics
        self._after_step = (
            after_step  # test hook: raise to simulate a crash between projection steps
        )

    def _step(self, name: str) -> None:
        if self._after_step is not None:
            self._after_step(name)

    # ---- entry point -----------------------------------------------------------------------------
    def apply(self, raw: dict[str, Any]) -> Outcome:
        started = self._clock.now()
        try:
            env = Envelope.model_validate(raw)
        except ValidationError:
            self._metrics.emit("EventInvalid", Reason="envelope")
            audit("analytics.event.invalid", reason="envelope")
            return Outcome("INVALID", None, "envelope")
        if env.type in IGNORED_TYPES or env.type not in SUPPORTED:
            self._metrics.emit(
                "EventIgnored", Type=env.type if env.type in IGNORED_TYPES else "unsupported"
            )
            return Outcome("IGNORED", env.type)
        token = correlation_id_var.set(env.correlation_id or "-")
        try:
            try:
                data = MODELS[env.type].model_validate(env.data)
            except ValidationError:
                self._metrics.emit("EventInvalid", Reason="data")
                audit(
                    "analytics.event.invalid",
                    reason="data",
                    event_type=env.type,
                    event_id=str(env.event_id),
                )
                return Outcome("INVALID", env.type, "data")
            digest = canonical_hash(raw)
            state = self._claim(str(env.event_id), digest)
            if state == "CONFLICT":
                self._metrics.emit("EventConflict")
                audit("analytics.event.conflict", event_id=str(env.event_id))
                return Outcome("CONFLICT", env.type, "event id reused with a different payload")
            if state == "DONE":
                self._metrics.emit("EventDuplicate")
                return Outcome("DUPLICATE", env.type)
            try:
                applied = self._dispatch(env, data)
            except NeedsRebuildError as exc:
                self._metrics.emit("EventNeedsRebuild")
                audit("analytics.event.needs_rebuild", event_id=str(env.event_id), reason=str(exc))
                self._finish(str(env.event_id), "NEEDS_REBUILD")
                return Outcome("INVALID", env.type, "needs rebuild")
            except ConflictingEventError as exc:
                self._metrics.emit("EventConflict")
                audit("analytics.event.conflict", event_id=str(env.event_id), reason=str(exc))
                self._finish(str(env.event_id), "CONFLICT")
                return Outcome("CONFLICT", env.type, str(exc))
            self._step("before_ack")
            self._finish(str(env.event_id), "DONE")
            kind = "APPLIED" if applied else "STALE"
            self._metrics.emit("EventApplied" if applied else "EventStale", Type=env.type)
            now = self._clock.now()
            self._metrics.emit("ProjectionLatencyMs", (now - started).total_seconds() * 1000)
            self._metrics.emit(
                "ProjectionLagSeconds", max(0.0, (now - env.occurred_at).total_seconds())
            )
            audit(
                "analytics.event." + kind.lower(), event_type=env.type, event_id=str(env.event_id)
            )
            return Outcome(kind, env.type)
        finally:
            correlation_id_var.reset(token)

    # ---- processing record -----------------------------------------------------------------------
    def _claim(self, event_id: str, digest: str) -> str:
        now = self._clock.now()
        item = {
            "PK": f"EVT#{event_id}",
            "SK": "C#analytics",
            "status": "IN_PROGRESS",
            "payload_hash": digest,
            "claimed_at": now,
            "ttl": int((now + timedelta(days=MARKER_TTL_DAYS)).timestamp()),
        }
        try:
            self.store.put(item, "attribute_not_exists(PK)", op="claim")
            return "NEW"
        except ConditionFailed:
            existing = self.store.get(f"EVT#{event_id}", "C#analytics") or {}
            if existing.get("payload_hash") != digest:
                return "CONFLICT"
            return "DONE" if existing.get("status") in ("DONE", "CONFLICT") else "RESUME"

    def _finish(self, event_id: str, status: str) -> None:
        self.store.update(
            f"EVT#{event_id}",
            "C#analytics",
            "SET #s = :s, finished_at = :t",
            {":s": status, ":t": self._clock.now()},
            names={"#s": "status"},
            op="ack",
        )

    # ---- dispatch --------------------------------------------------------------------------------
    def _dispatch(self, env: Envelope, data: Any) -> bool:
        t = env.type
        tenant = str(env.tenant_id)
        if t.startswith("activity.occurrence."):
            return self._occurrence(tenant, data)
        if t == "activity.schedule.version_created":
            return self._schedule_version(tenant, env, data)
        if t == "activity.habit.created":
            self.habit_meta(
                tenant, str(data.user_id), str(data.habit_id), data.unit, data.target_value
            )
            return True
        if t == "activity.habit.archived":
            self.store.update(
                user_pk(tenant, str(data.user_id)),
                f"HM#{data.habit_id}",
                "SET #s = :s",
                {":s": "ARCHIVED"},
                names={"#s": "status"},
            )
            return True
        if t == "challenge.challenge.created":
            return self.project_challenge(data, "ACTIVE")
        if t == "challenge.challenge.cancelled":
            return self.project_challenge(data, "CANCELLED")
        if t in PARTICIPATION_TYPES:
            return self.project_participation(t, data)
        return False  # unreachable: unsupported types are filtered earlier

    # ---- activity: facts and derived aggregates --------------------------------------------------
    def _occurrence(self, tenant: str, d: Any) -> bool:
        user, habit = str(d.user_id), str(d.habit_id)
        applied = self.project_fact(tenant, d)
        self._step("after_fact")
        self.recompute_habit(tenant, user, habit)
        self._step("after_summary")
        self.recompute_cohort_week(tenant, user, d.local_date)
        self._step("after_cohort")
        self._bump_dash(tenant, user)
        return applied

    def project_fact(self, tenant: str, d: Any) -> bool:
        """Write ONE closed occurrence if newer than what is stored (also used by the rebuild)."""
        user, habit = str(d.user_id), str(d.habit_id)
        pk, sk = user_pk(tenant, user), f"H#{habit}#D#{d.local_date.isoformat()}"
        item = {
            "PK": pk,
            "SK": sk,
            "kind": "FACT",
            "habit_id": habit,
            "occurrence_id": str(d.occurrence_id),
            "local_date": d.local_date,
            "status": d.status,
            "state_version": d.state_version,
            "completed_at": d.completed_at,
            "timezone": d.timezone,
            "schedule_version_id": str(d.schedule_version_id) if d.schedule_version_id else None,
            "late": d.late,
            "updated_at": self._clock.now(),
        }
        return self._guarded_put(item, "state_version", d.state_version, ("status", "completed_at"))

    def _guarded_put(
        self, item: dict[str, Any], version_attr: str, version: int, same_keys: tuple[str, ...]
    ) -> bool:
        for _ in range(3):
            try:
                self.store.put(
                    item,
                    f"attribute_not_exists(PK) OR {version_attr} < :v",
                    {":v": version},
                    op="guarded_put",
                )
                return True
            except ConditionFailed:
                existing = self.store.get(item["PK"], item["SK"])
                if existing is None:
                    continue  # deleted between the write and the read (rebuild purge): retry
                if existing[version_attr] == version:
                    mine = {k: _norm(item.get(k)) for k in same_keys}
                    theirs = {k: _norm(existing.get(k)) for k in same_keys}
                    if mine != theirs:
                        raise ConflictingEventError(
                            f"two different states claim {version_attr} {version}"
                        ) from None
                return False
        raise ConcurrentUpdateError("guarded put kept racing")

    def habit_meta(self, tenant: str, user: str, habit: str, unit: str, target: float) -> None:
        self.store.update(
            user_pk(tenant, user),
            f"HM#{habit}",
            "SET habit_id = :h, #u = :u, target_value = :t, #s = if_not_exists(#s, :a)",
            {":h": habit, ":u": unit, ":t": target, ":a": "ACTIVE"},
            names={"#s": "status", "#u": "unit"},
        )

    def put_version(self, tenant: str, user: str, d: Any, superseded: bool = False) -> None:
        habit = str(d.habit_id)
        item = {
            "PK": user_pk(tenant, user),
            "SK": f"HV#{habit}#{d.version_number:04d}",
            "kind": "VERSION",
            "habit_id": habit,
            "schedule_version_id": str(d.schedule_version_id),
            "version_number": d.version_number,
            "frequency": d.frequency,
            "weekdays": d.weekdays,
            "window_start": d.window_start.isoformat(),
            "window_end": d.window_end.isoformat(),
            "timezone": d.timezone,
            "effective_from": d.effective_from,
            "effective_from_utc": d.effective_from_utc,
        }
        self.store.put(
            item, op="schedule_version"
        )  # versions are immutable: rewriting the same content is idempotent
        ids = {str(x) for x in d.superseded_version_ids} | (
            {str(d.schedule_version_id)} if superseded else set()
        )
        if ids:
            self.store.update(
                user_pk(tenant, user), f"HM#{habit}", "ADD superseded_ids :s", {":s": ids}
            )

    def _schedule_version(self, tenant: str, env: Envelope, d: Any) -> bool:
        if d.user_id is None:
            raise NeedsRebuildError(
                "schedule version event without user_id (written before Phase 3E)"
            )
        user = str(d.user_id)
        habit = str(d.habit_id)
        self.put_version(tenant, user, d)
        self.recompute_habit(tenant, user, habit)
        self._bump_dash(tenant, user)
        return True

    # ---- recomputation ---------------------------------------------------------------------------
    def _cas(
        self, pk: str, sk: str, build: Callable[[dict[str, Any] | None], dict[str, Any]]
    ) -> dict[str, Any]:
        for _ in range(CAS_ATTEMPTS):
            cur = self.store.get(pk, sk)
            body = build(cur)
            rev = int(cur["rev"]) if cur else 0
            item = {**body, "PK": pk, "SK": sk, "rev": rev + 1}
            try:
                if cur is None:
                    self.store.put(item, "attribute_not_exists(PK)", op="cas")
                else:
                    self.store.put(item, "rev = :r", {":r": rev}, op="cas")
                return item
            except ConditionFailed:
                self._metrics.emit("CasRetry")
        raise ConcurrentUpdateError(f"compare-and-set lost {CAS_ATTEMPTS} times on {sk}")

    def habit_state(self, tenant: str, user: str, habit: str, now: datetime) -> dict[str, Any]:
        pk = user_pk(tenant, user)
        facts_items = self.store.query(pk, prefix=f"H#{habit}#D#")
        versions = self.store.query(pk, prefix=f"HV#{habit}#")
        meta = self.store.get(pk, f"HM#{habit}") or {}
        superseded = set(meta.get("superseded_ids") or [])
        facts = facts_from(facts_items)
        version = current_version(versions, superseded, now)
        tz = (version or {}).get("timezone") or next(
            (
                f.timezone
                for f in sorted(facts, key=lambda x: x.local_date, reverse=True)
                if f.timezone
            ),
            "UTC",
        )
        return {
            "facts": facts,
            "version": version,
            "meta": meta,
            "timezone": tz,
            "today": now.astimezone(ZoneInfo(tz)).date(),
            "versions": versions,
        }

    def recompute_habit(self, tenant: str, user: str, habit: str) -> dict[str, Any]:
        now = self._clock.now()
        pk = user_pk(tenant, user)

        def build(_: dict[str, Any] | None) -> dict[str, Any]:
            st = self.habit_state(tenant, user, habit, now)
            s = domain.summary(st["facts"], st["today"])
            return {
                "kind": "SUMMARY",
                "habit_id": habit,
                "timezone": st["timezone"],
                "as_of_date": st["today"],
                "current_schedule_version_id": (st["version"] or {}).get("schedule_version_id"),
                "completion_rate": s["completion_rate"],
                "consistency_score": s["consistency_score"],
                "totals": s["totals"],
                "streak": s["streak"],
                "trend": s["trend"],
                "facts": len(st["facts"]),
                "timing_gaps": sum(
                    1 for f in st["facts"] if f.status == "DONE" and f.timezone is None
                ),
                "updated_at": now,
                "GSI1PK": f"SUMDATE#{st['today'].isoformat()}",
                "GSI1SK": f"{pk}|HS#{habit}",
            }

        item = self._cas(pk, f"HS#{habit}", build)
        self._member_streak(tenant, user)
        return item

    def _member_streak(self, tenant: str, user: str) -> None:
        summaries = self.store.query(user_pk(tenant, user), prefix="HS#")
        best = max((int(s.get("streak", {}).get("current", 0)) for s in summaries), default=0)
        self._cas(
            cohort_pk(tenant),
            f"M#{user}",
            lambda cur: {
                **(cur or {}),
                "kind": "MEMBER",
                "user_id": user,
                "best_current_streak": best,
                "updated_at": self._clock.now(),
            },
        )

    def recompute_cohort_week(self, tenant: str, user: str, day: date) -> None:
        start = domain.week_start(day)
        label = domain.iso_week_label(day)
        pk = user_pk(tenant, user)
        habits = [s["habit_id"] for s in self.store.query(pk, prefix="HS#")]

        def build(_: dict[str, Any] | None) -> dict[str, Any]:
            facts: list[domain.Fact] = []
            for h in habits:
                items = self.store.query(
                    pk,
                    between=(
                        f"H#{h}#D#{start.isoformat()}",
                        f"H#{h}#D#{(start + timedelta(days=6)).isoformat()}",
                    ),
                )
                facts += facts_from(items)
            c = domain.counts(facts)
            return {
                "kind": "USERWEEK",
                "user_id": user,
                "iso_week": label,
                "week_start": start,
                **c,
                "updated_at": self._clock.now(),
            }

        self._cas(cohort_pk(tenant), f"W#{label}#U#{user}", build)

    def _bump_dash(self, tenant: str, user: str) -> None:
        self.store.update(
            user_pk(tenant, user),
            "DASH",
            "SET version = if_not_exists(version, :z) + :one, updated_at = :t",
            {":z": 0, ":one": 1, ":t": self._clock.now()},
            op="dash",
        )

    # ---- challenges ------------------------------------------------------------------------------
    def project_challenge(self, d: Any, status: str) -> bool:
        pk = challenge_pk(str(d.challenge_id))
        cond_values = {":v": d.entity_version}
        item: dict[str, Any] = {
            "PK": pk,
            "SK": "META",
            "kind": "CHALLENGE",
            "challenge_id": str(d.challenge_id),
            "owner_tenant_id": str(d.owner_tenant_id),
            "status": status,
            "entity_version": d.entity_version,
            "updated_at": self._clock.now(),
        }
        if status == "ACTIVE":
            item.update(
                visibility=d.visibility,
                target_value=d.target_value,
                starts_on=d.starts_on,
                ends_on=d.ends_on,
            )
        else:
            item["cancelled_at"] = d.cancelled_at
            existing = self.store.get(pk, "META")
            if existing:  # keep the rules from the created event; only the status/version move
                item = {**existing, **item}
        try:
            self.store.put(
                item, "attribute_not_exists(PK) OR entity_version < :v", cond_values, op="challenge"
            )
            return True
        except ConditionFailed:
            existing = self.store.get(pk, "META") or {}
            if (
                existing.get("entity_version") == d.entity_version
                and existing.get("status") != status
            ):
                raise ConflictingEventError(
                    "two different challenge states claim one entity_version"
                ) from None
            return False

    def project_challenge_snapshot(
        self, d: Any, status: str, cancelled_at: datetime | None
    ) -> bool:
        """Write a challenge's CURRENT authoritative state in one guarded put (rebuild only)."""
        pk = challenge_pk(str(d.challenge_id))
        item: dict[str, Any] = {
            "PK": pk,
            "SK": "META",
            "kind": "CHALLENGE",
            "challenge_id": str(d.challenge_id),
            "owner_tenant_id": str(d.owner_tenant_id),
            "status": status,
            "visibility": d.visibility,
            "target_value": d.target_value,
            "starts_on": d.starts_on,
            "ends_on": d.ends_on,
            "entity_version": d.entity_version,
            "updated_at": self._clock.now(),
        }
        if cancelled_at is not None:
            item["cancelled_at"] = cancelled_at
        try:
            self.store.put(
                item,
                "attribute_not_exists(PK) OR entity_version < :v",
                {":v": d.entity_version},
                op="challenge",
            )
            return True
        except ConditionFailed:
            return False

    def project_participation(self, event_type: str, d: Any) -> bool:
        tenant, user, ch = str(d.tenant_id), str(d.user_id), str(d.challenge_id)
        now = self._clock.now()
        base = {
            "kind": "PARTICIPATION",
            "challenge_id": ch,
            "participation_id": str(d.participation_id),
            "tenant_id": tenant,
            "user_id": user,
            "owner_tenant_id": str(d.owner_tenant_id),
            "visibility": d.visibility,
            "habit_id": str(d.habit_id),
            "target_value": d.target_value,
            "status": d.status,
            "progress": d.progress,
            "finalized": d.finalized_at is not None,
            "reconciled": d.reconciled,
            "entity_version": d.entity_version,
            "last_event_type": event_type,
            "updated_at": now,
        }
        part = {**base, "PK": challenge_pk(ch), "SK": f"P#{user}"}
        if d.status != "LEFT":  # a participant who left is no longer ranked
            part["GSI1PK"] = challenge_pk(ch)
            part["GSI1SK"] = f"S#{999999 - d.progress:06d}#{user}"
        marker = {**base, "PK": user_pk(tenant, user), "SK": f"CHP#{ch}"}
        guard = "attribute_not_exists(PK) OR entity_version < :v"
        try:
            self.store.transact_put(
                [
                    {"item": part, "condition": guard, "values": {":v": d.entity_version}},
                    {"item": marker, "condition": guard, "values": {":v": d.entity_version}},
                ],
                op="participation",
            )
            applied = True
        except ConditionFailed:
            existing = self.store.get(part["PK"], part["SK"]) or {}
            if existing.get("entity_version") == d.entity_version and (
                existing.get("status"),
                existing.get("progress"),
            ) != (d.status, d.progress):
                raise ConflictingEventError(
                    "two different participation states claim one entity_version"
                ) from None
            applied = False
        self._step("after_participation")
        self._member_challenges(tenant, user)
        self._bump_dash(tenant, user)
        return applied

    def _member_challenges(self, tenant: str, user: str) -> None:
        markers = self.store.query(user_pk(tenant, user), prefix="CHP#")
        active = sum(1 for m in markers if m.get("status") in ("ACTIVE", "COMPLETED"))
        self._cas(
            cohort_pk(tenant),
            f"M#{user}",
            lambda cur: {
                **(cur or {}),
                "kind": "MEMBER",
                "user_id": user,
                "active_challenges": active,
                "updated_at": self._clock.now(),
            },
        )

    # ---- freshness (rolling windows without events) ----------------------------------------------
    def refresh_habit(self, tenant: str, user: str, habit: str) -> bool:
        """Recompute when the stored summary is for another local date; True if rewritten."""
        pk = user_pk(tenant, user)
        now = self._clock.now()
        cur = self.store.get(pk, f"HS#{habit}")
        st = self.habit_state(tenant, user, habit, now)
        if (
            cur is not None
            and cur.get("as_of_date") == st["today"].isoformat()
            and cur.get("timezone") == st["timezone"]
        ):
            return False
        self.recompute_habit(tenant, user, habit)
        self._metrics.emit("ProjectionRefreshed")
        return True

    def refresh_stale(self, lookback_days: int = 8) -> int:
        """Operator sweep over summaries computed for one of the previous ``lookback_days`` dates.

        They are found through the sparse GSI (``SUMDATE#<date>``), never by scanning.
        """
        n = 0
        today = self._clock.now().date()
        for back in range(1, lookback_days + 1):
            day = (today - timedelta(days=back)).isoformat()
            for item in self.store.query(f"SUMDATE#{day}", index="GSI1"):
                pk, sk = str(item["GSI1SK"]).split("|", 1)
                tenant, user = pk.removeprefix("T#").split("#U#")
                n += 1 if self.refresh_habit(tenant, user, sk.removeprefix("HS#")) else 0
        return n


def _norm(value: Any) -> Any:
    """Compare timestamps as instants, whatever offset they were written with."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    return value.astimezone(UTC).isoformat() if isinstance(value, datetime) else value
