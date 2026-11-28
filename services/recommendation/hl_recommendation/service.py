"""Recommendation Service business logic.

Transaction boundaries (there is no distributed transaction):

1. ``begin_accept`` (own DB, commits): ACTIVE -> ACCEPTING. This durable marker is the only recovery
   information; it holds no token.
2. Activity ``PATCH /schedule`` (other service): atomic ``Expected-Schedule-Version`` check plus idempotency by
   recommendation id.
3. ``complete_accept`` (own DB, commits): ACCEPTING -> ACCEPTED with the Activity version reference.

If the process fails or loses a response between 2 and 3, the recommendation stays ACCEPTING; the user's
authenticated retry repeats step 2 (Activity returns the version it already created, so no second version exists) and
completes step 3. A schedule that really changed under the proposal is reported by Activity as a conflict and the
proposal becomes STALE (409). Evidence is a snapshot: validity is the source schedule version plus age, not a
recomputation, so a freshness race between Analytics and Activity can leave a proposal whose recent numbers drifted
slightly; it can never overwrite a newer schedule.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

from habitloop_common.auth import Principal
from habitloop_common.clock import Clock
from habitloop_common.database import Database
from habitloop_common.errors import ProblemError
from habitloop_common.logging import audit
from habitloop_common.metrics import Metrics
from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError

from . import rules
from .rules import Candidate, RuleInput
from .schemas import (
    AcceptResult,
    AnalyticsBasis,
    GenerateResult,
    HistoryEntry,
    Needs,
    ObservationWindow,
    RecommendationDetail,
    RecommendationOut,
)
from .upstream import HabitState, ScheduleRejected, Upstream

DB_ERRORS: dict[str, tuple[int, str, str]] = {
    "HL501": (404, "NOT_FOUND", "Not found"),
    "HL502": (409, "NOT_BEING_ACCEPTED", "The recommendation is not being accepted"),
    "HL504": (
        409,
        "ACCEPTANCE_IN_PROGRESS",
        "An acceptance is in progress; retry the accept request to complete it",
    ),
    "HL505": (
        409,
        "ACCEPTED_VERSION_MISMATCH",
        "The recommendation was accepted with another version",
    ),
}
_TITLES = {404: "Not Found", 409: "Conflict", 403: "Forbidden"}
_COLUMNS = (
    "id, habit_id, status, rule, type, algorithm_version, explanation, confidence, evidence, "
    "original_schedule, proposed_schedule, source_schedule_version, observation_from, observation_to, "
    "as_of_date, analytics_revision, analytics_dashboard_version, analytics_summary_updated_at, "
    "created_at, expires_at, decided_at, stale_reason, dismiss_reason, accepted_schedule_version, "
    "accepted_schedule_version_id, accepted_effective_from, fingerprint"
)
_SELECT = f"SELECT {_COLUMNS} FROM recommendation.recommendations "  # noqa: S608


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _stale(code: str, detail: str) -> ProblemError:
    return ProblemError(409, "Conflict", detail, code=code)


def build_rule_input(doc: dict[str, Any], state: HabitState) -> RuleInput:
    """Map the Analytics ``version_scoped`` block (current schedule version only) plus the AUTHORITATIVE
    schedule from Activity to the rule input. Nothing is inferred from unrelated configuration."""
    scope = doc["version_scoped"]

    def totals(block: dict[str, Any]) -> tuple[int, int]:
        t = block["totals"]
        return int(t["closed"]), int(t["done"])

    closed, done = totals(scope["observation_window"])
    c21, d21 = totals(scope["last_21_days"])
    _, d7 = totals(scope["last_7_days"])
    buckets = [0] * 12
    for b in scope["bucket_counts"]:
        buckets[int(b["bucket"])] = int(b["done"])
    return RuleInput(
        schedule=state.schedule,
        observation_from=date.fromisoformat(scope["observation_window"]["window_from"]),
        observation_to=date.fromisoformat(scope["observation_window"]["window_to"]),
        closed=closed,
        done=done,
        last21_closed=c21,
        last21_done=d21,
        last7_done=d7,
        weekdays={
            int(w["iso_weekday"]): (int(w["closed"]), int(w["done"])) for w in scope["weekdays"]
        },
        bucket_counts=tuple(buckets),
        sample_size=int(scope["sample_size"]),
    )


class RecommendationService:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        metrics: Metrics,
        upstream: Upstream | None,
        *,
        ttl_days: int = 14,
        cooldown_days: int = 14,
    ) -> None:
        self._db = db
        self._clock = clock
        self._metrics = metrics
        self._upstream = upstream
        self._ttl = timedelta(days=ttl_days)
        self._cooldown = timedelta(days=cooldown_days)

    # ---- plumbing ---------------------------------------------------------------------------------
    @contextmanager
    def _guard(self) -> Iterator[None]:
        try:
            yield
        except DBAPIError as exc:
            state = _sqlstate(exc)
            if state in DB_ERRORS:
                status, code, message = DB_ERRORS[state]
                raise ProblemError(status, _TITLES[status], message, code=code) from exc
            if isinstance(exc, OperationalError | InterfaceError):
                audit("dependency.error", dependency="database", error_type=type(exc).__name__)
                self._metrics.emit("DependencyError", Dependency="database")
                raise ProblemError(
                    503,
                    "Service Unavailable",
                    "A required dependency is unavailable",
                    code="DEPENDENCY",
                ) from exc
            raise

    def _up(self) -> Upstream:
        if self._upstream is None:  # fail closed: no unauthenticated or guessed upstream
            raise ProblemError(
                503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
            )
        return self._upstream

    @staticmethod
    def _out(row: RowMapping) -> RecommendationOut:
        return RecommendationOut(
            id=row["id"],
            habit_id=row["habit_id"],
            status=row["status"],
            rule=row["rule"],
            type=row["type"],
            algorithm_version=row["algorithm_version"],
            explanation=row["explanation"],
            confidence=float(row["confidence"]),
            evidence=row["evidence"],
            original_schedule=row["original_schedule"],
            proposed_schedule=row["proposed_schedule"],
            source_schedule_version=row["source_schedule_version"],
            observation_window=ObservationWindow(
                from_date=row["observation_from"],
                to_date=row["observation_to"],
                as_of_date=row["as_of_date"],
            ),
            analytics_basis=AnalyticsBasis(
                summary_revision=row["analytics_revision"],
                dashboard_version=row["analytics_dashboard_version"],
                summary_updated_at=row["analytics_summary_updated_at"],
            ),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            decided_at=row["decided_at"],
            stale_reason=row["stale_reason"],
            dismiss_reason=row["dismiss_reason"],
            accepted_schedule_version=row["accepted_schedule_version"],
            effective_from=row["accepted_effective_from"],
        )

    @staticmethod
    def _fetch(conn: Connection, rec_id: uuid.UUID) -> RowMapping | None:
        return (
            conn.execute(
                text(_SELECT + "WHERE id = :id"),
                {"id": rec_id},
            )
            .mappings()
            .first()
        )

    @staticmethod
    def _open(conn: Connection, habit_id: uuid.UUID) -> RowMapping | None:
        return (
            conn.execute(
                text(_SELECT + "WHERE habit_id = :h AND status IN ('ACTIVE', 'ACCEPTING')"),
                {"h": habit_id},
            )
            .mappings()
            .first()
        )

    def _mark_stale(self, conn: Connection, rec_id: uuid.UUID, reason: str, now: datetime) -> None:
        conn.execute(
            text("SELECT * FROM recommendation.mark_stale(:id, :reason, :now)"),
            {"id": rec_id, "reason": reason, "now": now},
        )
        self._metrics.emit("RecommendationStale", Reason=reason[:40])

    # ---- reads ------------------------------------------------------------------------------------
    def list_recommendations(
        self,
        who: Principal,
        *,
        status: str | None,
        habit_id: uuid.UUID | None,
        limit: int,
    ) -> list[RecommendationOut]:
        now = self._clock.now()
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(text("SELECT recommendation.expire_due(:now)"), {"now": now})
            rows = (
                conn.execute(
                    text(
                        _SELECT + "WHERE (CAST(:status AS text) IS NULL OR status = :status) "
                        "AND (CAST(:habit AS uuid) IS NULL OR habit_id = :habit) "
                        "ORDER BY created_at DESC, id LIMIT :limit"
                    ),
                    {"status": status, "habit": habit_id, "limit": limit},
                )
                .mappings()
                .all()
            )
        return [self._out(r) for r in rows]

    def get(self, who: Principal, rec_id: uuid.UUID) -> RecommendationDetail:
        now = self._clock.now()
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(text("SELECT recommendation.expire_due(:now)"), {"now": now})
            row = self._fetch(conn, rec_id)
            if row is None:
                raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
            history = (
                conn.execute(
                    text(
                        "SELECT from_status, to_status, reason, at FROM recommendation.status_history "
                        "WHERE recommendation_id = :id ORDER BY id"
                    ),
                    {"id": rec_id},
                )
                .mappings()
                .all()
            )
        return RecommendationDetail(
            **self._out(row).model_dump(), history=[HistoryEntry(**dict(h)) for h in history]
        )

    # ---- generation ---------------------------------------------------------------------------------
    def _blocked(self, reason: str, message: str, **extra: Any) -> GenerateResult:
        self._metrics.emit("RecommendationBlocked", Reason=reason)
        return GenerateResult(outcome="BLOCKED", reason=reason, message=message, **extra)

    def generate(self, who: Principal, token: str, habit_id: uuid.UUID) -> GenerateResult:
        up = self._up()
        now = self._clock.now()
        state = up.habit(token, habit_id)
        if state is None:
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        latest = max(
            state.schedule.version_number, state.pending.version_number if state.pending else 0
        )
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(text("SELECT recommendation.expire_due(:now)"), {"now": now})
            open_rec = self._open(conn, habit_id)
            if open_rec is not None and open_rec["status"] == "ACCEPTING":
                raise _stale(
                    "ACCEPTANCE_IN_PROGRESS",
                    "An acceptance is in progress; retry the accept request to complete it",
                )
            if open_rec is not None and (
                state.status != "ACTIVE" or open_rec["source_schedule_version"] != latest
            ):
                self._mark_stale(
                    conn,
                    open_rec["id"],
                    "HABIT_ARCHIVED" if state.status != "ACTIVE" else "SCHEDULE_CHANGED",
                    now,
                )
                open_rec = None
        if state.status != "ACTIVE":
            return self._blocked("HABIT_ARCHIVED", "The habit is archived.")
        if state.pending is not None:
            return self._blocked(
                "PENDING_SCHEDULE_CHANGE",
                "A schedule change takes effect at the next local midnight; "
                "recommendations resume once it is in force and new history exists.",
            )
        doc = up.analytics(token, habit_id)
        scope = doc["version_scoped"] if doc else None
        if (
            doc is None
            or scope is None
            or scope["schedule_version_id"] != state.schedule.schedule_version_id
        ):
            return self._blocked(
                "ANALYTICS_BEHIND",
                "Analytics has not processed the current schedule version yet; try again shortly.",
            )
        data = build_rule_input(doc, state)
        gate, _, selected = rules.evaluate(data, str(habit_id))
        window = ObservationWindow(
            from_date=data.observation_from,
            to_date=data.observation_to,
            as_of_date=date.fromisoformat(doc["freshness"]["as_of_date"]),
        )
        stale_reason = "NO_LONGER_QUALIFIES" if (not gate.eligible or selected is None) else None
        if stale_reason is not None:
            with self._guard(), self._db.tenant(who) as conn:
                again = self._open(conn, habit_id)
                if again is not None and again["status"] == "ACTIVE":
                    self._mark_stale(conn, again["id"], stale_reason, now)
            if not gate.eligible:
                if doc["data_gaps"].get("facts_without_version", 0) > 0:
                    return self._blocked(
                        "DATA_INCOMPLETE",
                        "Some history predates the analytics contract; an operator rebuild is needed.",
                        observation_window=window,
                    )
                self._metrics.emit("RecommendationInsufficientHistory")
                return GenerateResult(
                    outcome="INSUFFICIENT_HISTORY",
                    message=(
                        f"At least {gate.needs_closed} closed occurrences with {gate.needs_done} completed "
                        f"are needed under the current schedule; you have {gate.closed} closed and "
                        f"{gate.done} completed."
                    ),
                    needs=Needs(
                        closed_required=gate.needs_closed,
                        closed_observed=gate.closed,
                        done_required=gate.needs_done,
                        done_observed=gate.done,
                    ),
                    observation_window=window,
                )
            self._metrics.emit("RecommendationNoneQualifying")
            return GenerateResult(
                outcome="NO_QUALIFYING_RECOMMENDATION",
                message="Your recent activity does not call for a schedule change.",
                observation_window=window,
            )
        assert selected is not None
        return self._persist(who, state, doc, data, selected, window, now)

    def _persist(
        self,
        who: Principal,
        state: HabitState,
        doc: dict[str, Any],
        data: RuleInput,
        selected: Candidate,
        window: ObservationWindow,
        now: datetime,
    ) -> GenerateResult:
        habit_id = state.id
        fresh = doc["freshness"]
        payload = {
            "rule": selected.rule,
            "type": selected.type,
            "algorithm_version": rules.ALGORITHM_VERSION,
            "source_schedule_version_id": state.schedule.schedule_version_id,
            "source_schedule_version": state.schedule.version_number,
            "observation_from": data.observation_from.isoformat(),
            "observation_to": data.observation_to.isoformat(),
            "as_of_date": window.as_of_date.isoformat(),
            "analytics_revision": fresh.get("summary_revision"),
            "analytics_dashboard_version": fresh.get("dashboard_version"),
            "analytics_summary_updated_at": fresh.get("summary_updated_at"),
            "original_schedule": state.schedule.as_dict(),
            "proposed_schedule": selected.proposed,
            "evidence": selected.evidence,
            "explanation": selected.explanation,
            "confidence": f"{float(selected.confidence):.4f}",
            "fingerprint": selected.fingerprint,
            "expires_at": (now + self._ttl).isoformat(),
        }
        for attempt in (1, 2):
            try:
                with self._guard(), self._db.tenant(who) as conn:
                    cooling = conn.execute(
                        text(
                            "SELECT 1 FROM recommendation.recommendations WHERE habit_id = :h "
                            "AND fingerprint = :fp AND status = 'DISMISSED' AND decided_at > :since LIMIT 1"
                        ),
                        {"h": habit_id, "fp": selected.fingerprint, "since": now - self._cooldown},
                    ).first()
                    if cooling is not None:
                        open_rec = self._open(conn, habit_id)
                        if open_rec is not None and open_rec["status"] == "ACTIVE":
                            self._mark_stale(conn, open_rec["id"], "REPLACED", now)
                        return self._blocked(
                            "DISMISSED_COOLDOWN",
                            "You dismissed this exact suggestion recently; it will not be offered again "
                            "until the cooldown ends or your schedule or activity changes the proposal.",
                            observation_window=window,
                        )
                    before = self._open(conn, habit_id)
                    created = conn.execute(
                        text(
                            "SELECT out_id, out_created FROM recommendation.create_recommendation("
                            ":h, CAST(:p AS jsonb), :now)"
                        ),
                        {"h": habit_id, "p": json.dumps(payload), "now": now},
                    ).one()
                    row = self._fetch(conn, created.out_id)
                break
            except IntegrityError as exc:  # concurrent generate won the single-open-proposal index
                if _sqlstate(exc) != "23505" or attempt == 2:
                    raise
        assert row is not None
        out = self._out(row)
        if not created.out_created:
            return GenerateResult(
                outcome="EXISTING",
                message="This recommendation is already active.",
                recommendation=out,
                observation_window=window,
            )
        self._metrics.emit("RecommendationGenerated", Rule=selected.rule)
        audit("recommendation.generated", habit_id=str(habit_id), rule=selected.rule)
        return GenerateResult(
            outcome="RECOMMENDED",
            message="A new recommendation is available.",
            recommendation=out,
            observation_window=window,
            superseded_recommendation_id=before["id"] if before is not None else None,
        )

    # ---- acceptance ---------------------------------------------------------------------------------
    def _accepted(self, who: Principal, rec_id: uuid.UUID, replayed: bool) -> AcceptResult:
        with self._guard(), self._db.tenant(who) as conn:
            row = self._fetch(conn, rec_id)
        assert row is not None
        return AcceptResult(
            recommendation=self._out(row),
            schedule_version_id=row["accepted_schedule_version_id"],
            schedule_version=row["accepted_schedule_version"],
            effective_from=row["accepted_effective_from"],
            replayed=replayed,
        )

    def accept(self, who: Principal, token: str, rec_id: uuid.UUID) -> AcceptResult:
        up = self._up()
        now = self._clock.now()
        with self._guard(), self._db.tenant(who) as conn:
            begun = conn.execute(
                text("SELECT * FROM recommendation.begin_accept(:id, :now)"),
                {"id": rec_id, "now": now},
            ).one()
        status = begun.out_status
        if status == "ACCEPTED":  # repeated request: the schedule version already exists
            return self._accepted(who, rec_id, True)
        if status in ("STALE", "EXPIRED"):
            raise _stale(
                "STALE_RECOMMENDATION",
                f"The recommendation is {status.lower()}; generate a new one",
            )
        if status == "DISMISSED":
            raise _stale("RECOMMENDATION_DISMISSED", "The recommendation was dismissed")
        habit_id: uuid.UUID = begun.out_habit
        if (
            begun.out_first
        ):  # a retry skips this advisory check: Activity enforces it atomically anyway
            state = up.habit(token, habit_id)
            reason = None
            if state is None:
                reason = "HABIT_NOT_FOUND"
            elif state.status != "ACTIVE":
                reason = "HABIT_ARCHIVED"
            elif (
                state.pending is not None
                or state.schedule.version_number != begun.out_source_version
            ):
                reason = "SCHEDULE_CHANGED"
            if reason is not None:
                self._stale_and_raise(who, rec_id, reason, now)
        try:
            applied = up.apply_schedule(
                token, habit_id, dict(begun.out_proposed), begun.out_source_version, rec_id
            )
        except ScheduleRejected as exc:
            self._stale_and_raise(who, rec_id, exc.code, now)
            raise  # pragma: no cover
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT * FROM recommendation.complete_accept(:id, :v, :n, :eff, :now)"),
                {
                    "id": rec_id,
                    "v": applied.version_id,
                    "n": applied.version_number,
                    "eff": applied.effective_from,
                    "now": now,
                },
            )
        self._metrics.emit("RecommendationAccepted")
        audit("recommendation.accepted", recommendation_id=str(rec_id), replayed=applied.replayed)
        return self._accepted(who, rec_id, applied.replayed)

    def _stale_and_raise(
        self, who: Principal, rec_id: uuid.UUID, reason: str, now: datetime
    ) -> None:
        with self._guard(), self._db.tenant(who) as conn:
            self._mark_stale(conn, rec_id, reason, now)
        raise _stale(
            "STALE_RECOMMENDATION",
            f"The schedule changed since this recommendation was made ({reason}); generate a new one",
        )

    # ---- dismissal ----------------------------------------------------------------------------------
    def dismiss(self, who: Principal, rec_id: uuid.UUID, reason: str | None) -> RecommendationOut:
        now = self._clock.now()
        with self._guard(), self._db.tenant(who) as conn:
            status = conn.execute(
                text("SELECT out_status FROM recommendation.dismiss(:id, :reason, :now)"),
                {"id": rec_id, "reason": reason or "dismissed by the user", "now": now},
            ).scalar_one()
            row = self._fetch(conn, rec_id)
        if status == "ACCEPTING":
            raise _stale("ACCEPTANCE_IN_PROGRESS", "The recommendation is being accepted")
        if status == "ACCEPTED":
            raise _stale("ALREADY_ACCEPTED", "The recommendation was already accepted")
        if status in ("STALE", "EXPIRED"):
            raise _stale("STALE_RECOMMENDATION", f"The recommendation is {status.lower()}")
        assert row is not None
        self._metrics.emit("RecommendationDismissed")
        return self._out(row)
