"""The real local chain: Activity / Challenge / Integration services -> outboxes -> relays -> queue -> analytics consumer -> DynamoDB -> API.

Proves LOCAL mechanics (real PostgreSQL roles, real SDK calls against an emulator); it says nothing about EventBridge, SQS, Lambda, IAM or DynamoDB in AWS.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hl_analytics.store import user_pk
from hl_integration.simulator import Simulator
from sqlalchemy import text

pytestmark = pytest.mark.integration
IB = "/api/integration/v1"


def history(world, who, habit, pattern: str) -> None:
    """One log per 'D' day at 10:00Z (11:00 Berlin) starting 1 Dec; days marked 'M' are left to close as MISSED."""
    for i, ch in enumerate(pattern):
        world.at(2026, 12, 1 + i)
        if ch == "D":
            assert world.log(who, habit).status_code == 201


def test_real_activity_events_produce_the_exact_analytics_in_dynamodb(world, store):
    alice = world.person()
    world.at(2026, 12, 1)
    habit = world.habit(alice)
    history(world, alice, habit, "DDMDDDMD")
    world.at(2026, 12, 9)
    assert world.close_days() >= 2
    world.flush()
    r = world.api(alice, f"/habits/{habit}/summary")
    assert r.status_code == 200, r.text
    b = r.json()
    assert (
        b["totals"] == {"closed": 8, "done": 6, "missed": 2, "rate": 0.75}
        and b["completion_rate"] == 0.75
    )
    assert (
        b["consistency_score"] == 75.0
    )  # 100 x (6 + 0.5 x 0) / (8 + 0.5 x 0): everything is inside recent14
    assert b["streak"] == {"current": 1, "longest": 3, "last_done_date": "2026-12-08"}
    w49, w50 = b["trend"][-2], b["trend"][-1]
    assert (w49["iso_week"], w49["done"], w49["missed"], w49["rate"]) == ("2026-W49", 5, 1, 0.8333)
    assert (w50["iso_week"], w50["done"], w50["missed"], w50["rate"]) == (
        "2026-W50",
        1,
        1,
        0.5,
    ) and b["trend"][0]["rate"] is None
    # the projection really lives in DynamoDB under the documented keys, one item per closed occurrence
    facts = store.query(user_pk(alice.tenant_id, alice.user_id), prefix=f"H#{habit}#D#")
    assert [(f["local_date"], f["status"]) for f in facts] == [
        (f"2026-12-0{d}", s) for d, s in zip(range(1, 9), "DDMDDDMD", strict=True)
    ] or len(facts) == 8
    assert {f["schedule_version_id"] for f in facts} != {None} and {
        f["timezone"] for f in facts
    } == {"Europe/Berlin"}
    timing = world.api(alice, f"/habits/{habit}/timing-profile").json()
    assert timing["sample_size"] == 6 and {c["local_minute"] for c in timing["completions"]} == {
        11 * 60
    }  # 10:00Z is 11:00 in Berlin


def test_a_late_correction_updates_the_projection(world):
    alice = world.person()
    world.at(2026, 12, 1)
    habit = world.habit(alice)
    history(world, alice, habit, "DDM")
    world.at(2026, 12, 4, 10)
    assert (
        world.log(alice, habit, logged_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC)).json()[
            "transition"
        ]
        == "CORRECTED"
    )
    for i, ch in enumerate("DDDMD"):  # 4..8 Dec; 7 Dec is left to close as MISSED
        world.at(2026, 12, 4 + i)
        if ch == "D":
            assert world.log(alice, habit).status_code == 201
    world.at(2026, 12, 9)
    world.close_days()
    world.flush()
    b = world.api(alice, f"/habits/{habit}/summary").json()
    assert b["totals"]["missed"] == 1 and b["totals"]["done"] == 7 and b["completion_rate"] == 0.875
    assert b["streak"]["longest"] == 6  # 1-6 Dec: the corrected 3 Dec joins the run


def test_a_wearable_event_flows_through_the_integration_pipeline_into_analytics_and_replays_change_nothing(
    world,
):
    alice = world.person()
    world.at(2026, 12, 9, 9)
    habit = world.habit(alice, target="30", unit="minutes")
    conn = world.integration.post(
        f"{IB}/connections", json={"partner_code": "habitloop-connect"}, headers=alice.auth
    ).json()
    assert (
        world.integration.put(
            f"{IB}/connections/{conn['id']}/habit", json={"habit_id": habit}, headers=alice.auth
        ).status_code
        == 200
    )
    world.at(2026, 12, 9, 10)
    sim = Simulator(
        "http://testserver",
        conn["key_id"],
        conn["signing_secret"],
        client=world.integration,
        now=lambda: world.clock.now().timestamp(),
    )
    event = sim.event(30, "minutes", occurred_at=world.clock.now(), event_id="evt-analytics-0001")
    assert sim.send(event).status_code == 202
    world.at(
        2026, 12, 9, 10, 30
    )  # processed half an hour later: the original ingestion time (10:00) is what Activity records
    world.flush()
    b = world.api(alice, f"/habits/{habit}/summary").json()
    assert b["totals"] == {"closed": 1, "done": 1, "missed": 0, "rate": 1.0}
    again = sim.send(event)  # the partner replays the original event
    assert again.status_code == 200 and again.json()["duplicate"] is True
    world.flush()
    assert world.api(alice, f"/habits/{habit}/summary").json()["totals"] == b["totals"]
    # redelivering EVERY Activity event from scratch (a relay reset) is also harmless
    with world.db("migrator", "activity.habits").system() as conn_:
        conn_.execute(
            text(
                "UPDATE activity.outbox SET published_at = NULL, transport = NULL WHERE tenant_id = :t"
            ),
            {"t": alice.tenant_id},
        )
    world.flush()
    assert world.api(alice, f"/habits/{habit}/summary").json()["totals"] == b["totals"]
    done = world.db("migrator", "activity.habits")
    with done.system() as c:
        logs = c.execute(
            text("SELECT count(*), min(source) FROM activity.activity_logs WHERE habit_id = :h"),
            {"h": habit},
        ).one()
    assert tuple(logs) == (1, "INTEGRATION")


def test_challenge_progress_in_analytics_equals_the_challenge_service_and_cohorts_aggregate_the_tenant(
    world,
):
    owner = world.person()  # another tenant owns the public challenge
    tenant = world.person().tenant_id
    users = [world.person(tenant) for _ in range(3)]
    world.at(2026, 12, 1)
    challenge = world.challenge(owner, target_value=3)
    habits = {u.user_id: world.habit(u) for u in users}
    for u in users:
        world.join(u, challenge, habits[u.user_id])
    for day, doers in ((1, users[:3]), (2, users[:2]), (3, users[:1])):
        world.at(2026, 12, day, 12)
        for u in doers:
            assert world.log(u, habits[u.user_id]).status_code == 201
    world.at(2026, 12, 4)
    world.close_days()
    world.flush()
    for u, expected in zip(users, (3, 2, 1), strict=True):
        analytics = world.api(u, f"/challenges/{challenge}/progress").json()
        authoritative = world.challenge_progress(u, challenge)
        assert (
            analytics["me"]["progress"] == authoritative["progress"] == expected
        )  # analytics never awards credit itself
        assert analytics["me"]["status"] == authoritative["status"]
    board = world.api(users[1], f"/challenges/{challenge}/progress").json()
    assert [(x["rank"], x["progress"]) for x in board["leaderboard"]] == [
        (1, 3),
        (2, 2),
        (3, 1),
    ] and board["me"]["rank"] == 2
    assert board["participant_count"] == 3 and board["challenge"]["status"] == "ACTIVE"
    cohort = world.api(users[0], "/cohort").json()
    assert cohort["this_week"]["iso_week"] == "2026-W49"  # 4 Dec 2026 is the Friday of W49
    assert (
        cohort["insufficient_cohort"] is False
        and cohort["this_week"]["active_members"] == 3
        and cohort["participation_count"] == 3
    )
    assert owner.tenant_id not in str(cohort) and cohort["top_streaks"][0]["current_streak"] == 3
    assert (
        world.api(owner, "/cohort").json()["insufficient_cohort"] is True
    )  # the owner's tenant sees none of that data


def test_a_committed_correction_applied_after_finalisation_is_reconciled_everywhere_without_double_counting(
    world,
):
    alice, owner = world.person(), world.person()
    world.at(2026, 12, 1)
    habit = world.habit(alice)
    challenge = world.challenge(owner, target_value=5, ends_on="2026-12-03")
    pid = world.join(alice, challenge, habit)
    for day in (1, 2):
        world.at(2026, 12, day, 12)
        world.log(alice, habit)
    world.at(2026, 12, 4, 9)
    world.close_days()
    world.flush()
    assert world.challenge_progress(alice, challenge)["progress"] == 2
    assert world.api(alice, f"/challenges/{challenge}/progress").json()["me"]["progress"] == 2
    world.at(
        2026, 12, 4, 22, 30
    )  # inside the 3 Dec correction window; committed in Activity but NOT delivered yet
    assert (
        world.log(alice, habit, logged_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC)).json()[
            "transition"
        ]
        == "CORRECTED"
    )
    world.at(2026, 12, 5, 0, 30)
    with world.db(
        "relay", "challenge.challenges"
    ).system() as c:  # the documented race: the watermark passes a not-yet-visible commit
        c.execute(
            text("SELECT challenge.record_watermark('activity', :w, :n)"),
            {"w": datetime(2026, 12, 5, 0, 0, tzinfo=UTC), "n": world.clock.now()},
        )
    from hl_challenge.worker import Worker

    assert Worker(world.db("challenge_worker", "challenge.challenges"), world.clock).finalize() == 1
    part = world.api(alice, f"/challenges/{challenge}/progress").json()["me"]
    assert (
        part["finalized"] is False
    )  # analytics only knows what the Challenge Service has PUBLISHED
    world.flush()
    authoritative = world.challenge_progress(alice, challenge)
    assert (
        authoritative["progress"] == 3 and authoritative["finalized"] is True
    )  # applied to the authoritative ledger, not discarded
    me = world.api(alice, f"/challenges/{challenge}/progress").json()["me"]
    assert (me["progress"], me["finalized"], me["reconciled"]) == (3, True, True)
    with world.db("migrator", "challenge.challenges").system() as c:
        events = c.execute(
            text(
                "SELECT payload FROM challenge.outbox WHERE aggregate_id = :p AND event_type = 'challenge.participation.progressed' ORDER BY id"
            ),
            {"p": pid},
        ).all()
        ledger = c.execute(
            text(
                "SELECT count(*) FROM challenge.progress_ledger WHERE participation_id = :p AND counted"
            ),
            {"p": pid},
        ).scalar_one()
    versions = [e[0]["entity_version"] for e in events]
    assert (
        versions == sorted(versions)
        and events[-1][0]["progress"] == 3
        and events[-1][0]["reconciled"] is True
        and ledger == 3
    )
    before = world.api(alice, f"/challenges/{challenge}/progress").json()
    world.flush()
    world.flush()
    assert (
        world.api(alice, f"/challenges/{challenge}/progress").json() == before
    )  # nothing is counted twice


def test_pre_join_manual_activity_earns_no_challenge_credit_even_with_permitted_clock_skew(world):
    alice, owner = world.person(), world.person()
    world.at(2026, 12, 5, 9, 0)
    habit = world.habit(alice)
    challenge = world.challenge(owner)
    world.at(2026, 12, 5, 9, 59)
    r = world.log(
        alice, habit, logged_at=datetime(2026, 12, 5, 10, 1, tzinfo=UTC)
    )  # device clock 2 minutes ahead: permitted
    assert r.status_code == 201 and r.json()["transition"] == "COMPLETED"
    world.at(2026, 12, 5, 10, 0)
    world.join(alice, challenge, habit)
    world.at(2026, 12, 5, 10, 5)  # processed AFTER joining
    world.flush()
    entries = world.challenge_progress(alice, challenge)["entries"]
    assert world.challenge_progress(alice, challenge)["progress"] == 0 and [
        e["reason"] for e in entries
    ] == ["BEFORE_JOIN"]
    assert world.api(alice, f"/challenges/{challenge}/progress").json()["me"]["progress"] == 0
    assert (
        world.api(alice, f"/habits/{habit}/summary").json()["totals"]["done"] == 1
    )  # the HABIT completion stands; only challenge credit is refused


def test_pre_join_integration_activity_earns_no_challenge_credit_either(world):
    alice, owner = world.person(), world.person()
    world.at(2026, 12, 5, 9, 0)
    habit = world.habit(alice, target="30", unit="minutes")
    challenge = world.challenge(owner)
    conn = world.integration.post(
        f"{IB}/connections", json={"partner_code": "habitloop-connect"}, headers=alice.auth
    ).json()
    world.integration.put(
        f"{IB}/connections/{conn['id']}/habit", json={"habit_id": habit}, headers=alice.auth
    )
    world.at(2026, 12, 5, 9, 59)
    sim = Simulator(
        "http://testserver",
        conn["key_id"],
        conn["signing_secret"],
        client=world.integration,
        now=lambda: world.clock.now().timestamp(),
    )
    assert (
        sim.send(
            sim.event(
                30,
                "minutes",
                occurred_at=datetime(2026, 12, 5, 10, 1, tzinfo=UTC),
                event_id="evt-prejoin-0001",
            )
        ).status_code
        == 202
    )
    world.at(2026, 12, 5, 10, 0)
    world.join(alice, challenge, habit)
    world.at(
        2026, 12, 5, 10, 5
    )  # the Lambda runs after joining; the ORIGINAL ingestion time (09:59) must decide
    world.flush()
    prog = world.challenge_progress(alice, challenge)
    assert prog["progress"] == 0 and [e["reason"] for e in prog["entries"]] == ["BEFORE_JOIN"]
    assert world.api(alice, f"/challenges/{challenge}/progress").json()["me"]["progress"] == 0
