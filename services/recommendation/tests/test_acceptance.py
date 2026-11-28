"""Acceptance, staleness, idempotency, concurrency and cross-service failure recovery (real Activity + PostgreSQL).

Consistency boundary under test: Activity's atomic ``Expected-Schedule-Version`` + ``Idempotency-Key`` is authoritative; the
Recommendation Service records ACCEPTING before calling Activity and ACCEPTED afterwards, so every ambiguous outcome is
recovered by repeating the same authenticated request. There is no distributed transaction.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.integration
REC = "/api/recommendation/v1"
ACT = "/api/activity/v1"
FIRST = date(2026, 12, 1)
DAYS = 28


def evening(_: date) -> float:
    return 18.5


@pytest.fixture
def ready(world):
    """alice with 28 evening completions and an ACTIVE R1 proposal (07:00 -> 18:00)."""
    alice = world.person()
    world.at(2026, 12, 1, 5)
    habit = world.habit(alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    rec = world.generate(alice, habit).json()["recommendation"]
    return alice, habit, rec["id"]


def status_of(world, who, rec_id):
    return world.rec.get(f"{REC}/recommendations/{rec_id}", headers=who.auth).json()["status"]


def manual_edit(world, who, habit, start="08:00"):
    r = world.activity.patch(
        f"{ACT}/habits/{habit}/schedule",
        json={
            "frequency": "DAILY",
            "window_start": start,
            "window_end": "21:00",
            "timezone": "Europe/Berlin",
        },
        headers=who.auth,
    )
    assert r.status_code == 200, r.text


def occurrences(world, who, habit):
    r = world.activity.get(
        f"{ACT}/habits/{habit}/occurrences?from=2026-12-01&to=2026-12-29", headers=who.auth
    )
    return [
        (o["local_date"], o["status"], o["schedule_version_id"], o["state_version"])
        for o in r.json()
    ]


def test_acceptance_creates_exactly_one_new_schedule_version_at_the_next_local_midnight(
    world, ready
):
    alice, habit, rec_id = ready
    before_occurrences = occurrences(world, alice, habit)
    r = world.accept(alice, rec_id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (
        body["replayed"] is False
        and body["schedule_version"] == 2
        and body["effective_from"] == "2026-12-30"
    )
    assert (
        body["recommendation"]["status"] == "ACCEPTED"
        and body["recommendation"]["accepted_schedule_version"] == 2
    )
    versions = world.versions(alice, habit)
    assert [v["version_number"] for v in versions] == [1, 2]
    v1, v2 = versions
    assert (v2["created_by_source"], v2["window_start"], v2["window_end"]) == (
        "RECOMMENDATION",
        "18:00:00",
        "21:00:00",
    )
    assert v2["effective_from"] == "2026-12-30" and v2["effective_from_utc"].startswith(
        "2026-12-29T23:00:00"
    )  # Berlin midnight
    assert (
        v1["created_by_source"] == "USER"
        and v1["window_start"] == "07:00:00"
        and not v1["superseded"]
    )
    assert body["schedule_version_id"] == v2["id"]
    assert (
        occurrences(world, alice, habit) == before_occurrences
    )  # history untouched, still on version 1
    assert {o[2] for o in before_occurrences} == {v1["id"]}


def test_a_repeated_acceptance_returns_the_same_version_without_creating_another(world, ready):
    alice, habit, rec_id = ready
    first = world.accept(alice, rec_id).json()
    again = world.accept(alice, rec_id)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["schedule_version_id"] == first["schedule_version_id"]
    assert len(world.versions(alice, habit)) == 2


def test_concurrent_acceptances_create_one_version(world, ready):
    alice, habit, rec_id = ready
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: world.accept(alice, rec_id), range(4)))
    assert [r.status_code for r in results] == [200] * 4, [r.text for r in results]
    assert len({r.json()["schedule_version_id"] for r in results}) == 1
    assert len(world.versions(alice, habit)) == 2 and status_of(world, alice, rec_id) == "ACCEPTED"


def test_a_manual_edit_before_acceptance_makes_the_proposal_stale_and_is_never_overwritten(
    world, ready
):
    alice, habit, rec_id = ready
    manual_edit(world, alice, habit)
    r = world.accept(alice, rec_id)
    assert r.status_code == 409 and r.json()["code"] == "STALE_RECOMMENDATION"
    assert status_of(world, alice, rec_id) == "STALE"
    versions = world.versions(alice, habit)
    assert [v["created_by_source"] for v in versions] == ["USER", "USER"] and versions[1][
        "window_start"
    ] == "08:00:00"


def test_a_manual_edit_racing_the_acceptance_is_caught_atomically_by_activity(world, ready):
    """The advisory pre-check passes; the manual edit lands between the pre-check and Activity's own atomic check."""
    alice, habit, rec_id = ready
    world.link.before_patch = lambda: manual_edit(world, alice, habit)
    r = world.accept(alice, rec_id)
    assert r.status_code == 409 and r.json()["code"] == "STALE_RECOMMENDATION"
    patch = [c for c in world.link.calls if c[0] == "PATCH"]
    assert (
        patch
        and patch[-1][2]["expected-schedule-version"] == "1"
        and patch[-1][2]["x-schedule-source"] == "RECOMMENDATION"
    )
    versions = world.versions(alice, habit)
    assert [v["created_by_source"] for v in versions] == [
        "USER",
        "USER",
    ]  # no recommendation version exists
    assert versions[1]["window_start"] == "08:00:00"  # the newer user-initiated change survived
    assert status_of(world, alice, rec_id) == "STALE"


