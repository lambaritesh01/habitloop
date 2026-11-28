"""Row-level security, privileges and function confinement for the Challenge schema (real PostgreSQL roles).

Trust boundary: these tests show that the runtime roles are confined by the database even if the application
misbehaves (a missing filter, an injection). They do NOT claim protection against an attacker who already holds
a role's credentials: such an attacker can set any tenant context.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

pytestmark = pytest.mark.integration
BASE = "/api/challenge/v1"
CONTEXT = text(
    "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true),"
    " set_config('app.role', :r, true)"
)
READABLE = ("communities", "community_members", "participations", "progress_ledger", "invitations")
NO_ACCESS = ("challenges", "inbox", "processed_events", "outbox", "source_watermarks")
API_FUNCTIONS = {
    "ctx_tenant", "ctx_user", "ctx_role", "create_community", "join_community", "leave_community",
    "remove_community_member", "create_challenge", "update_challenge", "cancel_challenge", "list_challenges",
    "leaderboard", "create_invitation", "decide_invitation", "join_challenge", "leave_challenge",
}  # fmt: skip
WORKER_FUNCTIONS = {
    "claim_event",
    "fail_event",
    "dead_letter_event",
    "apply_activity_event",
    "finalize_participations",
    "worker_status",
}
RELAY_FUNCTIONS = {
    "enqueue_event", "record_watermark", "relay_claim", "relay_ack", "relay_fail", "relay_status",
    "relay_low_watermark",
}  # fmt: skip


def ctx(conn, who, role="MEMBER"):
    conn.execute(CONTEXT, {"t": who.tenant_id, "u": who.user_id, "r": role})


def count(conn, table):
    return conn.execute(text(f"SELECT count(*) FROM challenge.{table}")).scalar_one()


def seed(api, client):
    """Owner in tenant A with a private challenge + invitee; a joined participant in tenant B on a public one."""
    owner = api.person()
    invitee = api.person(owner.tenant_id)
    guest = api.person()
    cid = client.post(
        f"{BASE}/communities", json={"name": "Iso " + uuid.uuid4().hex[:6]}, headers=owner.auth
    ).json()["id"]
    private = api.challenge(owner, visibility="PRIVATE")["id"]
    client.post(
        f"{BASE}/challenges/{private}/invitations",
        json={"invitee_user_id": invitee.user_id},
        headers=owner.auth,
    )
    public = api.challenge(owner)["id"]
    api.joined(guest, public)
    return owner, invitee, guest, cid, private, public


def test_no_context_means_no_rows_anywhere(api, client, svc_engine):
    seed(api, client)
    with svc_engine.connect() as conn:
        for table in READABLE:
            assert count(conn, table) == 0, table


def test_garbage_context_fails_closed(api, client, svc_engine):
    seed(api, client)
    with svc_engine.connect() as conn:
        for tenant, user in (("", ""), ("not-a-uuid", "x")):
            conn.execute(CONTEXT, {"t": tenant, "u": user, "r": "MEMBER"})
            try:
                n = count(conn, "participations")
            except DBAPIError:
                n = 0
            conn.rollback()
            assert n == 0


def test_tables_are_scoped_to_the_callers_tenant_and_user(api, client, svc_engine):
    owner, invitee, guest, _community, _private, _public = seed(api, client)
    colleague = api.person(owner.tenant_id)
    with svc_engine.connect() as conn:
        ctx(conn, guest)
        assert (
            count(conn, "participations") == 1 and count(conn, "communities") == 0
        )  # another tenant's community
        assert count(conn, "invitations") == 0 and count(conn, "community_members") == 0
        conn.rollback()
        ctx(conn, owner)
        assert (
            count(conn, "communities") == 1 and count(conn, "participations") == 0
        )  # the guest's row is not visible
        assert count(conn, "invitations") == 1  # the inviter sees the invitation
        conn.rollback()
        ctx(conn, invitee)
        assert count(conn, "invitations") == 1 and count(conn, "communities") == 1
        conn.rollback()
        ctx(conn, colleague)  # same tenant, no relationship: a plain member sees no invitation
        assert count(conn, "invitations") == 0 and count(conn, "participations") == 0
        conn.rollback()
        ctx(
            conn, colleague, role="TENANT_ADMIN"
        )  # tenant administrators see their tenant's invitations
        assert count(conn, "invitations") == 1
        conn.rollback()
        # the guest's user id presented under the owner's tenant sees nothing: tenant AND user must match
        ghost = type(guest)(owner.tenant_id, guest.user_id, "", "")
        ctx(conn, ghost)
        assert count(conn, "participations") == 0


def test_the_api_role_cannot_read_challenges_or_the_event_tables_directly(api, client, svc_engine):
    owner, *_ = seed(api, client)
    with svc_engine.connect() as conn:
        ctx(conn, owner)
        for table in NO_ACCESS:
            with pytest.raises(ProgrammingError, match="permission denied"):
                count(conn, table)
            conn.rollback()
            ctx(conn, owner)


def test_the_api_role_has_no_direct_write_access(api, client, svc_engine):
    _owner, _invitee, guest, _community, _private, _public = seed(api, client)
    statements = [
        "INSERT INTO challenge.communities (tenant_id, name, created_by) VALUES (gen_random_uuid(), 'x', gen_random_uuid())",
        "UPDATE challenge.participations SET progress = 99",
        "DELETE FROM challenge.participations",
        "UPDATE challenge.progress_ledger SET counted = true",
        "DELETE FROM challenge.invitations",
        "UPDATE challenge.challenges SET target_value = 1",
        "INSERT INTO challenge.inbox (event_id, tenant_id, event_type, envelope, payload_hash) VALUES (gen_random_uuid(), gen_random_uuid(), 'x', '{}', repeat('a', 64))",
        "TRUNCATE challenge.participations",
        "CREATE TABLE challenge.evil (id int)",
        "CREATE TABLE public.evil (id int)",
    ]
    with svc_engine.connect() as conn:
        for sql in statements:
            ctx(conn, guest)
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(sql))
            conn.rollback()


def test_functions_refuse_to_run_without_a_context(svc_engine):
    with svc_engine.connect() as conn:
        for sql in (
            "SELECT * FROM challenge.list_challenges('feed', NULL, NULL, 10, now())",
            "SELECT challenge.create_community('abc', NULL, now())",
        ):
            with pytest.raises(DBAPIError) as caught:
                conn.execute(text(sql))
            assert getattr(caught.value.orig, "sqlstate", None) == "HL300"
            conn.rollback()


def test_function_identity_comes_from_the_context_not_from_parameters(
    api, client, svc_engine, migrator_engine
):
    _owner, _invitee, _guest, _community, private, public = seed(api, client)
    stranger = api.person()
    with svc_engine.connect() as conn:
        ctx(conn, stranger)
        # even with the private challenge's id, a caller without a relationship sees nothing
        rows = conn.execute(
            text(
                "SELECT * FROM challenge.list_challenges('feed', CAST(:id AS uuid), NULL, 10, now())"
            ),
            {"id": private},
        ).all()
        assert rows == []
        with pytest.raises(DBAPIError) as caught:
            conn.execute(
                text(
                    "SELECT * FROM challenge.create_invitation(CAST(:c AS uuid), gen_random_uuid(), now())"
                ),
                {"c": private},
            )
        assert getattr(caught.value.orig, "sqlstate", None) == "HL304"
        conn.rollback()
        ctx(conn, stranger)
        with pytest.raises(DBAPIError) as caught:
            conn.execute(
                text("SELECT challenge.cancel_challenge(CAST(:c AS uuid), now())"), {"c": public}
            )
        assert (
            getattr(caught.value.orig, "sqlstate", None) == "HL307"
        )  # visible, but not theirs to cancel


def test_the_leaderboard_function_returns_only_alias_progress_rank(api, client, svc_engine):
    _owner, _invitee, _guest, _community, _private, public = seed(api, client)
    stranger = api.person()
    with svc_engine.connect() as conn:
        ctx(conn, stranger)
        result = conn.execute(
            text("SELECT * FROM challenge.leaderboard(CAST(:c AS uuid), 10, now())"), {"c": public}
        )
        assert list(result.keys()) == ["out_rank", "out_alias", "out_progress", "out_is_me"]


def test_pooled_connections_do_not_leak_context(api, client, svc_engine):
    _owner, _invitee, guest, _community, _private, _public = seed(api, client)
    with svc_engine.connect() as conn:
        with conn.begin():
            ctx(conn, guest)
            assert count(conn, "participations") == 1
        with conn.begin():
            assert count(conn, "participations") == 0
            assert conn.execute(
                text("SELECT current_setting('app.tenant_id', true)")
            ).scalar_one() in ("", None)


@pytest.mark.parametrize(
    "role", ["svc_challenge", "svc_relay", "svc_challenge_worker", "svc_scheduler"]
)
def test_service_roles_are_unprivileged(migrator_engine, role):
    with migrator_engine.connect() as conn:
        attrs = conn.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolreplication FROM pg_roles WHERE rolname = :r"
            ),
            {"r": role},
        ).one()
    assert tuple(attrs) == (False, False, False, False, False)


def test_rls_is_enabled_and_forced_on_every_table(migrator_engine):
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n"
                " ON n.oid = c.relnamespace WHERE n.nspname = 'challenge' AND c.relkind = 'r' AND c.relname <> 'alembic_version'"
            )
        ).all()
    assert {r.relname for r in rows} == set(READABLE) | set(NO_ACCESS)
    assert all(r.relrowsecurity and r.relforcerowsecurity for r in rows), rows


def test_function_privileges_match_the_documented_access_paths(migrator_engine):
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, p.prosecdef, p.proconfig,"
                " has_function_privilege('public', p.oid, 'EXECUTE') AS pub,"
                " has_function_privilege('svc_challenge', p.oid, 'EXECUTE') AS api,"
                " has_function_privilege('svc_relay', p.oid, 'EXECUTE') AS relay,"
                " has_function_privilege('svc_challenge_worker', p.oid, 'EXECUTE') AS worker,"
                " has_function_privilege('svc_user', p.oid, 'EXECUTE') AS user_role,"
                " has_function_privilege('svc_activity', p.oid, 'EXECUTE') AS activity_role,"
                " has_function_privilege('svc_scheduler', p.oid, 'EXECUTE') AS scheduler"
                " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'challenge'"
            )
        ).all()
    by_role = {
        "api": {r.proname for r in rows if r.api},
        "relay": {r.proname for r in rows if r.relay},
        "worker": {r.proname for r in rows if r.worker},
    }
    assert (
        by_role["api"] == API_FUNCTIONS
        and by_role["relay"] == RELAY_FUNCTIONS
        and by_role["worker"] == WORKER_FUNCTIONS
    )
    for r in rows:
        assert not r.pub, r.proname
        assert not (r.user_role or r.activity_role or r.scheduler), (
            r.proname
        )  # no other service touches this schema
        if r.proname not in ("ctx_tenant", "ctx_user", "ctx_role", "require_ctx") and (
            r.api or r.relay or r.worker
        ):
            assert r.prosecdef, r.proname
            assert r.proconfig and any(c.startswith("search_path=") for c in r.proconfig), r.proname
    internal = {r.proname for r in rows} - API_FUNCTIONS - RELAY_FUNCTIONS - WORKER_FUNCTIONS
    assert {
        "_enroll",
        "_can_see",
        "_can_manage",
        "require_ctx",
        "_emit",
        "challenges_emit",
        "participations_emit",
        "_participation_payload",
    } <= internal  # helpers: no runtime role can call them


def test_the_api_role_cannot_forge_progress_or_inject_events(api, client, svc_engine):
    owner, *_ = seed(api, client)
    with svc_engine.connect() as conn:
        for sql in (
            "SELECT * FROM challenge.apply_activity_event(1, now())",
            "SELECT challenge.enqueue_event('{}'::jsonb, now())",
            "SELECT * FROM challenge.claim_event(now())",
            "SELECT challenge.finalize_participations(now())",
            "SELECT challenge._enroll(gen_random_uuid(), gen_random_uuid(), 'x', 'UTC', now(), NULL)",
        ):
            ctx(conn, owner)
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(sql))
            conn.rollback()


def test_worker_and_relay_roles_have_no_table_access_and_cannot_call_each_others_functions(urls):
    for role, forbidden in (
        (
            "worker",
            (
                "SELECT 1 FROM challenge.inbox",
                "SELECT 1 FROM challenge.participations",
                "SELECT challenge.enqueue_event('{}'::jsonb, now())",
                "SELECT challenge.create_community('abc', NULL, now())",
                "SELECT 1 FROM activity.habits",
            ),
        ),
        (
            "relay",
            (
                "SELECT 1 FROM challenge.inbox",
                "SELECT 1 FROM activity.outbox",
                "SELECT * FROM challenge.claim_event(now())",
                "SELECT * FROM challenge.apply_activity_event(1, now())",
                "SELECT * FROM activity.close_overdue(now(), 'x')",
            ),
        ),
    ):
        engine = create_engine(urls[role])
        try:
            with engine.connect() as conn:
                for sql in forbidden:
                    with pytest.raises(ProgrammingError, match="permission denied"):
                        conn.execute(text(sql))
                    conn.rollback()
        finally:
            engine.dispose()


def test_the_worker_can_only_apply_events_that_are_already_in_the_inbox(urls):
    engine = create_engine(urls["worker"])
    try:
        with engine.connect() as conn:
            with pytest.raises(DBAPIError) as caught:
                conn.execute(text("SELECT * FROM challenge.apply_activity_event(999999999, now())"))
            assert getattr(caught.value.orig, "sqlstate", None) == "HL304"
    finally:
        engine.dispose()


def test_the_api_role_cannot_read_other_service_schemas(svc_engine):
    with svc_engine.connect() as conn:
        for sql in (
            "SELECT 1 FROM users.users",
            "SELECT 1 FROM activity.habits",
            "SELECT 1 FROM activity.outbox",
            "SELECT 1 FROM integration.connections",
        ):
            with pytest.raises(DBAPIError):
                conn.execute(text(sql))
            conn.rollback()
