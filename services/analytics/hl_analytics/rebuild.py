"""Operator rebuild of the projection from the AUTHORITATIVE services' restricted export contracts.

Why snapshots and not event replay: the outboxes are delivery buffers (purged after publication in
production, and events written before the Phase 3E contract extension lack fields), so event history
alone is not guaranteed to be complete. The export functions (``activity.export_*``,
``challenge.export_*``) return closed occurrences, immutable schedule versions, habit metadata and
participation state with their ``state_version`` / ``entity_version``, and are executable only by
``svc_analytics_operator`` (no table privileges). A rebuild applies them through the SAME versioned
projector as live events.

Order (safe while live events keep arriving):
1. mark the scope ``RUNNING``;
2. purge the scope's projection;
3. read the authoritative snapshot (AFTER the purge);
4. load it with conditional, version-guarded writes (a newer live event written meanwhile is never
   overwritten by the older snapshot row);
5. recompute the derived items once;
6. mark ``COMPLETE``.

An interrupted rebuild leaves ``RUNNING``; running it again is idempotent and finishes the job.
Snapshot rows bypass the per-event processing records on purpose (their ids would otherwise be
skipped as duplicates after a purge).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from habitloop_common.clock import Clock
from habitloop_common.database import Database
from sqlalchemy import text

from .contracts import (
    ChallengeCancelledData,
    ChallengeCreatedData,
    OccurrenceData,
    ParticipationData,
    ScheduleVersionData,
)
from .domain import iso_week_label
from .projector import Projector
from .store import Store, challenge_pk, cohort_pk, user_pk


class Rebuilder:
    def __init__(self, store: Store, projector: Projector, db: Database, clock: Clock) -> None:
        self._store = store
        self._projector = projector
        self._db = db
        self._clock = clock

    # ---- state -----------------------------------------------------------------------------------
    def _state(self, scope: str, status: str, **extra: Any) -> None:
        self._store.put(
            {
                "PK": f"RB#{scope}",
                "SK": "STATE",
                "status": status,
                "updated_at": self._clock.now(),
                **extra,
            }
        )

    def state(self, scope: str) -> dict[str, Any] | None:
        return self._store.get(f"RB#{scope}", "STATE")

    # ---- user scope ------------------------------------------------------------------------------
    def rebuild_user(self, tenant: str, user: str) -> dict[str, int]:
        scope = f"{tenant}#{user}"
        self._state(scope, "RUNNING", started_at=self._clock.now())
        previous = (self._store.get(user_pk(tenant, user), "DASH") or {}).get("version", 0)
        self._purge_user(tenant, user)
        with self._db.system() as conn:
            habits = conn.execute(
                text("SELECT * FROM activity.export_habits(:t, :u)"), {"t": tenant, "u": user}
            ).all()
            histories = {
                str(h[0]): conn.execute(
                    text("SELECT activity.export_history(:t, :u, :h)"),
                    {"t": tenant, "u": user, "h": h[0]},
                ).scalar_one()
                for h in habits
            }
            parts = [
                r[0]
                for r in conn.execute(
                    text("SELECT * FROM challenge.export_user_participations(:t, :u)"),
                    {"t": tenant, "u": user},
                )
            ]
        weeks: set[date] = set()
        stats = {"habits": len(habits), "occurrences": 0, "participations": len(parts)}
        for habit_id, status, unit, target in habits:
            h = str(habit_id)
            self._projector.habit_meta(tenant, user, h, unit, float(target))
            if status == "ARCHIVED":
                self._store.update(
                    user_pk(tenant, user),
                    f"HM#{h}",
                    "SET #s = :s",
                    {":s": "ARCHIVED"},
                    names={"#s": "status"},
                )
            history = histories[h]
            for v in history["versions"]:
                self._projector.put_version(
                    tenant,
                    user,
                    ScheduleVersionData.model_validate({**v, "habit_id": h, "user_id": user}),
                    superseded=bool(v["superseded"]),
                )
            for o in history["occurrences"]:
                data = OccurrenceData.model_validate({**o, "habit_id": h, "user_id": user})
                self._projector.project_fact(tenant, data)
                weeks.add(data.local_date)
                stats["occurrences"] += 1
            self._projector.recompute_habit(tenant, user, h)
        for day in {iso_week_label(d): d for d in sorted(weeks)}.values():
            self._projector.recompute_cohort_week(tenant, user, day)
        for row in parts:
            self._projector.project_participation(
                "challenge.participation.progressed", ParticipationData.model_validate(row)
            )
        self._store.put(
            {
                "PK": user_pk(tenant, user),
                "SK": "DASH",
                "version": int(previous) + 1,
                "updated_at": self._clock.now(),
            }
        )
        self._state(scope, "COMPLETE", finished_at=self._clock.now(), **stats)
        return stats

    def _purge_user(self, tenant: str, user: str) -> None:
        pk = user_pk(tenant, user)
        items = self._store.query(pk)
        weeks = {i["local_date"] for i in items if i.get("kind") == "FACT"}
        for i in items:
            if i.get("kind") == "PARTICIPATION":
                self._store.delete(challenge_pk(i["challenge_id"]), f"P#{user}")
            if i["SK"] != "DASH":
                self._store.delete(pk, i["SK"])
        for w in {iso_week_label(date.fromisoformat(d)) for d in weeks}:
            self._store.delete(cohort_pk(tenant), f"W#{w}#U#{user}")
        self._store.delete(cohort_pk(tenant), f"M#{user}")

    # ---- challenges ------------------------------------------------------------------------------
    def rebuild_challenges(self) -> dict[str, int]:
        self._state("challenges", "RUNNING", started_at=self._clock.now())
        n = parts = 0
        after: uuid.UUID | None = None
        while True:
            with self._db.system() as conn:
                page = conn.execute(
                    text("SELECT * FROM challenge.export_challenges(:a, 200)"), {"a": after}
                ).all()
            if not page:
                break
            for row, status in page:
                after = uuid.UUID(row["challenge_id"])
                data = ChallengeCreatedData.model_validate(row)
                cancelled_at = (
                    ChallengeCancelledData.model_validate(row).cancelled_at
                    if status == "CANCELLED"
                    else None
                )
                self._projector.project_challenge_snapshot(data, status, cancelled_at)
                with self._db.system() as conn:
                    for (p,) in conn.execute(
                        text("SELECT * FROM challenge.export_participations(:c)"), {"c": after}
                    ):
                        self._projector.project_participation(
                            "challenge.participation.progressed",
                            ParticipationData.model_validate(p),
                        )
                        parts += 1
                n += 1
        self._state(
            "challenges",
            "COMPLETE",
            finished_at=self._clock.now(),
            challenges=n,
            participations=parts,
        )
        return {"challenges": n, "participations": parts}

    def rebuild_all(self) -> dict[str, int]:
        with self._db.system() as conn:
            scopes = conn.execute(text("SELECT * FROM activity.export_scopes()")).all()
        for tenant, user in scopes:
            self.rebuild_user(str(tenant), str(user))
        out = self.rebuild_challenges()
        return {"users": len(scopes), **out}
