"""Analytics API: authentication, isolation (tenants AND users), cohort rules, challenge visibility, recommendation contract."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from hl_analytics.testkit import (
    NOW,
    Ids,
    challenge_created,
    habit_created,
    occurrence,
    participation,
    schedule_version,
)

pytestmark = pytest.mark.integration
A = "/api/analytics/v1"


def D(n):
    from datetime import date

    return date(2026, 12, 9) - timedelta(days=n)


def member(tenant: str) -> Ids:
    i = Ids()
    i.tenant = tenant
    return i


def load(projector, ids: Ids, plan):
    projector.apply(habit_created(ids, unit="minutes", target=30))
    projector.apply(schedule_version(ids))
    for back, status in plan:
        projector.apply(occurrence(ids, D(back), status))


# ---- authentication and identity ---------------------------------------------------------------------------------------------------
def test_every_endpoint_needs_a_token(app_client, ids):
    for path in (f"{A}/dashboard", f"{A}/cohort", f"{A}/habits/{ids.habit}/summary", f"{A}/habits/{ids.habit}/timing-profile",
                 f"{A}/habits/{ids.habit}/recommendation-input", f"{A}/challenges/{uuid.uuid4()}/progress"):  # fmt: skip
        assert app_client.get(path).status_code == 401, path


def test_manipulated_identity_is_rejected(app_client, tokens, projector, ids):
    load(projector, ids, [(1, "DONE")])
    h = tokens.header(ids.tenant, ids.user)
    other = Ids()
    assert (
        app_client.get(f"{A}/dashboard", headers={**h, "X-Tenant-Id": other.tenant}).status_code
        == 403
    )
    assert app_client.get(f"{A}/dashboard?tenant_id={other.tenant}", headers=h).status_code == 403
    assert app_client.get(f"{A}/dashboard?user_id={other.user}", headers=h).status_code in (
        200,
        403,
    )  # the parameter is never read
    r = app_client.get(f"{A}/habits/{ids.habit}/summary", headers={**h, "X-Tenant": other.tenant})
    assert r.status_code == 403
    assert app_client.get(f"{A}/habits/{ids.habit}/summary", headers=h).status_code == 200


def test_a_forged_token_is_refused(app_client, ids):
    assert (
        app_client.get(
            f"{A}/dashboard", headers={"Authorization": "Bearer not.a.token"}
        ).status_code
        == 401
    )


# ---- habit analytics and the private-habit boundary ------------------------------------------------------------------------------
def test_the_habit_summary_returns_the_approved_metrics(app_client, tokens, projector, ids):
    load(projector, ids, [(3, "DONE"), (2, "DONE"), (1, "MISSED")])
    r = app_client.get(
        f"{A}/habits/{ids.habit}/summary", headers=tokens.header(ids.tenant, ids.user)
    )
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["completion_rate"] == 0.6667 and b["consistency_score"] == pytest.approx(
        66.67, abs=0.01
    )
    assert b["streak"] == {"current": 0, "longest": 2, "last_done_date": "2026-12-07"}
    assert (
        len(b["trend"]) == 8
        and b["trend"][-1]["iso_week"] == "2026-W50"
        and b["trend"][0]["rate"] is None
    )
    assert (
        b["freshness"]["as_of_date"] == "2026-12-09"
        and b["freshness"]["dashboard_version"] >= 1
        and b["status"] == "ACTIVE"
    )
    assert b["current_schedule_version_id"] == ids.version and b["timezone"] == "Europe/Berlin"


def test_rates_are_null_not_zero_without_closed_occurrences(app_client, tokens, projector, ids):
    load(projector, ids, [])
    b = app_client.get(
        f"{A}/habits/{ids.habit}/summary", headers=tokens.header(ids.tenant, ids.user)
    ).json()
    assert (
        b["completion_rate"] is None
        and b["consistency_score"] is None
        and b["totals"]["rate"] is None
    )


def test_private_habit_analytics_are_isolated_between_users_and_tenants(
    app_client, tokens, projector, metrics
):
    tenant = str(uuid.uuid4())
    alice, bob, gina = (
        member(tenant),
        member(tenant),
        Ids(),
    )  # bob shares alice's tenant; gina is another tenant
    load(projector, alice, [(2, "DONE"), (1, "DONE")])
    load(projector, bob, [(1, "MISSED")])
    load(projector, gina, [(1, "DONE")])
    mine = tokens.header(alice.tenant, alice.user)
    assert app_client.get(f"{A}/habits/{alice.habit}/summary", headers=mine).status_code == 200
    for foreign in (
        bob,
        gina,
    ):  # a same-tenant colleague's habit and another tenant's habit: indistinguishable from "missing"
        for path in ("summary", "timing-profile", "recommendation-input"):
            r = app_client.get(f"{A}/habits/{foreign.habit}/{path}", headers=mine)
            assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND", (path, r.text)
    assert app_client.get(f"{A}/habits/{uuid.uuid4()}/summary", headers=mine).status_code == 404
    assert "AuthorizationDenied" in metrics.names()
    admin = tokens.header(
        alice.tenant, bob.user, role="TENANT_ADMIN"
    )  # even an administrator has no access to a user's habits
    assert app_client.get(f"{A}/habits/{alice.habit}/summary", headers=admin).status_code == 404


def test_the_dashboard_lists_only_the_callers_data(app_client, tokens, projector):
    tenant = str(uuid.uuid4())
    alice, bob = member(tenant), member(tenant)
    load(projector, alice, [(2, "DONE"), (1, "DONE")])
    load(projector, bob, [(1, "MISSED")])
    b = app_client.get(f"{A}/dashboard", headers=tokens.header(alice.tenant, alice.user)).json()
    assert [h["habit_id"] for h in b["habits"]] == [alice.habit] and b["habits"][0][
        "current_streak"
    ] == 2
    assert b["habits"][0]["closed_today"] is None and b["freshness"]["dashboard_version"] >= 1
    assert alice.user not in json.dumps(b) and tenant not in json.dumps(b)


def test_rolling_windows_are_refreshed_on_read_when_the_date_has_moved(
    app_client, tokens, projector, clock, ids
):
    load(projector, ids, [(i, "DONE") for i in range(1, 6)])
    h = tokens.header(ids.tenant, ids.user)
    before = app_client.get(f"{A}/habits/{ids.habit}/summary", headers=h).json()
    clock.set(NOW + timedelta(days=30))
    after = app_client.get(f"{A}/habits/{ids.habit}/summary", headers=h).json()
    assert (
        before["freshness"]["as_of_date"] == "2026-12-09"
        and after["freshness"]["as_of_date"] == "2027-01-08"
    )
    assert (
        before["consistency_score"] == 100.0 and after["consistency_score"] is None
    )  # nothing left inside 28 days: null, not stale 100
    assert after["trend"][-1]["iso_week"] == "2027-W01"


# ---- recommendation contract ---------------------------------------------------------------------------------------------------------
def test_the_recommendation_input_exposes_the_approved_windows_timing_and_schedule(
    app_client, tokens, projector, ids
):
    load(
        projector, ids, [(i, "DONE") for i in range(1, 12)] + [(i, "MISSED") for i in range(12, 15)]
    )
    projector.apply(
        occurrence(ids, D(0), "DONE", hour=7)
    )  # today is NOT inside the observation window
    r = app_client.get(
        f"{A}/habits/{ids.habit}/recommendation-input", headers=tokens.header(ids.tenant, ids.user)
    )
    assert r.status_code == 200, r.text
    b = r.json()
    assert (b["observation_window"]["window_from"], b["observation_window"]["window_to"]) == (
        "2026-11-11",
        "2026-12-08",
    )
    assert b["observation_window"]["totals"] == {
        "closed": 14,
        "done": 11,
        "missed": 3,
        "rate": 0.7857,
    }
    assert (
        b["last_21_days"]["window_from"] == "2026-11-18" and b["last_7_days"]["totals"]["done"] == 7
    )
    assert b["unit"] == "minutes" and b["target_value"] == 30 and b["habit_status"] == "ACTIVE"
    assert (
        b["current_schedule"]["schedule_version_id"] == ids.version
        and b["current_schedule"]["timezone"] == "Europe/Berlin"
    )
    assert b["current_schedule"]["window_start"] == "07:00:00" and b["current_schedule"][
        "weekdays"
    ] == [1, 2, 3, 4, 5, 6, 7]
    timing = b["timing"]
    assert (
        timing["sample_size"] == 11
        and sum(x["done"] for x in timing["bucket_counts"]) == 11
        and len(timing["bucket_counts"]) == 12
    )
    assert {c["local_minute"] for c in timing["completions"]} == {9 * 60} and all(
        c["schedule_version_id"] == ids.version for c in timing["completions"]
    )
    assert len(timing["weekdays"]) == 7 and sum(w["closed"] for w in timing["weekdays"]) == 14
    assert (
        b["data_gaps"] == {"done_without_zone": 0, "facts_without_version": 0} and "freshness" in b
    )


def test_the_timing_profile_matches_the_recommendation_input(app_client, tokens, projector, ids):
    load(projector, ids, [(i, "DONE") for i in range(1, 6)])
    h = tokens.header(ids.tenant, ids.user)
    t = app_client.get(f"{A}/habits/{ids.habit}/timing-profile", headers=h).json()
    r = app_client.get(f"{A}/habits/{ids.habit}/recommendation-input", headers=h).json()["timing"]
    assert (
        t["bucket_counts"] == r["bucket_counts"]
        and t["completions"] == r["completions"]
        and t["window_from"] == "2026-11-11"
    )


# ---- cohort -----------------------------------------------------------------------------------------------------------------------------
def test_the_cohort_withholds_aggregates_below_the_minimum_size(app_client, tokens, projector):
    tenant = str(uuid.uuid4())
    a, b = member(tenant), member(tenant)
    load(projector, a, [(1, "DONE")])
    load(projector, b, [(1, "MISSED")])
    r = app_client.get(f"{A}/cohort", headers=tokens.header(tenant, a.user)).json()
    assert r["insufficient_cohort"] is True and r["min_cohort_size"] == 3
    assert (
        r["this_week"]["average_completion_rate"] is None
        and r["this_week"]["active_members"] == 0
        and r["top_streaks"] == []
    )
    assert r["me"] == {
        "iso_week": "2026-W50",
        "closed": 1,
        "rate": 1.0,
    }  # a member always sees their OWN numbers


def test_the_cohort_aggregates_active_members_of_the_callers_tenant_only(
    app_client, tokens, projector
):
    tenant, other = str(uuid.uuid4()), str(uuid.uuid4())
    users = [member(tenant) for _ in range(4)]
    load(projector, users[0], [(1, "DONE"), (2, "DONE")])  # W50 rate 1.0 (7 and 8 Dec)
    load(projector, users[1], [(1, "MISSED"), (2, "DONE")])  # 0.5
    load(projector, users[2], [(1, "DONE"), (2, "MISSED")])  # 0.5
    load(
        projector, users[3], []
    )  # a member WITHOUT closed occurrences is not "active": excluded, not counted as zero
    for _i in range(5):  # another tenant with its own very different numbers must not leak in
        load(projector, member(other), [(1, "MISSED"), (2, "MISSED")])
    last_week = member(tenant)
    load(projector, last_week, [(8, "DONE"), (9, "MISSED")])  # previous week only (1-2 Dec... W49)
    projector.apply(participation(tenant, users[0].user, str(uuid.uuid4()), 1))
    r = app_client.get(f"{A}/cohort", headers=tokens.header(tenant, users[1].user)).json()
    assert r["insufficient_cohort"] is False and r["this_week"]["active_members"] == 3
    assert r["this_week"]["average_completion_rate"] == pytest.approx(
        (1.0 + 0.5 + 0.5) / 3, abs=1e-4
    )
    assert (
        r["previous_week"]["active_members"] == 0
        and r["previous_week"]["average_completion_rate"] is None
    )  # one member: withheld
    assert r["participation_count"] == 1 and r["me"]["rate"] == 0.5
    blob = json.dumps(r)
    for u in users:
        assert u.user not in blob and u.tenant not in blob
    assert other not in blob


def test_top_streaks_are_anonymous_ranks_with_an_is_me_flag(app_client, tokens, projector):
    tenant = str(uuid.uuid4())
    users = [member(tenant) for _ in range(3)]
    for u, n in zip(users, (3, 2, 1), strict=True):
        load(projector, u, [(k, "DONE") for k in range(1, n + 1)])
    r = app_client.get(f"{A}/cohort", headers=tokens.header(tenant, users[1].user)).json()
    assert [(t["rank"], t["current_streak"], t["is_me"]) for t in r["top_streaks"]] == [
        (1, 3, False),
        (2, 2, True),
        (3, 1, False),
    ]
    assert all(set(t) == {"rank", "current_streak", "is_me"} for t in r["top_streaks"])


def test_another_tenants_member_sees_only_their_own_cohort(app_client, tokens, projector):
    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    for _ in range(3):
        load(projector, member(tenant_a), [(1, "DONE")])
    outsider = member(tenant_b)
    load(projector, outsider, [(1, "MISSED")])
    r = app_client.get(f"{A}/cohort", headers=tokens.header(tenant_b, outsider.user)).json()
    assert r["insufficient_cohort"] is True and r["me"]["closed"] == 1


# ---- challenges -------------------------------------------------------------------------------------------------------------------------
def test_public_challenge_analytics_are_visible_across_tenants_without_identities(
    app_client, tokens, projector
):
    owner, ch = str(uuid.uuid4()), str(uuid.uuid4())
    projector.apply(challenge_created(owner, ch, target=10))
    people = [(str(uuid.uuid4()), str(uuid.uuid4())) for _ in range(3)]  # three tenants
    for (t, u), prog in zip(people, (7, 7, 3), strict=True):
        projector.apply(participation(t, u, ch, 1, progress=prog, owner=owner, target=10))
    t, u = people[2]
    r = app_client.get(f"{A}/challenges/{ch}/progress", headers=tokens.header(t, u))
    assert r.status_code == 200, r.text
    b = r.json()
    assert (
        b["challenge"]["visibility"] == "PUBLIC"
        and b["participant_count"] == 3
        and b["challenge"]["target_value"] == 10
    )
    assert [(x["rank"], x["progress"]) for x in b["leaderboard"]] == [
        (1, 7),
        (1, 7),
        (3, 3),
    ]  # ties share a rank
    assert (
        b["me"]["rank"] == 3
        and b["me"]["progress"] == 3
        and [x["is_me"] for x in b["leaderboard"]] == [False, False, True]
    )
    assert all(
        set(x) == {"rank", "progress", "is_me"} for x in b["leaderboard"]
    )  # the approved fields, minus the alias
    blob = json.dumps(b)
    assert not any(x in blob for pair in people for x in pair) and owner not in blob
    stranger = app_client.get(
        f"{A}/challenges/{ch}/progress", headers=tokens.header(str(uuid.uuid4()), str(uuid.uuid4()))
    )
    assert (
        stranger.status_code == 200 and stranger.json()["me"] is None
    )  # public: visible to any authenticated user


def test_private_challenge_analytics_are_limited_to_participants_and_owner_admins(
    app_client, tokens, projector
):
    owner, ch = str(uuid.uuid4()), str(uuid.uuid4())
    projector.apply(challenge_created(owner, ch, visibility="PRIVATE"))
    member_user = str(uuid.uuid4())
    projector.apply(
        participation(owner, member_user, ch, 1, progress=2, visibility="PRIVATE", owner=owner)
    )
    path = f"{A}/challenges/{ch}/progress"
    assert (
        app_client.get(path, headers=tokens.header(owner, member_user)).status_code == 200
    )  # participant
    assert (
        app_client.get(
            path, headers=tokens.header(owner, str(uuid.uuid4()), role="TENANT_ADMIN")
        ).status_code
        == 200
    )  # owning-tenant admin
    assert (
        app_client.get(path, headers=tokens.header(owner, str(uuid.uuid4()))).status_code == 404
    )  # same tenant, not a participant
    assert (
        app_client.get(
            path, headers=tokens.header(str(uuid.uuid4()), str(uuid.uuid4()), role="TENANT_ADMIN")
        ).status_code
        == 404
    )  # other tenant's admin
    left = str(uuid.uuid4())
    projector.apply(
        participation(
            owner, left, ch, 1, kind="left", status="LEFT", visibility="PRIVATE", owner=owner
        )
    )
    assert (
        app_client.get(path, headers=tokens.header(owner, left)).status_code == 404
    )  # someone who left loses access


def test_reconciled_progress_after_finalisation_is_what_the_api_serves(
    app_client, tokens, projector
):
    owner, ch, user = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    projector.apply(challenge_created(owner, ch))
    projector.apply(
        participation(
            owner,
            user,
            ch,
            3,
            kind="finalised",
            progress=4,
            status="ACTIVE",
            finalized=True,
            owner=owner,
        )
    )
    projector.apply(
        participation(
            owner,
            user,
            ch,
            4,
            progress=5,
            status="ACTIVE",
            finalized=True,
            reconciled=True,
            owner=owner,
        )
    )
    me = app_client.get(f"{A}/challenges/{ch}/progress", headers=tokens.header(owner, user)).json()[
        "me"
    ]
    assert (me["progress"], me["finalized"], me["reconciled"]) == (5, True, True)
    assert (
        app_client.get(
            f"{A}/challenges/{uuid.uuid4()}/progress", headers=tokens.header(owner, user)
        ).status_code
        == 404
    )


# ---- no secrets, no write surface ----------------------------------------------------------------------------------------------------
def test_responses_never_contain_tokens_or_e_mail_addresses_and_there_is_no_write_endpoint(
    app_client, tokens, projector, ids
):
    load(projector, ids, [(1, "DONE")])
    h = tokens.header(ids.tenant, ids.user)
    for path in (
        "dashboard",
        "cohort",
        f"habits/{ids.habit}/summary",
        f"habits/{ids.habit}/recommendation-input",
    ):
        text = app_client.get(f"{A}/{path}", headers=h).text
        assert "@" not in text and h["Authorization"][7:] not in text and "Bearer" not in text
    for method in ("post", "put", "patch", "delete"):
        for path in ("dashboard", "events", "admin/rebuild", f"habits/{ids.habit}/summary"):
            assert getattr(app_client, method)(f"{A}/{path}", headers=h).status_code in (404, 405)
