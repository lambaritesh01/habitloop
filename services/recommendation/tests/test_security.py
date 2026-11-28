"""Authorization and database isolation for the Recommendation Service (real PostgreSQL runtime roles).

Trust boundary: these tests show the runtime role is confined by the database even if the application misbehaves. They do NOT
claim protection against an attacker who already holds the role's credentials (such a caller can set any tenant context).
"""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

pytestmark = pytest.mark.integration
REC = "/api/recommendation/v1"
CTX = text(
    "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true), set_config('app.role', :r, true)"
)
NOW = "2026-12-29T10:00:00+00:00"
EXPECTED_FUNCTIONS = {
    "ctx_tenant", "ctx_user", "create_recommendation", "mark_stale", "expire_due", "begin_accept", "complete_accept", "dismiss",
}  # fmt: skip


def payload(habit: uuid.UUID, fingerprint: str | None = None) -> str:
    sched = {
        "frequency": "DAILY",
        "weekdays": [1, 2, 3, 4, 5, 6, 7],
        "window_start": "07:00:00",
        "window_end": "21:00:00",
        "timezone": "Europe/Berlin",
    }
    return json.dumps({
        "rule": "R1", "type": "TIMING_SHIFT", "algorithm_version": "t", "source_schedule_version_id": str(uuid.uuid4()),
        "source_schedule_version": 1, "observation_from": "2026-12-01", "observation_to": "2026-12-28", "as_of_date": "2026-12-29",
        "analytics_revision": 1, "analytics_dashboard_version": 1, "analytics_summary_updated_at": NOW,
        "original_schedule": sched, "proposed_schedule": {**sched, "window_start": "18:00:00"}, "evidence": {}, "explanation": "x",
        "confidence": "0.5000", "fingerprint": fingerprint or uuid.uuid4().hex + uuid.uuid4().hex, "expires_at": "2027-01-12T10:00:00+00:00",
    })  # fmt: skip


@pytest.fixture
def engines(urls):
    made = {
        k: create_engine(urls[k], pool_size=1, max_overflow=0)
        for k in ("recommendation", "migrator", "activity", "user", "challenge")
    }
    yield made
    for e in made.values():
        e.dispose()


def ctx(conn, tenant, user, role="MEMBER"):
    conn.execute(CTX, {"t": str(tenant), "u": str(user), "r": role})


@pytest.fixture
def seeded(engines):
    """Two owners in tenant A and one in tenant B, each with an open recommendation (created through the definer function)."""
    ta, tb = uuid.uuid4(), uuid.uuid4()
    people = {"alice": (ta, uuid.uuid4()), "ann": (ta, uuid.uuid4()), "bob": (tb, uuid.uuid4())}
    ids = {}
    for name, (t, u) in people.items():
        with engines["recommendation"].begin() as conn:
            ctx(conn, t, u)
            ids[name] = conn.execute(
                text(
                    "SELECT out_id FROM recommendation.create_recommendation(:h, CAST(:p AS jsonb), :now)"
                ),
                {"h": uuid.uuid4(), "p": payload(uuid.uuid4()), "now": NOW},
            ).scalar_one()
    yield people, ids
    with engines["migrator"].begin() as conn:
        conn.execute(
            text(
                "DELETE FROM recommendation.recommendations WHERE tenant_id = ANY(CAST(:t AS uuid[]))"
            ),
            {"t": [str(ta), str(tb)]},
        )


def test_row_level_security_isolates_tenants_and_users_even_for_administrators(engines, seeded):
    people, ids = seeded
    (ta, alice), (_, _ann), (tb, bob) = people["alice"], people["ann"], people["bob"]
    with engines["recommendation"].begin() as conn:
        ctx(conn, ta, alice)
        assert conn.execute(
            text("SELECT id FROM recommendation.recommendations")
        ).scalars().all() == [ids["alice"]]
        ctx(
            conn, ta, alice, "TENANT_ADMIN"
        )  # an administrator still sees only their own recommendations
        assert conn.execute(
            text("SELECT id FROM recommendation.recommendations")
        ).scalars().all() == [ids["alice"]]
        ctx(conn, tb, bob)
        assert conn.execute(
            text("SELECT id FROM recommendation.recommendations")
        ).scalars().all() == [ids["bob"]]
        ctx(conn, tb, alice)  # right user id, wrong tenant
        assert (
            conn.execute(text("SELECT count(*) FROM recommendation.recommendations")).scalar_one()
            == 0
        )
        assert (
            conn.execute(text("SELECT count(*) FROM recommendation.status_history")).scalar_one()
            == 0
        )


