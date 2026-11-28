"""Challenge Service business logic.

Rules that must be atomic (visibility, ownership, invitations, enrolment, immutability) live in PostgreSQL
functions (migration 0002); this layer validates input, calls Activity and User on the caller's behalf, and maps
database errors to problem responses. The API role cannot write tables directly and cannot read ``challenges``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from habitloop_common.auth import Principal
from habitloop_common.clock import Clock
from habitloop_common.database import Database
from habitloop_common.errors import ProblemError
from habitloop_common.logging import audit
from habitloop_common.metrics import Metrics
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from .schemas import (
    ChallengeCreate,
    ChallengeOut,
    ChallengePatch,
    CommunityCreate,
    CommunityOut,
    InvitationCreated,
    InvitationDecision,
    InvitationOut,
    LeaderboardEntry,
    LedgerEntryOut,
    MemberOut,
    ProgressOut,
)
from .upstream import Upstream

DB_ERRORS: dict[str, tuple[int, str, str]] = {
    "HL301": (422, "INVALID_CONFIGURATION", "The request is not a valid challenge configuration"),
    "HL302": (409, "COMMUNITY_NAME_EXISTS", "A community with this name already exists"),
    "HL304": (404, "NOT_FOUND", "Not found"),
    "HL305": (409, "OWNER_PROTECTED", "The community owner cannot leave or be removed"),
    "HL307": (403, "FORBIDDEN", "You are not allowed to do that"),
    "HL308": (
        409,
        "CHALLENGE_LOCKED",
        "The challenge rules cannot change once participants have joined",
    ),
    "HL309": (409, "CHALLENGE_CANCELLED", "The challenge is cancelled"),
    "HL310": (422, "INVITATIONS_PRIVATE_ONLY", "Invitations are only for private challenges"),
    "HL311": (422, "SELF_INVITATION", "You cannot invite yourself"),
    "HL312": (
        409,
        "ALREADY_INVITED_OR_PARTICIPATING",
        "The user is already invited or participating",
    ),
    "HL313": (409, "INVITATION_NOT_PENDING", "The invitation has already been decided"),
    "HL315": (409, "CHALLENGE_CLOSED", "The challenge has ended"),
    "HL316": (409, "ALREADY_PARTICIPATING", "You already participate in this challenge"),
    "HL317": (409, "COMPLETED_CANNOT_LEAVE", "A completed participation cannot be left"),
}
_TITLES = {403: "Forbidden", 404: "Not Found", 409: "Conflict", 422: "Unprocessable Entity"}


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _strip(row: Any) -> dict[str, Any]:
    return {k.removeprefix("out_"): v for k, v in dict(row).items()}


class ChallengeService:
    def __init__(
        self, db: Database, clock: Clock, metrics: Metrics, upstream: Upstream | None = None
    ) -> None:
        self._db = db
        self._clock = clock
        self._metrics = metrics
        self._upstream = upstream

    @contextmanager
    def _guard(self) -> Iterator[None]:
        try:
            yield
        except DBAPIError as exc:
            state = _sqlstate(
                exc
            )  # decide on the SQLSTATE first: psycopg files some HL states as outages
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

    def _now(self) -> datetime:
        return self._clock.now()

    # ---- communities ---------------------------------------------------------------------------
    def create_community(self, who: Principal, body: CommunityCreate) -> CommunityOut:
        with self._guard(), self._db.tenant(who) as conn:
            cid = conn.execute(
                text("SELECT challenge.create_community(:n, :d, :now)"),
                {"n": body.name, "d": body.description, "now": self._now()},
            ).scalar_one()
            audit("community.created", community_id=str(cid))
            return self._community(conn, cid)

    def _community(self, conn: Connection, community_id: uuid.UUID) -> CommunityOut:
        row = (
            conn.execute(
                text(
                    "SELECT c.id, c.name, c.description, c.created_at,"
                    " (SELECT count(*) FROM challenge.community_members m WHERE m.community_id = c.id) AS member_count,"
                    " me.role AS my_role"
                    " FROM challenge.communities c LEFT JOIN challenge.community_members me"
                    "   ON me.community_id = c.id AND me.user_id = challenge.ctx_user()"
                    " WHERE c.id = :id"
                ),
                {"id": community_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        return CommunityOut(**row, is_member=row["my_role"] is not None)

    def list_communities(self, who: Principal) -> list[CommunityOut]:
        with self._guard(), self._db.tenant(who) as conn:
            ids = conn.execute(
                text("SELECT id FROM challenge.communities ORDER BY lower(name), id LIMIT 100")
            ).scalars()
            return [self._community(conn, i) for i in list(ids)]

    def get_community(self, who: Principal, community_id: uuid.UUID) -> CommunityOut:
        with self._guard(), self._db.tenant(who) as conn:
            return self._community(conn, community_id)

    def community_members(self, who: Principal, community_id: uuid.UUID) -> list[MemberOut]:
        with self._guard(), self._db.tenant(who) as conn:
            self._community(conn, community_id)  # 404 when it is not in the caller's tenant
            rows = conn.execute(
                text(
                    "SELECT user_id, role, joined_at FROM challenge.community_members"
                    " WHERE community_id = :c ORDER BY joined_at, user_id"
                ),
                {"c": community_id},
            ).mappings()
            return [MemberOut(**r) for r in rows]

    def join_community(self, who: Principal, community_id: uuid.UUID) -> CommunityOut:
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT challenge.join_community(:c, :now)"),
                {"c": community_id, "now": self._now()},
            )
            return self._community(conn, community_id)

    def leave_community(self, who: Principal, community_id: uuid.UUID) -> None:
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(text("SELECT challenge.leave_community(:c)"), {"c": community_id})

    def remove_member(self, who: Principal, community_id: uuid.UUID, user_id: uuid.UUID) -> None:
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT challenge.remove_community_member(:c, :u)"),
                {"c": community_id, "u": user_id},
            )

    # ---- challenges ----------------------------------------------------------------------------
    def create_challenge(self, who: Principal, body: ChallengeCreate) -> ChallengeOut:
        with self._guard(), self._db.tenant(who) as conn:
            cid = conn.execute(
                text("SELECT challenge.create_challenge(:n, :d, :v, :t, :s, :e, :c, :now)"),
                {
                    "n": body.name,
                    "d": body.description,
                    "v": body.visibility,
                    "t": body.target_value,
                    "s": body.starts_on,
                    "e": body.ends_on,
                    "c": body.community_id,
                    "now": self._now(),
                },
            ).scalar_one()
            audit("challenge.created", challenge_id=str(cid), visibility=body.visibility)
            self._metrics.emit("ChallengeCreated")
            return self._one(conn, cid)

    def _query(
        self,
        conn: Connection,
        scope: str,
        challenge_id: uuid.UUID | None,
        community_id: uuid.UUID | None,
        limit: int,
    ) -> list[ChallengeOut]:
        rows = conn.execute(
            text("SELECT * FROM challenge.list_challenges(:s, :id, :c, :l, :now)"),
            {"s": scope, "id": challenge_id, "c": community_id, "l": limit, "now": self._now()},
        ).mappings()
        out = []
        for r in rows:
            d = _strip(r)
            d["my_participation_status"] = d.pop("my_status")
            d["my_invitation_id"] = d.pop("my_invitation_id")
            out.append(ChallengeOut(**d))
        return out

    def _one(self, conn: Connection, challenge_id: uuid.UUID) -> ChallengeOut:
        found = self._query(conn, "feed", challenge_id, None, 1)
        if not found:  # hidden private challenges look exactly like missing ones
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        return found[0]

    def list_challenges(
        self, who: Principal, scope: str, community_id: uuid.UUID | None, limit: int
    ) -> list[ChallengeOut]:
        with self._guard(), self._db.tenant(who) as conn:
            return self._query(conn, scope, None, community_id, limit)

    def get_challenge(self, who: Principal, challenge_id: uuid.UUID) -> ChallengeOut:
        with self._guard(), self._db.tenant(who) as conn:
            return self._one(conn, challenge_id)

    def update_challenge(
        self, who: Principal, challenge_id: uuid.UUID, body: ChallengePatch
    ) -> ChallengeOut:
        fields = {
            k: (
                v.isoformat()
                if hasattr(v, "isoformat")
                else str(v)
                if isinstance(v, uuid.UUID)
                else v
            )
            for k, v in body.model_dump(exclude_unset=True).items()
        }
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT challenge.update_challenge(:id, CAST(:f AS jsonb), :now)"),
                {"id": challenge_id, "f": json.dumps(fields), "now": self._now()},
            )
            audit("challenge.updated", challenge_id=str(challenge_id), fields=sorted(fields))
            return self._one(conn, challenge_id)

    def cancel_challenge(self, who: Principal, challenge_id: uuid.UUID) -> ChallengeOut:
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT challenge.cancel_challenge(:id, :now)"),
                {"id": challenge_id, "now": self._now()},
            )
            audit("challenge.cancelled", challenge_id=str(challenge_id))
            return self._one(conn, challenge_id)

    # ---- participation ---------------------------------------------------------------------------
    def _resolve_habit(self, token: str, habit_id: uuid.UUID) -> tuple[str, str]:
        """Validate ownership through Activity and snapshot the alias. Returns (alias, timezone)."""
        if self._upstream is None:
            raise ProblemError(
                503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
            )
        habit = self._upstream.habit(token, habit_id)
        if habit is None:
            raise ProblemError(404, "Not Found", "Habit not found", code="HABIT_NOT_FOUND")
        if habit.status != "ACTIVE":
            raise ProblemError(409, "Conflict", "The habit is archived", code="HABIT_NOT_ACTIVE")
        try:
            ZoneInfo(habit.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ProblemError(
                503, "Service Unavailable", "Unusable habit time zone", code="UPSTREAM_UNAVAILABLE"
            ) from exc
        return self._upstream.alias(token), habit.timezone

    def join(
        self, who: Principal, token: str, challenge_id: uuid.UUID, habit_id: uuid.UUID
    ) -> ProgressOut:
        # visibility first, so a hidden private challenge never reveals anything through habit validation
        with self._guard(), self._db.tenant(who) as conn:
            self._one(conn, challenge_id)
        alias, tz = self._resolve_habit(token, habit_id)
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT challenge.join_challenge(:c, :h, :a, :tz, :now)"),
                {"c": challenge_id, "h": habit_id, "a": alias, "tz": tz, "now": self._now()},
            )
            audit("challenge.joined", challenge_id=str(challenge_id))
            self._metrics.emit("ChallengeJoined")
            return self._progress(conn, challenge_id)

    def leave(self, who: Principal, challenge_id: uuid.UUID) -> None:
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT challenge.leave_challenge(:c, :now)"),
                {"c": challenge_id, "now": self._now()},
            )

    def progress(self, who: Principal, challenge_id: uuid.UUID) -> ProgressOut:
        with self._guard(), self._db.tenant(who) as conn:
            return self._progress(conn, challenge_id)

    def _progress(self, conn: Connection, challenge_id: uuid.UUID) -> ProgressOut:
        row = (
            conn.execute(
                text(
                    "SELECT id AS participation_id, challenge_id, habit_id, status, progress, joined_at,"
                    " completed_at, freeze_at, finalized_at IS NOT NULL AS finalized"
                    " FROM challenge.participations WHERE challenge_id = :c"
                ),
                {"c": challenge_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        target = self._one(conn, challenge_id).target_value
        entries = conn.execute(
            text(
                "SELECT local_date, counted, reason, status, state_version FROM challenge.progress_ledger"
                " WHERE participation_id = :p ORDER BY local_date"
            ),
            {"p": row["participation_id"]},
        ).mappings()
        return ProgressOut(
            **row, target_value=target, entries=[LedgerEntryOut(**e) for e in entries]
        )

    def leaderboard(
        self, who: Principal, challenge_id: uuid.UUID, limit: int
    ) -> list[LeaderboardEntry]:
        with self._guard(), self._db.tenant(who) as conn:
            rows = conn.execute(
                text("SELECT * FROM challenge.leaderboard(:c, :l, :now)"),
                {"c": challenge_id, "l": limit, "now": self._now()},
            ).mappings()
            return [LeaderboardEntry(**_strip(r)) for r in rows]

    # ---- invitations ------------------------------------------------------------------------------
    def invite(
        self, who: Principal, challenge_id: uuid.UUID, invitee: uuid.UUID
    ) -> InvitationCreated:
        with self._guard(), self._db.tenant(who) as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM challenge.create_invitation(:c, :i, :now)"),
                    {"c": challenge_id, "i": invitee, "now": self._now()},
                )
                .mappings()
                .one()
            )
            audit("challenge.invited", challenge_id=str(challenge_id))
            return InvitationCreated(
                id=row["out_id"], challenge_id=challenge_id, expires_at=row["out_expires_at"]
            )

    def my_invitations(self, who: Principal) -> list[InvitationOut]:
        with self._guard(), self._db.tenant(who) as conn:
            names = {c.id: c.name for c in self._query(conn, "mine", None, None, 100)}
            rows = conn.execute(
                text(
                    "SELECT id, challenge_id, status, created_at, expires_at FROM challenge.invitations"
                    " WHERE invitee_user_id = challenge.ctx_user() AND status = 'PENDING' AND expires_at > :now"
                    " ORDER BY created_at DESC, id"
                ),
                {"now": self._now()},
            ).mappings()
            return [InvitationOut(**r, challenge_name=names.get(r["challenge_id"])) for r in rows]

    def decide(
        self,
        who: Principal,
        token: str,
        invitation_id: uuid.UUID,
        accept: bool,
        habit_id: uuid.UUID | None,
    ) -> InvitationDecision:
        alias, tz, habit = "", "UTC", None
        if accept:
            if habit_id is None:
                raise ProblemError(
                    422, "Unprocessable Entity", "habit_id is required", code="HABIT_REQUIRED"
                )
            alias, tz = self._resolve_habit(token, habit_id)
            habit = habit_id
        with self._guard(), self._db.tenant(who) as conn:
            row = (
                conn.execute(
                    text("SELECT * FROM challenge.decide_invitation(:i, :a, :h, :al, :tz, :now)"),
                    {
                        "i": invitation_id,
                        "a": accept,
                        "h": habit,
                        "al": alias,
                        "tz": tz,
                        "now": self._now(),
                    },
                )
                .mappings()
                .one()
            )
        if row["out_result"] == "EXPIRED":
            raise ProblemError(410, "Gone", "The invitation has expired", code="INVITATION_EXPIRED")
        audit("challenge.invitation_decided", result=row["out_result"])
        return InvitationDecision(
            result=row["out_result"], participation_id=row["out_participation_id"]
        )
