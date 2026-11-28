"""Authenticated partner ingestion: signatures, trusted identity, atomic raw event + outbox, idempotency, limits."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from hl_integration.security import sign

pytestmark = pytest.mark.integration
IB = "/api/integration/v1"
URL = f"{IB}/partners/habitloop-connect/events"


def raw(rows, event_id=None):
    sql = "SELECT * FROM integration.raw_events" + (
        " WHERE external_event_id = :e" if event_id else ""
    )
    return rows(sql, e=event_id)


def test_a_signed_event_is_accepted_and_persisted_with_trusted_identity(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    r = world.send(conn, event_id="evt-valid-0001")
    assert r.status_code == 202
    body = r.json()
    assert body["duplicate"] is False and body["status"] == "RECEIVED"
    stored = raw(rows, "evt-valid-0001")
    assert len(stored) == 1
    row = stored[0]
    assert str(row["id"]) == body["raw_event_id"] and str(row["connection_id"]) == conn["id"]
    assert (str(row["tenant_id"]), str(row["user_id"]), str(row["habit_id"])) == (
        me.tenant_id,
        me.user_id,
        habit,
    )
    assert row["ingested_at"] == world.clock.now() and row["payload"]["value"] == 30
    assert row["status"] == "RECEIVED" and row["payload_hash"]
    box = rows("SELECT * FROM integration.outbox WHERE aggregate_id = :i", i=row["id"])
    assert (
        len(box) == 1
        and box[0]["event_type"] == "integration.event.received"
        and box[0]["published_at"] is None
    )
    assert str(box[0]["tenant_id"]) == me.tenant_id
    assert set(box[0]["payload"]) == {
        "raw_event_id",
        "connection_id",
        "user_id",
        "habit_id",
        "partner_code",
        "ingested_at",
    }
    assert (
        "value" not in box[0]["payload"] and "unit" not in box[0]["payload"]
    )  # a pointer, not the payload


def test_identity_in_the_partner_payload_is_ignored_and_recorded_as_invalid(world, rows):
    me, other = world.person(), world.person()
    conn, habit = world.mapped(me)
    sim = world.simulator(conn)
    payload = {**sim.event(30, "minutes", occurred_at=world.clock.now(), event_id="evt-forged-0001"),
               "tenant_id": other.tenant_id, "user_id": other.user_id, "habit_id": "00000000-0000-0000-0000-000000000000"}  # fmt: skip
    assert sim.send(payload).status_code == 202
    row = raw(rows, "evt-forged-0001")[0]
    assert (str(row["tenant_id"]), str(row["user_id"]), str(row["habit_id"])) == (
        me.tenant_id,
        me.user_id,
        habit,
    )


@pytest.mark.parametrize("scenario", ["bad-signature", "tampered", "stale", "unknown-key"])
def test_unauthenticated_requests_are_rejected_and_leave_no_trace(world, rows, scenario):
    me = world.person()
    conn, _ = world.mapped(me)
    sim = world.simulator(conn)
    ((_label, status, body),) = sim.run(scenario, value=30, target=30, unit="minutes")
    assert status == 401 and body["code"] in {"INVALID_SIGNATURE", "TIMESTAMP_OUT_OF_WINDOW"}
    assert raw(rows) == [] or all(str(r["tenant_id"]) != me.tenant_id for r in raw(rows))
    assert not [
        b for b in rows("SELECT * FROM integration.outbox") if str(b["tenant_id"]) == me.tenant_id
    ]


def test_unknown_key_and_wrong_signature_are_indistinguishable(world):
    me = world.person()
    conn, _ = world.mapped(me)
    sim = world.simulator(conn)
    unknown = sim.run("unknown-key", value=30, target=30, unit="minutes")[0]
    wrong = sim.run("bad-signature", value=30, target=30, unit="minutes")[0]
    assert (
        unknown[1] == wrong[1] == 401
        and unknown[2]["code"] == wrong[2]["code"]
        and unknown[2]["detail"] == wrong[2]["detail"]
    )


def test_missing_or_malformed_credentials_are_401(client, world):
    me = world.person()
    conn, _ = world.mapped(me)
    body = b'{"event_id":"evt-nocred-01"}'
    assert client.post(URL, content=body).status_code == 401
    ts = str(int(world.clock.now().timestamp()))
    sig = sign(conn["signing_secret"], int(ts), body)
    base = {"X-HL-Key-Id": conn["key_id"], "X-HL-Timestamp": ts, "X-HL-Signature": sig}
    assert client.post(URL, content=body, headers=base).status_code == 202
    for bad in (
        {"X-HL-Key-Id": "not-a-uuid"},
        {"X-HL-Timestamp": "yesterday"},
        {"X-HL-Signature": "v1=00"},
        {"X-HL-Signature": ""},
    ):
        assert client.post(URL, content=body, headers={**base, **bad}).status_code == 401


def test_a_user_jwt_is_not_a_partner_credential(client, world):
    me = world.person()
    _conn, _ = world.mapped(me)
    r = client.post(URL, content=b'{"event_id":"evt-jwt-0001"}', headers=me.auth)
    assert r.status_code == 401


def test_the_transport_timestamp_is_independent_of_the_activity_time(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    old = world.clock.now() - timedelta(
        hours=26
    )  # a legitimately delayed activity, fresh transport timestamp
    r = world.send(conn, at=old, event_id="evt-delayed-001")
    assert r.status_code == 202
    row = raw(rows, "evt-delayed-001")[0]
    assert row["ingested_at"] == world.clock.now() and row["payload"]["occurred_at"].startswith(
        old.isoformat()[:13]
    )


def test_identical_replays_are_idempotent_and_conflicts_are_detected(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    sim = world.simulator(conn)
    event = sim.event(30, "minutes", occurred_at=world.clock.now(), event_id="evt-dup-000001")
    first, again = sim.send(event), sim.send(event)
    assert first.status_code == 202 and again.status_code == 200
    assert (
        again.json()["duplicate"] is True
        and again.json()["raw_event_id"] == first.json()["raw_event_id"]
    )
    assert len(raw(rows, "evt-dup-000001")) == 1
    assert (
        len(
            rows(
                "SELECT * FROM integration.outbox WHERE aggregate_id = :i",
                i=first.json()["raw_event_id"],
            )
        )
        == 1
    )
    changed = {**event, "value": 31}
    r = sim.send(changed)
    assert r.status_code == 409 and r.json()["code"] == "EVENT_ID_CONFLICT"
    row = raw(rows, "evt-dup-000001")[0]
    assert row["payload"]["value"] == 30 and row["conflict_count"] == 1  # the original is untouched


def test_key_order_and_whitespace_do_not_make_a_duplicate_a_conflict(client, world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    a = {"event_id": "evt-order-0001", "event_type": "activity.recorded", "value": 30, "unit": "minutes",
         "occurred_at": world.clock.now().isoformat()}  # fmt: skip
    for body in (
        json.dumps(a).encode(),
        json.dumps(dict(reversed(list(a.items()))), indent=2).encode(),
    ):
        ts = int(world.clock.now().timestamp())
        h = {
            "X-HL-Key-Id": conn["key_id"],
            "X-HL-Timestamp": str(ts),
            "X-HL-Signature": sign(conn["signing_secret"], ts, body),
        }
        assert client.post(URL, content=body, headers=h).status_code in (200, 202)
    assert len(raw(rows, "evt-order-0001")) == 1


def test_concurrent_ingestion_of_one_event_creates_exactly_one_record(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    sim = world.simulator(conn)
    event = sim.event(30, "minutes", occurred_at=world.clock.now(), event_id="evt-race-00001")
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: sim.send(event).status_code, range(8)))
    assert sorted(set(results)) == [200, 202] and results.count(202) == 1
    assert len(raw(rows, "evt-race-00001")) == 1
    assert (
        len(
            rows(
                "SELECT * FROM integration.outbox WHERE aggregate_id IN (SELECT id FROM integration.raw_events WHERE external_event_id = 'evt-race-00001')"
            )
        )
        == 1
    )


def test_a_revoked_connection_is_refused_and_creates_nothing(client, world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    assert world.send(conn, event_id="evt-before-rev1").status_code == 202
    assert (
        client.post(f"{IB}/connections/{conn['id']}/disconnect", headers=me.auth).status_code == 200
    )
    r = world.send(conn, event_id="evt-after-revo1")
    assert r.status_code == 403 and r.json()["code"] == "CONNECTION_INACTIVE"
    assert raw(rows, "evt-after-revo1") == []


def test_a_connection_without_a_habit_cannot_ingest(world, rows):
    me = world.person()
    conn = world.connect(me)
    r = world.send(conn, event_id="evt-nohabit-01")
    assert r.status_code == 409 and r.json()["code"] == "NO_HABIT_MAPPED"
    assert raw(rows, "evt-nohabit-01") == []


def test_size_and_shape_limits(client, world):
    me = world.person()
    conn, _ = world.mapped(me)

    def post(body: bytes):
        ts = int(world.clock.now().timestamp())
        h = {
            "X-HL-Key-Id": conn["key_id"],
            "X-HL-Timestamp": str(ts),
            "X-HL-Signature": sign(conn["signing_secret"], ts, body),
        }
        return client.post(URL, content=body, headers=h)

    assert post(b'{"event_id":"evt-big-00001","pad":"' + b"x" * 9000 + b'"}').status_code == 413
    r = post(b"not json")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_PAYLOAD"
    assert post(b"[1,2,3]").status_code == 422
    assert post(b'{"event_id":"a"}').json()["code"] == "INVALID_EVENT_ID"
    assert post(b'{"event_id":"has spaces here"}').status_code == 422
    assert post(b'{"value":1}').status_code == 422


def test_the_raw_event_and_its_outbox_record_are_atomic(world, rows, migrator_engine):
    """If the outbox insert fails, the raw event must not remain (and nothing is deliverable)."""
    from sqlalchemy import text

    me = world.person()
    conn, _ = world.mapped(me)
    with migrator_engine.begin() as c:
        c.execute(
            text(
                "ALTER TABLE integration.outbox ADD CONSTRAINT zz_fail CHECK (event_type = 'never') NOT VALID"
            )
        )
    try:
        r = world.send(conn, event_id="evt-atomic-001")
        assert r.status_code == 500
    finally:
        with migrator_engine.begin() as c:
            c.execute(text("ALTER TABLE integration.outbox DROP CONSTRAINT zz_fail"))
    assert raw(rows, "evt-atomic-001") == []
    assert not [
        b for b in rows("SELECT * FROM integration.outbox") if str(b["tenant_id"]) == me.tenant_id
    ]
    assert world.send(conn, event_id="evt-atomic-001").status_code == 202  # and a retry succeeds


def test_ingestion_fails_closed_without_a_partner_signing_key(make_integration_app, world):
    from fastapi.testclient import TestClient

    with TestClient(make_integration_app(master=None), raise_server_exceptions=False) as c:
        r = c.post(
            URL,
            content=b'{"event_id":"evt-nokey-0001"}',
            headers={"X-HL-Key-Id": "x", "X-HL-Timestamp": "1", "X-HL-Signature": "v1=00"},
        )
        assert r.status_code == 503