def test_no_context_means_no_rows_and_the_functions_refuse(engines, seeded):
    with engines["recommendation"].begin() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM recommendation.recommendations")).scalar_one()
            == 0
        )
    with pytest.raises(DBAPIError) as exc, engines["recommendation"].begin() as conn:
        conn.execute(
            text("SELECT * FROM recommendation.begin_accept(:i, :n)"), {"i": uuid.uuid4(), "n": NOW}
        )
    assert getattr(exc.value.orig, "sqlstate", None) == "HL500"


def test_the_functions_cannot_touch_another_owners_recommendation(engines, seeded):
    people, ids = seeded
    (ta, _alice), (_, ann) = people["alice"], people["ann"]
    for sql in ("SELECT * FROM recommendation.begin_accept(:i, :n)", "SELECT * FROM recommendation.dismiss(:i, 'x', :n)",
                "SELECT * FROM recommendation.mark_stale(:i, 'x', :n)"):  # fmt: skip
        with pytest.raises(DBAPIError) as exc, engines["recommendation"].begin() as conn:
            ctx(conn, ta, ann, "TENANT_ADMIN")  # same tenant, administrator, not the owner
            conn.execute(text(sql), {"i": ids["alice"], "n": NOW})
        assert getattr(exc.value.orig, "sqlstate", None) == "HL501"
    with engines["migrator"].connect() as conn:
        assert (
            conn.execute(
                text("SELECT status FROM recommendation.recommendations WHERE id = :i"),
                {"i": ids["alice"]},
            ).scalar_one()
            == "ACTIVE"
        )


def test_the_runtime_role_has_no_direct_write_privilege(engines, seeded):
    people, _ids = seeded
    ta, alice = people["alice"]
    for sql in (
        "UPDATE recommendation.recommendations SET status = 'ACCEPTED'",
        "DELETE FROM recommendation.recommendations",
        "INSERT INTO recommendation.status_history (recommendation_id, tenant_id, user_id, to_status, at) VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'ACTIVE', now())",
        "TRUNCATE recommendation.recommendations",
    ):
        with pytest.raises(ProgrammingError), engines["recommendation"].begin() as conn:
            ctx(conn, ta, alice)
            conn.execute(text(sql))


def test_cross_schema_access_is_denied_in_both_directions(engines, seeded):
    for sql in ("SELECT 1 FROM users.users LIMIT 1", "SELECT 1 FROM activity.habits LIMIT 1", "SELECT 1 FROM challenge.challenges LIMIT 1",
                "SELECT 1 FROM integration.raw_events LIMIT 1", "SELECT activity.ctx_user()"):  # fmt: skip
        with pytest.raises(ProgrammingError), engines["recommendation"].begin() as conn:
            conn.execute(text(sql))
    for role in (
        "activity",
        "user",
        "challenge",
    ):  # other services cannot read the recommendation schema either
        with pytest.raises(ProgrammingError), engines[role].begin() as conn:
            conn.execute(text("SELECT 1 FROM recommendation.recommendations LIMIT 1"))


def test_privileges_are_least_privilege_and_public_has_no_execute(engines):
    with engines["migrator"].connect() as conn:
        public = (
            conn.execute(
                text(
                    "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace, "
                    "aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
                    "WHERE n.nspname = 'recommendation' AND a.grantee = 0 AND a.privilege_type = 'EXECUTE'"
                )
            )
            .scalars()
            .all()
        )
        runnable = set(
            conn.execute(
                text(
                    "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'recommendation' AND has_function_privilege('svc_recommendation', p.oid, 'EXECUTE')"
                )
            )
            .scalars()
            .all()
        )
        table_rights = conn.execute(
            text(
                "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
                "WHERE grantee = 'svc_recommendation' AND table_schema = 'recommendation'"
            )
        ).all()
        security = conn.execute(
            text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'recommendation' AND relkind = 'r' AND relname <> 'alembic_version'"
            )
        ).all()
        definer = conn.execute(
            text(
                "SELECT p.proname, p.prosecdef, p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'recommendation' AND p.proname = ANY(:f)"
            ),
            {"f": sorted(EXPECTED_FUNCTIONS - {"ctx_tenant", "ctx_user"})},
        ).all()
    assert public == []
    assert runnable == EXPECTED_FUNCTIONS
    assert {(t, p) for t, p in table_rights} == {
        ("recommendations", "SELECT"),
        ("status_history", "SELECT"),
    }
    assert all(rls and forced for _, rls, forced in security) and len(security) == 2
    assert all(
        secdef and any("search_path" in c for c in (cfg or [])) for _, secdef, cfg in definer
    )


