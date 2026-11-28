"""Phase 3F: the version-scoped block of the Recommendation input contract, and the confirmed cohort privacy rules.

A minimum cohort size is a disclosure-control heuristic, NOT an anonymity guarantee: with three members, one member who knows
their own value and the average can infer the sum of the other two. These tests pin the rules; they do not claim more.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta

import pytest
from hl_analytics.testkit import Ids, habit_created, occurrence, schedule_version

pytestmark = pytest.mark.integration
A = "/api/analytics/v1"
TODAY = date(2026, 12, 9)


def day(back: int) -> date:
    return TODAY - timedelta(days=back)


def body(client, tokens, ids):
    r = client.get(
        f"{A}/habits/{ids.habit}/recommendation-input", headers=tokens.header(ids.tenant, ids.user)
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_version_scoped_statistics_only_cover_the_current_schedule_version(
    app_client, tokens, projector, ids
):
    from datetime import UTC, datetime

    old_version = str(uuid.uuid4())
    projector.apply(habit_created(ids))
    projector.apply(
        schedule_version(
            ids, 1, version_id=old_version, effective=datetime(2026, 11, 1, tzinfo=UTC)
        )
    )
    for back in range(15, 28):  # twelve old-version days
        projector.apply(occurrence(ids, day(back), "DONE", sv=old_version, hour=9))
    projector.apply(
        schedule_version(
            ids,
            2,
            version_id=ids.version,
            effective=datetime(2026, 11, 25, tzinfo=UTC),
            superseded=[],
        )
    )
    for back in range(
        1, 11
    ):  # ten days under the CURRENT version: eight DONE (evening), two MISSED
        projector.apply(
            occurrence(
                ids, day(back), "MISSED" if back in (3, 6) else "DONE", sv=ids.version, hour=18
            )
        )
    b = body(app_client, tokens, ids)
    whole, scoped = b["observation_window"]["totals"], b["version_scoped"]
    assert whole["closed"] == 23 and scoped["observation_window"]["totals"] == {
        "closed": 10,
        "done": 8,
        "missed": 2,
        "rate": 0.8,
    }
    assert (
        scoped["schedule_version_id"] == ids.version == b["current_schedule"]["schedule_version_id"]
    )
    assert scoped["sample_size"] == 8 and sum(c["done"] for c in scoped["bucket_counts"]) == 8
    assert {c["schedule_version_id"] for c in scoped["completions"]} == {ids.version}
    assert scoped["bucket_counts"][9]["done"] == 8  # 18:00 local is in the 18:00-20:00 bucket
    assert sum(w["closed"] for w in scoped["weekdays"]) == 10
    assert (
        scoped["last_7_days"]["totals"]["closed"] == 7
        and scoped["last_21_days"]["totals"]["closed"] == 10
    )
    assert (
        scoped["observation_window"]["window_from"],
        scoped["observation_window"]["window_to"],
    ) == ("2026-11-11", "2026-12-08")


def test_occurrences_without_a_recorded_version_are_excluded_and_reported_as_a_gap(
    app_client, tokens, projector, ids
):
    projector.apply(habit_created(ids))
    projector.apply(schedule_version(ids))
    legacy = occurrence(ids, day(1), "DONE", hour=9)
    legacy["data"]["schedule_version_id"] = None  # an event from before the Phase 3E contract
    projector.apply(legacy)
    projector.apply(occurrence(ids, day(2), "DONE", hour=9))
    b = body(app_client, tokens, ids)
    assert b["data_gaps"]["facts_without_version"] == 1
    assert b["version_scoped"]["observation_window"]["totals"]["closed"] == 1


def test_the_existing_unscoped_fields_are_unchanged_for_existing_consumers(
    app_client, tokens, projector, ids
):
    projector.apply(habit_created(ids))
    projector.apply(schedule_version(ids))
    projector.apply(occurrence(ids, day(1), "DONE", hour=9))
    b = body(app_client, tokens, ids)
    for key in (
        "habit_id",
        "habit_status",
        "current_schedule",
        "observation_window",
        "last_21_days",
        "last_7_days",
        "timing",
        "data_gaps",
        "freshness",
    ):
        assert key in b
    assert "done_without_zone" in b["data_gaps"] and "summary_revision" in b["freshness"]


# ---- cohort privacy rules (confirmed in Phase 3F; behaviour introduced in 3E) -----------------------------------------------------------
def member(tenant: str) -> Ids:
    i = Ids()
    i.tenant = tenant
    projector_ids = i
    return projector_ids


def load(projector, who: Ids, plan):
    projector.apply(habit_created(who))
    projector.apply(schedule_version(who))
    for back, status in plan:
        projector.apply(occurrence(who, day(back), status))


def test_cohort_needs_three_distinct_users_with_closed_occurrences_in_the_week(
    app_client, tokens, projector
):
    tenant = str(uuid.uuid4())
    a, b, c = member(tenant), member(tenant), member(tenant)
    load(projector, a, [(1, "DONE")])
    load(projector, b, [(1, "DONE"), (2, "DONE")])  # two occurrences, still ONE user
    two = app_client.get(f"{A}/cohort", headers=tokens.header(tenant, a.user)).json()
    assert (
        two["insufficient_cohort"] is True and two["this_week"]["average_completion_rate"] is None
    )
    load(projector, c, [])  # a member with no closed occurrence is not eligible
    assert (
        app_client.get(f"{A}/cohort", headers=tokens.header(tenant, a.user)).json()[
            "insufficient_cohort"
        ]
        is True
    )
    projector.apply(occurrence(c, day(1), "MISSED"))
    three = app_client.get(f"{A}/cohort", headers=tokens.header(tenant, a.user)).json()
    assert three["insufficient_cohort"] is False and three["this_week"]["active_members"] == 3


def test_cohort_has_no_filters_and_exposes_no_individual_statistics(app_client, tokens, projector):
    tenant = str(uuid.uuid4())
    users = [member(tenant) for _ in range(3)]
    for u, status in zip(users, ("DONE", "DONE", "MISSED"), strict=True):
        load(projector, u, [(1, status)])
    spec = app_client.app.openapi()
    assert (
        spec["paths"]["/api/analytics/v1/cohort"]["get"].get("parameters", []) == []
    )  # nothing to narrow the group with
    h = tokens.header(tenant, users[0].user)
    plain = app_client.get(f"{A}/cohort", headers=h).json()
    probing = app_client.get(
        f"{A}/cohort?user_id={users[2].user}&habit_id={users[2].habit}&min_size=1", headers=h
    ).json()
    assert plain == probing  # query parameters are never read
    blob = json.dumps(plain)
    assert all(u.user not in blob and u.habit not in blob for u in users)
    assert set(plain["me"]) == {"iso_week", "closed", "rate"}
    admin = app_client.get(
        f"{A}/cohort", headers=tokens.header(tenant, str(uuid.uuid4()), "TENANT_ADMIN")
    ).json()
    assert (
        admin["this_week"] == plain["this_week"] and admin["me"]["closed"] == 0
    )  # an administrator sees the same aggregate only
    assert all(set(t) == {"rank", "current_streak", "is_me"} for t in plain["top_streaks"])


def test_private_habit_analytics_stay_with_the_owner_even_for_tenant_administrators(
    app_client, tokens, projector
):
    tenant = str(uuid.uuid4())
    owner, colleague = member(tenant), member(tenant)
    load(projector, owner, [(1, "DONE")])
    admin = tokens.header(tenant, colleague.user, "TENANT_ADMIN")
    for path in ("summary", "timing-profile", "recommendation-input"):
        assert app_client.get(f"{A}/habits/{owner.habit}/{path}", headers=admin).status_code == 404
