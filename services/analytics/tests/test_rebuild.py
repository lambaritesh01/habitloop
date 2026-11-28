"""Rebuild from the authoritative snapshot: equivalence, loss recovery, interruption, events arriving during a rebuild, operator separation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from hl_analytics.projector import Projector
from hl_analytics.rebuild import Rebuilder
from hl_analytics.store import Store, challenge_pk, cohort_pk, user_pk
from hl_analytics.testkit import occurrence
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.integration
# entity_version is excluded for participations: the Challenge row version also moves on updates that emit no event (e.g. a ledger
# recompute that changes nothing), so the live projection holds the last EVENT version and a rebuild holds the current ROW version (>=)
VOLATILE = {
    "updated_at",
    "rev",
    "event_id",
    "ttl",
    "last_event_type",
    "claimed_at",
    "finished_at",
    "version",
    "GSI1SK",
    "entity_version",
}


def normalise(store: Store, world: Any, who: Any, challenge: str | None = None) -> dict[str, Any]:
    """The user's projection (facts, metadata, versions, summaries, cohort rows, participation markers) without volatile bookkeeping."""
    items = list(store.query(user_pk(who.tenant_id, who.user_id))) + [  # type: ignore[arg-type]
        i
        for i in store.query(cohort_pk(who.tenant_id))
        if i["SK"] == f"M#{who.user_id}" or i["SK"].endswith(f"#U#{who.user_id}")  # type: ignore[union-attr]
    ]
    if challenge:
        p = store.get(challenge_pk(challenge), f"P#{who.user_id}")
        items += [p] if p else []
        m = store.get(challenge_pk(challenge), "META")
        items += [m] if m else []
    return {
        (i["PK"], i["SK"]): {k: v for k, v in i.items() if k not in VOLATILE and k != "GSI1SK"}
        for i in items
        if i["SK"] != "DASH"
    }


def populate(world: Any) -> tuple[Any, str, str]:
    alice, owner = world.person(), world.person()
    world.at(2026, 12, 1)
    habit = world.habit(alice)
    challenge = world.challenge(owner, target_value=4)
    world.join(alice, challenge, habit)
    for i, ch in enumerate("DDMDDM"):  # 1..6 Dec; the 3rd and the 6th are missed
        if (
            i == 3
        ):  # 4 Dec 09:00: a late correction of the missed 3 Dec occurrence (inside its 24 h window)
            world.at(2026, 12, 4, 9)
            world.log(alice, habit, logged_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC))
        world.at(2026, 12, 1 + i, 12)
        if ch == "D":
            world.log(alice, habit)
    world.at(2026, 12, 8)
    world.close_days()
    world.flush()
    return alice, habit, challenge


def rebuilder(world: Any) -> Rebuilder:
    return Rebuilder(
        world.store, world.projector, world.db("operator", "activity.habits"), world.clock
    )


def test_a_rebuild_reproduces_the_projection_built_from_live_events(world):
    alice, _habit, challenge = populate(world)
    before = normalise(world.store, world, alice, challenge)
    assert len(before) > 8
    live_version = world.store.get(challenge_pk(challenge), f"P#{alice.user_id}")["entity_version"]
    stats = rebuilder(world).rebuild_user(alice.tenant_id, alice.user_id)
    rebuilder(world).rebuild_challenges()
    assert (
        stats["habits"] == 1 and stats["occurrences"] == 7
    )  # 1-6 Dec plus 7 Dec closed as MISSED by the maintenance run
    assert (
        normalise(world.store, world, alice, challenge) == before
    )  # identical derived values from the authoritative snapshot
    assert (
        world.store.get(challenge_pk(challenge), f"P#{alice.user_id}")["entity_version"]
        >= live_version
    )
    assert world.store.get(f"RB#{alice.tenant_id}#{alice.user_id}", "STATE")["status"] == "COMPLETE"
    again = rebuilder(world).rebuild_user(alice.tenant_id, alice.user_id)
    assert (
        again == stats and normalise(world.store, world, alice, challenge) == before
    )  # repeatable