def test_an_archived_habit_makes_the_proposal_stale(world, ready):
    alice, habit, rec_id = ready
    assert (
        world.activity.post(f"{ACT}/habits/{habit}/archive", headers=alice.auth).status_code == 200
    )
    assert world.accept(alice, rec_id).status_code == 409
    assert status_of(world, alice, rec_id) == "STALE"


def test_an_expired_proposal_cannot_be_accepted(world, ready):
    alice, habit, rec_id = ready
    world.at(2027, 1, 13, 10)  # more than 14 days after generation
    r = world.accept(alice, rec_id)
    assert r.status_code == 409 and r.json()["code"] == "STALE_RECOMMENDATION"
    assert status_of(world, alice, rec_id) == "EXPIRED" and len(world.versions(alice, habit)) == 1


def test_activity_unavailable_before_commit_is_retryable_and_creates_nothing(world, ready):
    alice, habit, rec_id = ready
    world.link.fail_before_patch = 1
    r = world.accept(alice, rec_id)
    assert r.status_code == 503 and r.json()["code"] == "UPSTREAM_UNAVAILABLE"
    assert status_of(world, alice, rec_id) == "ACCEPTING" and len(world.versions(alice, habit)) == 1
    retried = world.accept(alice, rec_id)
    assert retried.status_code == 200 and retried.json()["replayed"] is False
    assert len(world.versions(alice, habit)) == 2 and status_of(world, alice, rec_id) == "ACCEPTED"


def test_activity_committed_but_the_response_was_lost_is_recovered_without_a_duplicate(
    world, ready
):
    alice, habit, rec_id = ready
    world.link.fail_after_patch = 1
    assert world.accept(alice, rec_id).status_code == 503
    assert (
        status_of(world, alice, rec_id) == "ACCEPTING" and len(world.versions(alice, habit)) == 2
    )  # Activity DID commit
    retried = world.accept(alice, rec_id)
    assert (
        retried.status_code == 200 and retried.json()["replayed"] is True
    )  # distinguished from a stale proposal
    assert len(world.versions(alice, habit)) == 2 and status_of(world, alice, rec_id) == "ACCEPTED"
    assert retried.json()["schedule_version"] == 2


def test_activity_committed_but_recommendation_failed_to_record_it_is_recovered(world, ready):
    alice, habit, rec_id = ready
    svc = world.rec.app.state.recommendation_service
    real_db = svc._db

    class Flaky:
        armed = False

        def tenant(self, who):
            if self.armed:
                self.armed = False
                raise OperationalError("SELECT 1", {}, Exception("connection lost"))
            return real_db.tenant(who)

    flaky = Flaky()
    svc._db = flaky
    world.link.after_patch = lambda: setattr(flaky, "armed", True)
    r = world.accept(alice, rec_id)
    assert r.status_code == 503 and r.json()["code"] == "DEPENDENCY"
    svc._db = real_db
    assert status_of(world, alice, rec_id) == "ACCEPTING" and len(world.versions(alice, habit)) == 2
    retried = world.accept(alice, rec_id)
    assert retried.status_code == 200 and retried.json()["replayed"] is True
    assert status_of(world, alice, rec_id) == "ACCEPTED" and len(world.versions(alice, habit)) == 2