def test_the_proposal_is_immutable_and_history_is_append_only(engines, seeded):
    _people, ids = seeded
    for sql, state in (
        (
            "UPDATE recommendation.recommendations SET proposed_schedule = '{}'::jsonb WHERE id = :i",
            "HL506",
        ),
        (
            "UPDATE recommendation.recommendations SET fingerprint = repeat('a', 64) WHERE id = :i",
            "HL506",
        ),
        (
            "UPDATE recommendation.status_history SET reason = 'x' WHERE recommendation_id = :i",
            "HL506",
        ),
        ("DELETE FROM recommendation.status_history WHERE recommendation_id = :i", "HL506"),
    ):
        with pytest.raises(DBAPIError) as exc, engines["migrator"].begin() as conn:
            conn.execute(text(sql), {"i": ids["alice"]})
        assert getattr(exc.value.orig, "sqlstate", None) == state


def test_a_decided_recommendation_cannot_change_status(engines, seeded):
    people, ids = seeded
    ta, alice = people["alice"]
    with engines["recommendation"].begin() as conn:
        ctx(conn, ta, alice)
        assert (
            conn.execute(
                text("SELECT out_status FROM recommendation.dismiss(:i, 'no', :n)"),
                {"i": ids["alice"], "n": NOW},
            ).scalar_one()
            == "DISMISSED"
        )
    with pytest.raises(DBAPIError) as exc, engines["migrator"].begin() as conn:
        conn.execute(
            text(
                "UPDATE recommendation.recommendations SET status = 'ACTIVE', decided_at = NULL WHERE id = :i"
            ),
            {"i": ids["alice"]},
        )
    assert getattr(exc.value.orig, "sqlstate", None) == "HL506"


def test_at_most_one_open_recommendation_per_habit(engines):
    t, u, habit = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        with engines["recommendation"].begin() as conn:
            ctx(conn, t, u)
            first = conn.execute(
                text(
                    "SELECT out_id FROM recommendation.create_recommendation(:h, CAST(:p AS jsonb), :n)"
                ),
                {"h": habit, "p": payload(habit, "a" * 64), "n": NOW},
            ).scalar_one()
        with engines["recommendation"].begin() as conn:
            ctx(conn, t, u)
            row = conn.execute(
                text(
                    "SELECT * FROM recommendation.create_recommendation(:h, CAST(:p AS jsonb), :n)"
                ),
                {"h": habit, "p": payload(habit, "a" * 64), "n": NOW},
            ).one()
            assert (row.out_id, row.out_created) == (
                first,
                False,
            )  # the identical fingerprint is not duplicated
            row = conn.execute(
                text(
                    "SELECT * FROM recommendation.create_recommendation(:h, CAST(:p AS jsonb), :n)"
                ),
                {"h": habit, "p": payload(habit, "b" * 64), "n": NOW},
            ).one()
            assert (
                row.out_created is True
            )  # a different proposal replaces the old one, which becomes STALE
        with engines["migrator"].connect() as conn:
            states = dict(
                conn.execute(
                    text(
                        "SELECT fingerprint, status FROM recommendation.recommendations WHERE habit_id = :h"
                    ),
                    {"h": habit},
                ).all()
            )
            assert states == {"a" * 64: "STALE", "b" * 64: "ACTIVE"}
        with (
            pytest.raises(DBAPIError) as exc,
            engines["migrator"].begin() as conn,
        ):  # the index itself forbids two open rows
            conn.execute(
                text(
                    "INSERT INTO recommendation.recommendations (tenant_id, user_id, habit_id, rule, type, algorithm_version, "
                    "source_schedule_version_id, source_schedule_version, observation_from, observation_to, as_of_date, original_schedule, "
                    "proposed_schedule, evidence, explanation, confidence, fingerprint, created_at, updated_at, expires_at) "
                    "SELECT tenant_id, user_id, habit_id, rule, type, algorithm_version, source_schedule_version_id, source_schedule_version, "
                    "observation_from, observation_to, as_of_date, original_schedule, proposed_schedule, evidence, explanation, confidence, "
                    "repeat('c', 64), created_at, updated_at, expires_at FROM recommendation.recommendations WHERE habit_id = :h AND status = 'ACTIVE'"
                ),
                {"h": habit},
            )
        assert getattr(exc.value.orig, "sqlstate", None) == "23505"
    finally:
        with engines["migrator"].begin() as conn:
            conn.execute(
                text("DELETE FROM recommendation.recommendations WHERE habit_id = :h"), {"h": habit}
            )


