"""Communities, challenges, visibility, invitations, participation and the leaderboard (real PostgreSQL)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.integration
BASE = "/api/challenge/v1"


# ---- communities -----------------------------------------------------------------------------------
def test_community_lifecycle_inside_a_tenant(api, client):
    owner = api.person()
    member = api.person(owner.tenant_id)
    stranger = api.person()  # another tenant
    r = client.post(
        f"{BASE}/communities", json={"name": "Runners", "description": "Early"}, headers=owner.auth
    )
    assert r.status_code == 201 and r.json()["my_role"] == "OWNER" and r.json()["member_count"] == 1
    cid = r.json()["id"]
    assert (
        client.post(f"{BASE}/communities", json={"name": "runners"}, headers=owner.auth).json()[
            "code"
        ]
        == "COMMUNITY_NAME_EXISTS"
    )
    assert [c["id"] for c in client.get(f"{BASE}/communities", headers=member.auth).json()] == [cid]
    r = client.post(f"{BASE}/communities/{cid}/join", headers=member.auth)
    assert (
        r.status_code == 200 and r.json()["member_count"] == 2 and r.json()["my_role"] == "MEMBER"
    )
    assert len(client.get(f"{BASE}/communities/{cid}/members", headers=member.auth).json()) == 2
    # other tenants never see it
    assert client.get(f"{BASE}/communities/{cid}", headers=stranger.auth).status_code == 404
    assert client.get(f"{BASE}/communities", headers=stranger.auth).json() == []
    assert client.post(f"{BASE}/communities/{cid}/join", headers=stranger.auth).status_code == 404
    # the owner cannot leave; a member can; only the owner or an administrator removes members
    assert (
        client.post(f"{BASE}/communities/{cid}/leave", headers=owner.auth).json()["code"]
        == "OWNER_PROTECTED"
    )
    other = api.person(owner.tenant_id)
    client.post(f"{BASE}/communities/{cid}/join", headers=other.auth)
    assert (
        client.delete(
            f"{BASE}/communities/{cid}/members/{other.user_id}", headers=member.auth
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"{BASE}/communities/{cid}/members/{other.user_id}", headers=owner.auth
        ).status_code
        == 204
    )
    assert (
        client.delete(
            f"{BASE}/communities/{cid}/members/{owner.user_id}", headers=owner.auth
        ).json()["code"]
        == "OWNER_PROTECTED"
    )
    assert client.post(f"{BASE}/communities/{cid}/leave", headers=member.auth).status_code == 204
    admin = api.person(owner.tenant_id, role="TENANT_ADMIN")
    client.post(f"{BASE}/communities/{cid}/join", headers=other.auth)
    assert (
        client.delete(
            f"{BASE}/communities/{cid}/members/{other.user_id}", headers=admin.auth
        ).status_code
        == 204
    )


def test_a_challenge_can_belong_to_a_community_the_creator_is_in(api, client):
    owner = api.person()
    outsider = api.person(owner.tenant_id)
    cid = client.post(f"{BASE}/communities", json={"name": "Team A"}, headers=owner.auth).json()[
        "id"
    ]
    ch = api.challenge(owner, community_id=cid)
    assert ch["community_id"] == cid
    r = client.post(
        f"{BASE}/challenges",
        json={
            "name": "Nope",
            "visibility": "PUBLIC",
            "target_value": 1,
            "starts_on": "2026-12-05",
            "ends_on": "2026-12-06",
            "community_id": cid,
        },
        headers=outsider.auth,
    )
    assert r.status_code == 404
    listed = client.get(f"{BASE}/challenges?community_id={cid}", headers=owner.auth).json()
    assert [c["id"] for c in listed] == [ch["id"]]


# ---- challenge creation and validation --------------------------------------------------------------
def test_create_a_public_and_a_private_challenge(api, client):
    me = api.person()
    pub = api.challenge(me, visibility="PUBLIC", name="Open to all")
    priv = api.challenge(me, visibility="PRIVATE", name="Just us")
    assert (
        pub["can_manage"]
        and pub["status"] == "ACTIVE"
        and pub["phase"] == "RUNNING"
        and pub["participant_count"] == 0
    )
    assert priv["visibility"] == "PRIVATE" and priv["target_type"] == "COMPLETIONS"
    assert "tenant" not in str(pub).lower() and "created_by" not in pub  # no internal identifiers


@pytest.mark.parametrize(
    "override",
    [
        {"target_value": 0},
        {"target_value": 1001},
        {"name": "ab"},
        {"name": "x" * 81},
        {"visibility": "SECRET"},
        {"starts_on": "2026-12-10", "ends_on": "2026-12-09"},
        {"starts_on": "2026-01-01", "ends_on": "2027-06-01"},
        {"starts_on": "2026-01-01", "ends_on": "2026-02-01"},  # already over
        {"tenant_id": str(uuid.uuid4())},
        {"created_by": str(uuid.uuid4())},
        {"target_type": "STREAK"},
    ],
)
def test_invalid_challenge_configuration_is_rejected(api, client, override):
    me = api.person()
    body = {
        "name": "Valid name",
        "visibility": "PUBLIC",
        "target_value": 3,
        "starts_on": "2026-12-05",
        "ends_on": "2026-12-15",
        **override,
    }
    assert client.post(f"{BASE}/challenges", json=body, headers=me.auth).status_code == 422
    assert client.get(f"{BASE}/challenges?scope=mine", headers=me.auth).json() == []


def test_unknown_scope_and_bad_limits_are_rejected(api, client):
    me = api.person()
    assert client.get(f"{BASE}/challenges?scope=everything", headers=me.auth).status_code == 422
    assert client.get(f"{BASE}/challenges?limit=0", headers=me.auth).status_code == 422


# ---- visibility --------------------------------------------------------------------------------------
def test_public_challenges_are_discoverable_across_tenants_without_owner_details(api, client):
    owner = api.person()
    viewer = api.person()  # another tenant
    ch = api.challenge(owner)
    seen = client.get(f"{BASE}/challenges?scope=public", headers=viewer.auth).json()
    assert ch["id"] in [c["id"] for c in seen]
    one = client.get(f"{BASE}/challenges/{ch['id']}", headers=viewer.auth).json()
    assert one["can_manage"] is False and one["my_participation_status"] is None
    for forbidden in (owner.tenant_id, owner.user_id):
        assert forbidden not in str(one)
    assert (
        client.get(f"{BASE}/challenges/{ch['id']}", headers=viewer.auth).json()["participant_count"]
        == 0
    )


def test_private_challenges_are_hidden_from_everyone_without_a_relationship(api, client):
    owner = api.person(role="TENANT_ADMIN")
    colleague = api.person(owner.tenant_id)
    admin = api.person(owner.tenant_id, role="TENANT_ADMIN")
    stranger = api.person()
    ch = api.challenge(owner, visibility="PRIVATE")
    c = ch["id"]
    assert client.get(f"{BASE}/challenges/{c}", headers=owner.auth).status_code == 200
    assert client.get(f"{BASE}/challenges/{c}", headers=admin.auth).json()["can_manage"] is True
    for who in (colleague, stranger):  # a plain colleague has no relationship either
        assert client.get(f"{BASE}/challenges/{c}", headers=who.auth).status_code == 404
        assert c not in [x["id"] for x in client.get(f"{BASE}/challenges", headers=who.auth).json()]
        assert client.get(f"{BASE}/challenges/{c}/leaderboard", headers=who.auth).status_code == 404
        assert client.post(f"{BASE}/challenges/{c}/cancel", headers=who.auth).status_code == 404
        assert (
            client.patch(
                f"{BASE}/challenges/{c}", json={"name": "hijack"}, headers=who.auth
            ).status_code
            == 404
        )
        assert api.join(who, c).status_code == 404
        assert (
            client.post(
                f"{BASE}/challenges/{c}/invitations",
                json={"invitee_user_id": who.user_id},
                headers=who.auth,
            ).status_code
            == 404
        )


def test_scopes_partition_what_the_caller_can_see(api, client):
    me, other = api.person(), api.person()
    mine = api.challenge(me, visibility="PRIVATE")
    theirs = api.challenge(other, visibility="PUBLIC")

    def ids(scope):
        return {
            c["id"] for c in client.get(f"{BASE}/challenges?scope={scope}", headers=me.auth).json()
        }

    assert mine["id"] in ids("mine") and theirs["id"] not in ids("mine")
    assert theirs["id"] in ids("public") and mine["id"] not in ids("public")
    assert {mine["id"], theirs["id"]} <= ids("feed")


# ---- management and immutability --------------------------------------------------------------------
def test_only_the_creator_or_an_administrator_manages_a_public_challenge(api, client):
    owner = api.person()
    admin = api.person(owner.tenant_id, role="TENANT_ADMIN")
    other_admin = api.person(
        role="TENANT_ADMIN"
    )  # an administrator of ANOTHER tenant has no rights here
    colleague = api.person(owner.tenant_id)
    c = api.challenge(owner)["id"]
    for who in (colleague, other_admin):
        assert (
            client.patch(
                f"{BASE}/challenges/{c}", json={"name": "Changed by x"}, headers=who.auth
            ).status_code
            == 403
        )
        assert client.post(f"{BASE}/challenges/{c}/cancel", headers=who.auth).status_code == 403
    assert (
        client.patch(
            f"{BASE}/challenges/{c}", json={"name": "Renamed by owner"}, headers=owner.auth
        ).json()["name"]
        == "Renamed by owner"
    )
    assert (
        client.patch(
            f"{BASE}/challenges/{c}", json={"description": "d"}, headers=admin.auth
        ).status_code
        == 200
    )


def test_rules_are_editable_until_the_first_participant_joins_then_locked(api, client):
    owner, joiner = api.person(), api.person()
    c = api.challenge(owner)["id"]
    r = client.patch(
        f"{BASE}/challenges/{c}",
        json={"target_value": 5, "ends_on": "2026-12-20"},
        headers=owner.auth,
    )
    assert (
        r.status_code == 200
        and r.json()["target_value"] == 5
        and r.json()["ends_on"] == "2026-12-20"
    )
    api.joined(joiner, c)
    for locked in (
        {"target_value": 1},
        {"starts_on": "2026-12-06"},
        {"ends_on": "2026-12-30"},
        {"visibility": "PRIVATE"},
    ):
        r = client.patch(f"{BASE}/challenges/{c}", json=locked, headers=owner.auth)
        assert r.status_code == 409 and r.json()["code"] == "CHALLENGE_LOCKED", locked
    assert (
        client.patch(
            f"{BASE}/challenges/{c}",
            json={"name": "Still renamable", "description": None},
            headers=owner.auth,
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "body", [{}, {"name": None}, {"target_value": None}, {"unknown": 1}, {"ends_on": "2026-12-01"}]
)
def test_invalid_patches_are_rejected(api, client, body):
    owner = api.person()
    c = api.challenge(owner)["id"]
    assert client.patch(f"{BASE}/challenges/{c}", json=body, headers=owner.auth).status_code == 422


def test_cancellation_is_terminal_idempotent_and_stops_joining(api, client):
    owner, joiner = api.person(), api.person()
    c = api.challenge(owner)["id"]
    assert (
        client.post(f"{BASE}/challenges/{c}/cancel", headers=owner.auth).json()["status"]
        == "CANCELLED"
    )
    assert (
        client.post(f"{BASE}/challenges/{c}/cancel", headers=owner.auth).json()["phase"]
        == "CANCELLED"
    )
    r = api.join(joiner, c)
    assert r.status_code == 409 and r.json()["code"] == "CHALLENGE_CANCELLED"
    assert (
        client.patch(
            f"{BASE}/challenges/{c}", json={"name": "Reopen it"}, headers=owner.auth
        ).json()["code"]
        == "CHALLENGE_CANCELLED"
    )


# ---- joining -----------------------------------------------------------------------------------------
def test_joining_a_public_challenge_from_another_tenant(api, client):
    owner, guest = api.person(), api.person()
    c = api.challenge(owner)["id"]
    prog, habit = api.joined(guest, c)
    assert (
        prog["status"] == "ACTIVE"
        and prog["progress"] == 0
        and prog["target_value"] == 3
        and habit == prog["habit_id"]
    )
    assert prog["finalized"] is False and prog["entries"] == []
    assert (
        client.get(f"{BASE}/challenges/{c}", headers=guest.auth).json()["my_participation_status"]
        == "ACTIVE"
    )
    assert client.get(f"{BASE}/challenges/{c}", headers=owner.auth).json()["participant_count"] == 1
    assert client.get(f"{BASE}/challenges/{c}/progress", headers=guest.auth).json()["progress"] == 0
    assert (
        client.get(f"{BASE}/challenges/{c}/progress", headers=owner.auth).status_code == 404
    )  # not a participant


def test_duplicate_participation_is_rejected_even_with_another_habit(api, client):
    owner, guest = api.person(), api.person()
    c = api.challenge(owner)["id"]
    api.joined(guest, c)
    r = api.join(guest, c)
    assert r.status_code == 409 and r.json()["code"] == "ALREADY_PARTICIPATING"


def test_the_same_habit_may_join_several_challenges(api, client):
    owner, guest = api.person(), api.person()
    habit = api.upstream.add(guest)
    assert api.join(guest, api.challenge(owner)["id"], habit).status_code == 201
    assert api.join(guest, api.challenge(owner)["id"], habit).status_code == 201


def test_habit_ownership_is_validated_through_activity(api, client):
    owner, guest, thief = api.person(), api.person(), api.person()
    c = api.challenge(owner)["id"]
    habit = api.upstream.add(guest)
    r = api.join(thief, c, habit)  # someone else's habit: Activity answers "not found" to the thief
    assert r.status_code == 404 and r.json()["code"] == "HABIT_NOT_FOUND"
    assert api.join(guest, c, str(uuid.uuid4())).status_code == 404
    archived = api.upstream.add(guest, status="ARCHIVED")
    assert api.join(guest, c, archived).json()["code"] == "HABIT_NOT_ACTIVE"
    assert client.get(f"{BASE}/challenges/{c}", headers=owner.auth).json()["participant_count"] == 0


def test_joining_fails_closed_when_a_dependency_is_down_or_unconfigured(
    api, client, fake_upstream, app
):
    owner, guest = api.person(), api.person()
    c = api.challenge(owner)["id"]
    habit = fake_upstream.add(guest)
    fake_upstream.down = True
    assert api.join(guest, c, habit).status_code == 503
    fake_upstream.down = False
    app.state.challenge_service._upstream = None
    assert api.join(guest, c, habit).json()["code"] == "NOT_CONFIGURED"
    assert client.get(f"{BASE}/challenges/{c}", headers=owner.auth).json()["participant_count"] == 0


def test_the_callers_token_is_forwarded_only_to_the_upstream_calls(api, fake_upstream):
    owner, guest = api.person(), api.person()
    c = api.challenge(owner)["id"]
    api.joined(guest, c)
    assert {t for _, t in fake_upstream.calls} == {guest.token}


def test_joining_is_possible_through_the_final_day_in_the_participants_zone_and_not_after(
    api, clock
):
    owner = api.person()
    ch = api.challenge(owner, starts_on="2026-12-01", ends_on="2026-12-10")["id"]
    berlin, tokyo, la = api.person(), api.person(), api.person()
    habits = {
        "berlin": api.upstream.add(berlin, tz="Europe/Berlin"),
        "tokyo": api.upstream.add(tokyo, tz="Asia/Tokyo"),
        "la": api.upstream.add(la, tz="America/Los_Angeles"),
    }
    clock.set(
        datetime(2026, 12, 10, 22, 30, tzinfo=UTC)
    )  # 23:30 Berlin 10 Dec | 07:30 Tokyo 11 Dec | 14:30 LA 10 Dec
    assert api.join(berlin, ch, habits["berlin"]).status_code == 201  # last day
    assert (
        api.join(tokyo, ch, habits["tokyo"]).json()["code"] == "CHALLENGE_CLOSED"
    )  # already the 11th there
    assert api.join(la, ch, habits["la"]).status_code == 201
    clock.set(datetime(2026, 12, 11, 8, 30, tzinfo=UTC))  # 09:30 Berlin 11 Dec | 00:30 LA 11 Dec
    late = api.person()
    assert (
        api.join(late, ch, api.upstream.add(late, tz="Pacific/Honolulu")).status_code == 201
    )  # 22:30 on the 10th


def test_the_freeze_instant_is_the_deadline_of_the_last_eligible_occurrence(api, participation):
    owner, berlin, ny = api.person(), api.person(), api.person()
    ch = api.challenge(owner, starts_on="2026-12-05", ends_on="2026-12-10")["id"]
    pb, _ = api.joined(berlin, ch)
    habit = api.upstream.add(ny, tz="America/New_York")
    pn = api.join(ny, ch, habit).json()
    # Berlin: start of 11 Dec = 2026-12-10T23:00Z, plus 24 elapsed hours; New York: 11 Dec 05:00Z + 24 h
    assert participation(pb["participation_id"])["freeze_at"] == datetime(
        2026, 12, 11, 23, 0, tzinfo=UTC
    )
    assert participation(pn["participation_id"])["freeze_at"] == datetime(
        2026, 12, 12, 5, 0, tzinfo=UTC
    )


def test_leaving_a_challenge(api, client):
    owner, guest = api.person(), api.person()
    c = api.challenge(owner)["id"]
    api.joined(guest, c)
    assert client.post(f"{BASE}/challenges/{c}/leave", headers=guest.auth).status_code == 204
    assert (
        client.post(f"{BASE}/challenges/{c}/leave", headers=guest.auth).status_code == 204
    )  # idempotent
    assert client.get(f"{BASE}/challenges/{c}", headers=guest.auth).json()["participant_count"] == 0
    assert api.join(guest, c).json()["code"] == "ALREADY_PARTICIPATING"  # no rejoin
    assert client.get(f"{BASE}/challenges/{c}/leaderboard", headers=owner.auth).json() == []


# ---- invitations -------------------------------------------------------------------------------------
def private_with_invitee(api, client):
    owner = api.person()
    invitee = api.person(owner.tenant_id)
    ch = api.challenge(owner, visibility="PRIVATE")["id"]
    r = client.post(
        f"{BASE}/challenges/{ch}/invitations",
        json={"invitee_user_id": invitee.user_id},
        headers=owner.auth,
    )
    assert r.status_code == 201, r.text
    return owner, invitee, ch, r.json()


def test_invitation_flow_for_a_private_challenge(api, client):
    _owner, invitee, ch, inv = private_with_invitee(api, client)
    expires = datetime.fromisoformat(inv["expires_at"].replace("Z", "+00:00"))
    assert expires == datetime(2026, 12, 12, 10, 0, tzinfo=UTC)  # seven days
    # the invitee can now see the challenge and the invitation, and accepting joins without changing tenant
    assert (
        client.get(f"{BASE}/challenges/{ch}", headers=invitee.auth).json()["my_invitation_id"]
        == inv["id"]
    )
    pending = client.get(f"{BASE}/invitations", headers=invitee.auth).json()
    assert [(p["id"], p["challenge_id"]) for p in pending] == [(inv["id"], ch)]
    assert pending[0]["challenge_name"]
    habit = api.upstream.add(invitee)
    r = client.post(
        f"{BASE}/invitations/{inv['id']}/accept", json={"habit_id": habit}, headers=invitee.auth
    )
    assert (
        r.status_code == 200 and r.json()["result"] == "ACCEPTED" and r.json()["participation_id"]
    )
    assert client.get(f"{BASE}/invitations", headers=invitee.auth).json() == []
    assert (
        client.get(f"{BASE}/challenges/{ch}/progress", headers=invitee.auth).json()["status"]
        == "ACTIVE"
    )
    again = client.post(
        f"{BASE}/invitations/{inv['id']}/accept", json={"habit_id": habit}, headers=invitee.auth
    )
    assert (
        again.status_code == 409 and again.json()["code"] == "INVITATION_NOT_PENDING"
    )  # single use


def test_only_the_intended_eligible_user_can_decide_an_invitation(api, client):
    owner, invitee, ch, inv = private_with_invitee(api, client)
    colleague = api.person(owner.tenant_id)
    stranger = api.person()
    for who in (colleague, stranger, owner):
        habit = api.upstream.add(who)
        r = client.post(
            f"{BASE}/invitations/{inv['id']}/accept", json={"habit_id": habit}, headers=who.auth
        )
        assert r.status_code == 404, who
        assert (
            client.post(f"{BASE}/invitations/{inv['id']}/decline", headers=who.auth).status_code
            == 404
        )
        assert client.get(f"{BASE}/challenges/{ch}", headers=who.auth).status_code in (200, 404)
    # a user from another tenant who happens to hold the invitee's user id is not the invitee either
    ghost = api.person()
    ghost.user_id = invitee.user_id
    assert client.get(f"{BASE}/invitations", headers=ghost.auth).json() == []


def test_invitation_rules(api, client):
    owner, invitee, ch, _inv = private_with_invitee(api, client)
    dup = client.post(
        f"{BASE}/challenges/{ch}/invitations",
        json={"invitee_user_id": invitee.user_id},
        headers=owner.auth,
    )
    assert dup.status_code == 409 and dup.json()["code"] == "ALREADY_INVITED_OR_PARTICIPATING"
    me = client.post(
        f"{BASE}/challenges/{ch}/invitations",
        json={"invitee_user_id": owner.user_id},
        headers=owner.auth,
    )
    assert me.json()["code"] == "SELF_INVITATION"
    public = api.challenge(owner, visibility="PUBLIC")["id"]
    r = client.post(
        f"{BASE}/challenges/{public}/invitations",
        json={"invitee_user_id": invitee.user_id},
        headers=owner.auth,
    )
    assert r.json()["code"] == "INVITATIONS_PRIVATE_ONLY"
    colleague = api.person(owner.tenant_id)
    assert (
        client.post(
            f"{BASE}/challenges/{ch}/invitations",
            json={"invitee_user_id": colleague.user_id},
            headers=colleague.auth,
        ).status_code
        == 404
    )
    admin = api.person(owner.tenant_id, role="TENANT_ADMIN")
    ok = client.post(
        f"{BASE}/challenges/{ch}/invitations",
        json={"invitee_user_id": colleague.user_id},
        headers=admin.auth,
    )
    assert ok.status_code == 201  # tenant administrators may invite
    assert (
        client.post(
            f"{BASE}/challenges/{ch}/invitations",
            json={"invitee_user_id": "not-a-uuid"},
            headers=owner.auth,
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"{BASE}/challenges/{ch}/invitations",
            json={"invitee_user_id": str(uuid.uuid4()), "tenant_id": owner.tenant_id},
            headers=owner.auth,
        ).status_code
        == 422
    )


def test_declined_and_expired_invitations(api, client, clock):
    owner, invitee, ch, inv = private_with_invitee(api, client)
    assert (
        client.post(f"{BASE}/invitations/{inv['id']}/decline", headers=invitee.auth).json()[
            "result"
        ]
        == "DECLINED"
    )
    assert (
        client.get(f"{BASE}/challenges/{ch}", headers=invitee.auth).status_code == 404
    )  # no relationship left
    again = client.post(
        f"{BASE}/challenges/{ch}/invitations",
        json={"invitee_user_id": invitee.user_id},
        headers=owner.auth,
    )
    assert again.status_code == 201  # a declined invitee can be invited again
    clock.advance(timedelta(days=7, seconds=1))
    habit = api.upstream.add(invitee)
    r = client.post(
        f"{BASE}/invitations/{again.json()['id']}/accept",
        json={"habit_id": habit},
        headers=invitee.auth,
    )
    assert r.status_code == 410 and r.json()["code"] == "INVITATION_EXPIRED"
    assert client.get(f"{BASE}/invitations", headers=invitee.auth).json() == []
    assert (
        client.post(
            f"{BASE}/challenges/{ch}/invitations",
            json={"invitee_user_id": invitee.user_id},
            headers=owner.auth,
        ).status_code
        == 201
    )


def test_accepting_requires_a_valid_owned_habit_and_an_open_challenge(api, client, clock):
    owner, invitee, ch, inv = private_with_invitee(api, client)
    other = api.person()
    foreign = api.upstream.add(other)
    r = client.post(
        f"{BASE}/invitations/{inv['id']}/accept", json={"habit_id": foreign}, headers=invitee.auth
    )
    assert r.status_code == 404 and r.json()["code"] == "HABIT_NOT_FOUND"
    assert (
        client.post(
            f"{BASE}/invitations/{inv['id']}/accept", json={}, headers=invitee.auth
        ).status_code
        == 422
    )
    client.post(f"{BASE}/challenges/{ch}/cancel", headers=owner.auth)
    habit = api.upstream.add(invitee)
    assert (
        client.post(
            f"{BASE}/invitations/{inv['id']}/accept", json={"habit_id": habit}, headers=invitee.auth
        ).json()["code"]
        == "CHALLENGE_CANCELLED"
    )


def test_the_creator_of_a_private_challenge_may_join_but_other_colleagues_may_not(api, client):
    owner, colleague = api.person(), None
    colleague = api.person(owner.tenant_id)
    ch = api.challenge(owner, visibility="PRIVATE")["id"]
    assert api.join(owner, ch).status_code == 201
    assert api.join(colleague, ch).status_code == 404


def test_inviting_never_changes_tenant_membership_or_exposes_other_data(api, client):
    _owner, invitee, ch, inv = private_with_invitee(api, client)
    habit = api.upstream.add(invitee)
    client.post(
        f"{BASE}/invitations/{inv['id']}/accept", json={"habit_id": habit}, headers=invitee.auth
    )
    board = client.get(f"{BASE}/challenges/{ch}/leaderboard", headers=invitee.auth).json()
    assert board == [{"rank": 1, "alias": invitee.alias, "progress": 0, "is_me": True}]
    # participation grants no access to anything else in the owner's tenant
    assert client.get(f"{BASE}/communities", headers=invitee.auth).json() == []


# ---- leaderboard and data minimisation --------------------------------------------------------------
def test_the_leaderboard_exposes_only_alias_progress_and_rank(api, client, migrator_engine):
    from sqlalchemy import text

    owner = api.person()
    a, b, c3 = api.person(alias="Ada"), api.person(alias="Bo"), api.person(alias="Cy")
    ch = api.challenge(owner)["id"]
    pa, _ = api.joined(a, ch)
    pb, _ = api.joined(b, ch)
    pc, _ = api.joined(c3, ch)
    with (
        migrator_engine.begin() as conn
    ):  # progress normally comes from the worker (see test_progress_events)
        for pid, prog in (
            (pa["participation_id"], 2),
            (pb["participation_id"], 2),
            (pc["participation_id"], 1),
        ):
            conn.execute(
                text("UPDATE challenge.participations SET progress = :p WHERE id = :i"),
                {"p": prog, "i": pid},
            )
    viewer = api.person()  # a stranger from another tenant
    board = client.get(f"{BASE}/challenges/{ch}/leaderboard", headers=viewer.auth).json()
    assert [(e["rank"], e["alias"], e["progress"]) for e in board] == [
        (1, "Ada", 2),
        (1, "Bo", 2),
        (3, "Cy", 1),
    ]  # ties share a rank
    assert all(set(e) == {"rank", "alias", "progress", "is_me"} for e in board)
    assert not any(e["is_me"] for e in board)
    blob = str(board)
    for secret in (a.tenant_id, a.user_id, a.token, owner.tenant_id, "habit"):
        assert secret not in blob
    mine = client.get(f"{BASE}/challenges/{ch}/leaderboard", headers=b.auth).json()
    assert [e["alias"] for e in mine if e["is_me"]] == ["Bo"]
    assert (
        len(client.get(f"{BASE}/challenges/{ch}/leaderboard?limit=1", headers=a.auth).json()) == 1
    )


# ---- identity and authentication -----------------------------------------------------------------------
def test_identity_cannot_be_overridden_by_the_client(api, client):
    me, other = api.person(), api.person()
    r = client.get(f"{BASE}/challenges", headers={**me.auth, "X-Tenant-ID": other.tenant_id})
    assert r.status_code == 403 and r.json()["code"] == "TENANT_OVERRIDE"
    assert (
        client.get(f"{BASE}/challenges?tenant_id={other.tenant_id}", headers=me.auth).status_code
        == 403
    )
    body = {
        "name": "Sneaky",
        "visibility": "PUBLIC",
        "target_value": 1,
        "starts_on": "2026-12-05",
        "ends_on": "2026-12-06",
        "user_id": other.user_id,
    }
    assert client.post(f"{BASE}/challenges", json=body, headers=me.auth).status_code == 422
    assert (
        client.post(
            f"{BASE}/communities",
            json={"name": "Sneaky", "tenant_id": other.tenant_id},
            headers=me.auth,
        ).status_code
        == 422
    )


def test_authentication_is_required_everywhere(client):
    some = str(uuid.uuid4())
    for method, path in (
        ("get", "/communities"), ("post", "/communities"), ("get", f"/communities/{some}"), ("post", f"/communities/{some}/join"),
        ("get", "/challenges"), ("post", "/challenges"), ("get", f"/challenges/{some}"), ("patch", f"/challenges/{some}"),
        ("post", f"/challenges/{some}/cancel"), ("post", f"/challenges/{some}/join"), ("post", f"/challenges/{some}/leave"),
        ("get", f"/challenges/{some}/progress"), ("get", f"/challenges/{some}/leaderboard"),
        ("post", f"/challenges/{some}/invitations"), ("get", "/invitations"), ("post", f"/invitations/{some}/accept"),
        ("post", f"/invitations/{some}/decline"),
    ):  # fmt: skip
        r = getattr(client, method)(f"{BASE}{path}")
        assert r.status_code == 401, (method, path)
        assert r.headers["www-authenticate"] == "Bearer"


def test_no_endpoint_accepts_progress_updates(client, app):
    paths = app.openapi()["paths"]
    assert not [p for p in paths if "event" in p]  # no event ingestion over HTTP
    for path, methods in paths.items():
        if path.endswith("/progress"):
            assert set(methods) == {"get"}  # progress is read-only for every caller
    for method in ("post", "put", "patch"):
        r = getattr(client, method)(
            f"{BASE}/challenges/{uuid.uuid4()}/progress", json={"progress": 99}
        )
        assert r.status_code in (401, 404, 405)