def test_acceptance_never_stores_or_logs_the_callers_token(world, ready, caplog):
    alice, _habit, rec_id = ready
    token = alice.auth["Authorization"].removeprefix("Bearer ")
    with caplog.at_level("DEBUG"):
        world.link.fail_after_patch = 1
        world.accept(alice, rec_id)
        world.accept(alice, rec_id)
    assert token not in caplog.text
    from sqlalchemy import create_engine, text

    engine = create_engine(world.urls["migrator"])
    with engine.connect() as conn:
        dump = (
            conn.execute(
                text(
                    "SELECT r::text FROM recommendation.recommendations r WHERE id = :i UNION ALL "
                    "SELECT h::text FROM recommendation.status_history h WHERE recommendation_id = :i"
                ),
                {"i": rec_id},
            )
            .scalars()
            .all()
        )
    engine.dispose()
    assert dump and token not in " ".join(dump) and "eyJ" not in " ".join(dump)


# ---- acceptance versus dismissal -------------------------------------------------------------------
def test_dismiss_then_accept_is_rejected(world, ready):
    alice, habit, rec_id = ready
    assert world.dismiss(alice, rec_id).status_code == 200
    r = world.accept(alice, rec_id)
    assert (
        r.status_code == 409
        and r.json()["code"] == "RECOMMENDATION_DISMISSED"
        and len(world.versions(alice, habit)) == 1
    )


def test_accept_then_dismiss_is_rejected_and_the_version_stays(world, ready):
    alice, habit, rec_id = ready
    world.accept(alice, rec_id)
    r = world.dismiss(alice, rec_id)
    assert (
        r.status_code == 409
        and r.json()["code"] == "ALREADY_ACCEPTED"
        and len(world.versions(alice, habit)) == 2
    )


def test_a_dismissal_during_an_unfinished_acceptance_is_rejected(world, ready):
    alice, _habit, rec_id = ready
    world.link.fail_before_patch = 1
    world.accept(alice, rec_id)
    r = world.dismiss(alice, rec_id)
    assert r.status_code == 409 and r.json()["code"] == "ACCEPTANCE_IN_PROGRESS"


def test_acceptance_racing_dismissal_has_exactly_one_winner(world, ready):
    alice, habit, rec_id = ready
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(world.accept, alice, rec_id)
        d = pool.submit(world.dismiss, alice, rec_id)
        accepted, dismissed = a.result(), d.result()
    final = status_of(world, alice, rec_id)
    versions = len(world.versions(alice, habit))
    assert (accepted.status_code, dismissed.status_code) in {(200, 409), (409, 200)}
    assert (final, versions) in {("ACCEPTED", 2), ("DISMISSED", 1)}


def test_a_decided_recommendation_can_never_be_applied_again_later(world, ready):
    alice, habit, rec_id = ready
    world.dismiss(alice, rec_id)
    world.at(2026, 12, 30, 10)
    assert world.accept(alice, rec_id).status_code == 409
    assert len(world.versions(alice, habit)) == 1


def test_history_lists_every_status_newest_first(world, ready):
    alice, habit, rec_id = ready
    world.accept(alice, rec_id)
    detail = world.rec.get(f"{REC}/recommendations/{rec_id}", headers=alice.auth).json()
    assert [(h["from_status"], h["to_status"]) for h in detail["history"]] == [
        (None, "ACTIVE"), ("ACTIVE", "ACCEPTING"), ("ACCEPTING", "ACCEPTED"),
    ]  # fmt: skip
    listed = world.rec.get(f"{REC}/recommendations?habit_id={habit}", headers=alice.auth).json()
    assert [r["status"] for r in listed] == ["ACCEPTED"]
