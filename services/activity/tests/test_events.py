"""Activity lifecycle events: emitted in the same transaction, contract-valid, free of personal data."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from hl_activity.events import EVENT_TYPES, json_schemas, validate_event

pytestmark = pytest.mark.integration
BASE = "/api/activity/v1"
TODAY = "2026-12-05"
CLOSES = datetime(2026, 12, 5, 23, 0, tzinfo=UTC)


def types(rows):
    return [r["event_type"] for r in rows]


def test_creating_a_habit_emits_habit_and_schedule_events(api, outbox):
    me = api.person()
    habit = api.create_habit(me, target_value="3", unit="min")
    rows = outbox(me.tenant_id)
    assert types(rows) == ["activity.habit.created", "activity.schedule.version_created"]
    created = rows[0]["payload"]
    assert created["habit_id"] == habit["id"] and created["user_id"] == me.user_id
    assert created["target_value"] in (3, 3.0, "3.000") or float(created["target_value"]) == 3.0
    version = rows[1]["payload"]
    assert version["version_number"] == 1 and version["superseded_version_ids"] == []


def test_update_archive_and_schedule_change_emit_their_events(api, client, outbox):
    me = api.person()
    habit = api.create_habit(me)
    h = habit["id"]
    client.patch(f"{BASE}/habits/{h}", json={"name": "Renamed", "unit": "pages"}, headers=me.auth)
    client.patch(f"{BASE}/habits/{h}", json={"name": "Renamed"}, headers=me.auth)  # no real change
    client.patch(
        f"{BASE}/habits/{h}/schedule",
        json=api.schedule(frequency="WEEKLY_DAYS", weekdays=[2]),
        headers=me.auth,
    )
    client.post(f"{BASE}/habits/{h}/archive", headers=me.auth)
    client.post(f"{BASE}/habits/{h}/archive", headers=me.auth)  # idempotent: no second event
    rows = outbox(me.tenant_id)
    assert types(rows) == [
        "activity.habit.created", "activity.schedule.version_created", "activity.habit.updated",
        "activity.schedule.version_created", "activity.habit.archived",
    ]  # fmt: skip
    assert sorted(rows[2]["payload"]["changed_fields"]) == ["name", "unit"]
    assert rows[3]["payload"]["version_number"] == 2
    assert rows[4]["payload"]["removed_open_occurrences"] >= 1


def test_completed_missed_and_corrected_events_carry_full_versioned_state(
    api, client, outbox, clock
):
    me = api.person()
    done = api.create_habit(me, target_value="1")
    api.log(me, done["id"], logged_at="2026-12-05T09:00:00Z")
    completed = outbox(me.tenant_id, "activity.occurrence.completed")
    assert len(completed) == 1
    p = completed[0]["payload"]
    assert (p["status"], p["previous_status"], p["state_version"], p["cause"], p["late"]) == (
        "DONE",
        "OPEN",
        2,
        "MANUAL_LOG",
        False,
    )

    other = api.create_habit(me, target_value="1")
    occ = api.occurrence_on(me, other["id"], TODAY)
    client.post(f"{BASE}/occurrences/{occ['id']}/missed", headers=me.auth)
    clock.set(CLOSES + timedelta(hours=2))
    api.log(me, other["id"], logged_at="2026-12-05T12:00:00Z")
    missed = [
        r
        for r in outbox(me.tenant_id, "activity.occurrence.missed")
        if r["payload"]["habit_id"] == other["id"]
    ]
    corrected = outbox(me.tenant_id, "activity.occurrence.corrected")
    assert (
        len(missed) == 1
        and missed[0]["payload"]["cause"] == "EXPLICIT"
        and missed[0]["payload"]["state_version"] == 2
    )
    assert len(corrected) == 1
    c = corrected[0]["payload"]
    assert (c["status"], c["previous_status"], c["state_version"], c["late"]) == (
        "DONE",
        "MISSED",
        3,
        True,
    )
    assert (
        c["state_version"] > missed[0]["payload"]["state_version"]
    )  # consumers order by state_version


def test_auto_closing_emits_one_missed_event_per_occurrence(
    api, client, outbox, clock, scheduler_url
):
    from habitloop_common.database import Database
    from hl_activity.maintenance import close_overdue

    me = api.person()
    api.create_habit(me)
    clock.set(CLOSES + timedelta(minutes=1))
    db = Database(scheduler_url, "activity.habits")
    try:
        close_overdue(db, clock)
        close_overdue(db, clock)
    finally:
        db.dispose()
    missed = outbox(me.tenant_id, "activity.occurrence.missed")
    assert len(missed) == 1 and missed[0]["payload"]["cause"] == "AUTO_CLOSED"


def test_duplicates_partial_progress_and_failures_emit_nothing(api, client, outbox, clock):
    me = api.person()
    habit = api.create_habit(me, target_value="10")
    before = len(outbox(me.tenant_id))
    assert api.log(me, habit["id"], key="dup-key-12345", value="2").status_code == 201
    assert api.log(me, habit["id"], key="dup-key-12345", value="2").status_code == 200
    assert api.log(me, habit["id"], key="dup-key-12345", value="3").status_code == 409
    assert api.log(me, habit["id"], value="0").status_code == 422
    assert len(outbox(me.tenant_id)) == before  # progress alone is not a lifecycle event


def test_every_event_validates_against_its_contract_and_json_schema(api, client, outbox, clock):
    jsonschema = pytest.importorskip("jsonschema")
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    client.patch(f"{BASE}/habits/{habit['id']}", json={"unit": "x"}, headers=me.auth)
    client.patch(
        f"{BASE}/habits/{habit['id']}/schedule",
        json=api.schedule(frequency="WEEKLY_DAYS", weekdays=[3]),
        headers=me.auth,
    )
    api.log(me, habit["id"], logged_at="2026-12-05T09:00:00Z")
    client.post(f"{BASE}/habits/{habit['id']}/archive", headers=me.auth)
    schemas = json_schemas()
    rows = outbox(me.tenant_id)
    assert len(rows) >= 5
    for row in rows:
        event = validate_event(row)
        document = json.loads(event.model_dump_json())
        jsonschema.validate(document, schemas[row["event_type"]])
        assert event.version == 1 and str(event.tenant_id) == me.tenant_id


def test_every_declared_event_type_has_a_schema():
    schemas = json_schemas()
    assert set(schemas) == set(EVENT_TYPES)
    assert all(s["additionalProperties"] is False for s in schemas.values())


def test_payloads_contain_no_tokens_emails_or_names(api, client, outbox, keypair):
    me = api.person()
    habit = api.create_habit(me, name="Secret Diary", description="very private", target_value="1")
    api.log(me, habit["id"], note="felt great", logged_at="2026-12-05T09:00:00Z")
    blob = json.dumps(outbox(me.tenant_id), default=str).lower()
    for forbidden in (
        me.token.lower(),
        "bearer",
        "@",
        "secret diary",
        "very private",
        "felt great",
        "eyj",
    ):
        assert forbidden not in blob, forbidden


def test_the_correlation_id_travels_into_events(api, client, outbox):
    me = api.person()
    r = client.post(
        f"{BASE}/habits",
        json={"name": "Traced", "schedule": api.schedule()},
        headers={**me.auth, "X-Correlation-ID": "trace-abc-123"},
    )
    assert r.status_code == 201
    assert {row["correlation_id"] for row in outbox(me.tenant_id)} == {"trace-abc-123"}


def test_all_seven_event_types_are_emitted_complete_and_contract_valid(api, client, outbox, clock):
    jsonschema = pytest.importorskip("jsonschema")
    me = api.person()
    a = api.create_habit(me, target_value="1")  # habit.created + schedule.version_created
    client.patch(f"{BASE}/habits/{a['id']}", json={"unit": "km"}, headers=me.auth)  # habit.updated
    api.log(me, a["id"], logged_at="2026-12-05T09:00:00Z")  # occurrence.completed
    b = api.create_habit(me, target_value="1")
    occ = api.occurrence_on(me, b["id"], TODAY)
    client.post(f"{BASE}/occurrences/{occ['id']}/missed", headers=me.auth)  # occurrence.missed
    api.log(me, b["id"], logged_at="2026-12-05T09:30:00Z")  # occurrence.corrected
    client.post(f"{BASE}/habits/{b['id']}/archive", headers=me.auth)  # habit.archived
    rows = outbox(me.tenant_id)
    assert {r["event_type"] for r in rows} == set(
        EVENT_TYPES
    )  # every contract is exercised by a real change
    schemas = json_schemas()
    for row in rows:
        envelope = json.loads(validate_event(row).model_dump_json())
        jsonschema.validate(envelope, schemas[row["event_type"]])
        assert row["correlation_id"] and row["occurred_at"] and row["schema_version"] == 1
        if row["event_type"].startswith("activity.occurrence."):
            # everything a consumer needs to apply the event by itself, without calling back
            for key in (
                "occurrence_id",
                "habit_id",
                "user_id",
                "local_date",
                "status",
                "state_version",
                "completed_at",
                "closes_at",
                "late",
            ):
                assert key in row["payload"], key