def test_pooled_connection_never_carries_a_previous_requests_identity(engines, seeded):
    people, _ids = seeded
    ta, alice = people["alice"]
    engine = engines[
        "recommendation"
    ]  # pool_size=1: every transaction reuses the same physical connection
    with engine.begin() as conn:
        ctx(conn, ta, alice)
        assert (
            conn.execute(text("SELECT count(*) FROM recommendation.recommendations")).scalar_one()
            == 1
        )
        pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
    with engine.begin() as conn:
        assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
        assert (
            conn.execute(
                text("SELECT coalesce(current_setting('app.user_id', true), '')")
            ).scalar_one()
            == ""
        )
        assert (
            conn.execute(text("SELECT count(*) FROM recommendation.recommendations")).scalar_one()
            == 0
        )


# ---- HTTP-level authorization ---------------------------------------------------------------------
@pytest.fixture
def owned(world):
    alice = world.person()
    world.at(2026, 12, 1, 5)
    habit = world.habit(alice)
    world.prepare(alice, habit, date(2026, 12, 1), 28, lambda d: 18.5)
    rec = world.generate(alice, habit).json()["recommendation"]
    return alice, habit, rec["id"]


def test_other_users_and_administrators_receive_404_everywhere(world, owned):
    alice, habit, rec_id = owned
    same_tenant = world.person(alice.tenant_id)
    admin = world.person(alice.tenant_id, "TENANT_ADMIN")
    other_tenant = world.person()
    for stranger in (same_tenant, admin, other_tenant):
        assert (
            world.rec.get(f"{REC}/recommendations/{rec_id}", headers=stranger.auth).status_code
            == 404
        )
        assert world.accept(stranger, rec_id).status_code == 404
        assert world.dismiss(stranger, rec_id).status_code == 404
        assert world.rec.get(f"{REC}/recommendations", headers=stranger.auth).json() == []
        assert world.generate(stranger, habit).status_code == 404
    assert (
        world.rec.get(f"{REC}/recommendations/{rec_id}", headers=alice.auth).json()["status"]
        == "ACTIVE"
    )  # untouched
    assert len(world.versions(alice, habit)) == 1


def test_missing_or_invalid_tokens_are_rejected(world, owned):
    alice, habit, rec_id = owned
    paths = [("GET", f"{REC}/recommendations"), ("GET", f"{REC}/recommendations/{rec_id}"),
             ("POST", f"{REC}/recommendations/{rec_id}/accept"), ("POST", f"{REC}/recommendations/{rec_id}/dismiss"),
             ("POST", f"{REC}/recommendations/generate")]  # fmt: skip
    for method, path in paths:
        assert world.rec.request(method, path, json={"habit_id": habit}).status_code == 401
        assert (
            world.rec.request(
                method,
                path,
                headers={"Authorization": "Bearer not.a.jwt"},
                json={"habit_id": habit},
            ).status_code
            == 401
        )
    assert world.rec.get(f"{REC}/recommendations/{rec_id}", headers=alice.auth).status_code == 200


def test_identity_comes_only_from_the_verified_token(world, owned):
    alice, habit, rec_id = owned
    eve = world.person()
    forged = {**eve.auth, "X-Tenant-Id": alice.tenant_id, "X-User-Id": alice.user_id}
    assert (
        world.rec.get(f"{REC}/recommendations/{rec_id}", headers=forged).status_code == 403
    )  # an override attempt is refused outright
    r = world.rec.post(
        f"{REC}/recommendations/generate",
        json={"habit_id": habit, "tenant_id": alice.tenant_id, "user_id": alice.user_id},
        headers=alice.auth,
    )
    assert r.status_code == 422  # unknown fields are rejected, not ignored
    assert (
        world.rec.post(
            f"{REC}/recommendations/{rec_id}/dismiss",
            json={"user_id": alice.user_id},
            headers=alice.auth,
        ).status_code
        == 422
    )
    assert (
        world.rec.get(f"{REC}/recommendations?user_id={alice.user_id}", headers=eve.auth).json()
        == []
    )


def test_the_callers_token_is_forwarded_only_to_activity_and_analytics(world, owned):
    """The caller's token is forwarded only to Activity and Analytics, and only as a Bearer credential."""
    alice, _habit, rec_id = owned
    world.link.calls.clear()
    world.accept(alice, rec_id)
    assert world.link.calls
    for _, path, headers in world.link.calls:
        assert path.startswith(("/api/activity/", "/api/analytics/"))
        assert headers["authorization"] == alice.auth["Authorization"]