def test_a_rebuild_restores_a_projection_that_was_lost(world):
    alice, habit, challenge = populate(world)
    before = normalise(world.store, world, alice, challenge)
    for item in world.store.query(user_pk(alice.tenant_id, alice.user_id)):  # type: ignore[union-attr]
        world.store.delete(item["PK"], item["SK"])
    for item in world.store.query(cohort_pk(alice.tenant_id)):  # type: ignore[union-attr]
        world.store.delete(item["PK"], item["SK"])
    world.store.delete(challenge_pk(challenge), f"P#{alice.user_id}")
    world.store.delete(challenge_pk(challenge), "META")
    assert world.api(alice, f"/habits/{habit}/summary").status_code == 404  # the loss is real
    rebuilder(world).rebuild_user(alice.tenant_id, alice.user_id)
    rebuilder(world).rebuild_challenges()
    assert normalise(world.store, world, alice, challenge) == before
    assert world.api(alice, f"/habits/{habit}/summary").json()["totals"]["done"] == 5


def test_an_interrupted_rebuild_is_visible_and_a_second_run_completes_it(world, monkeypatch):
    alice, _habit, challenge = populate(world)
    before = normalise(world.store, world, alice, challenge)
    original = Projector.recompute_habit

    def explode(self: Projector, *a: Any, **k: Any) -> Any:
        raise RuntimeError("operator process killed")

    monkeypatch.setattr(Projector, "recompute_habit", explode)
    with pytest.raises(RuntimeError):
        rebuilder(world).rebuild_user(alice.tenant_id, alice.user_id)
    assert (
        world.store.get(f"RB#{alice.tenant_id}#{alice.user_id}", "STATE")["status"] == "RUNNING"
    )  # honest about the half-done state
    monkeypatch.setattr(Projector, "recompute_habit", original)
    rebuilder(world).rebuild_user(alice.tenant_id, alice.user_id)
    rebuilder(world).rebuild_challenges()
    assert world.store.get(f"RB#{alice.tenant_id}#{alice.user_id}", "STATE")["status"] == "COMPLETE"
    assert normalise(world.store, world, alice, challenge) == before


def test_a_newer_live_event_arriving_during_a_rebuild_is_never_overwritten_by_the_older_snapshot(
    world, monkeypatch
):
    alice, habit, _challenge = populate(world)
    r = rebuilder(world)
    original = Rebuilder._purge_user
    ids_like = type(
        "I",
        (),
        {
            "tenant": alice.tenant_id,
            "user": alice.user_id,
            "habit": habit,
            "version": "00000000-0000-4000-8000-000000000001",
        },
    )

    def purge_then_live_event(self: Rebuilder, tenant: str, user: str) -> None:
        original(self, tenant, user)
        from datetime import date

        live = occurrence(
            ids_like, date(2026, 12, 5), "DONE", version=99, tz="Europe/Berlin"
        )  # a state the snapshot does not know yet
        assert self._projector.apply(live).kind == "APPLIED"

    monkeypatch.setattr(Rebuilder, "_purge_user", purge_then_live_event)
    r.rebuild_user(alice.tenant_id, alice.user_id)
    fact = world.store.get(user_pk(alice.tenant_id, alice.user_id), f"H#{habit}#D#2026-12-05")
    assert fact["state_version"] == 99  # the version guard kept the newer live state


def test_the_snapshot_covers_only_what_the_operator_role_may_export(world):
    alice, habit, _challenge = populate(world)
    engine = create_engine(world.urls["operator"])
    try:
        with engine.connect() as c:
            for sql in ("SELECT * FROM activity.habits", "SELECT * FROM activity.occurrences", "SELECT * FROM challenge.participations",
                        "SELECT * FROM integration.raw_events", "UPDATE activity.occurrences SET status = 'DONE'"):  # fmt: skip
                with pytest.raises(ProgrammingError, match="permission denied"):
                    c.execute(text(sql))
                c.rollback()
            history = c.execute(
                text("SELECT activity.export_history(:t, :u, :h)"),
                {"t": alice.tenant_id, "u": alice.user_id, "h": habit},
            ).scalar_one()
            assert {o["status"] for o in history["occurrences"]} <= {"DONE", "MISSED"} and len(
                history["versions"]
            ) == 1
            assert all(
                "name" not in str(o) and "email" not in str(o) for o in history["occurrences"]
            )
            other = c.execute(
                text("SELECT activity.export_history(:t, gen_random_uuid(), :h)"),
                {"t": alice.tenant_id, "h": habit},
            ).scalar_one()
            assert other == {
                "versions": [],
                "occurrences": [],
            }  # the scope is the caller-named user: no accidental cross-user rows
    finally:
        engine.dispose()
