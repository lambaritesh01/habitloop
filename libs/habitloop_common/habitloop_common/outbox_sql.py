"""SQL for a service-owned transactional outbox plus its relay access functions (ADR-006).

Used by the Challenge (0003) and Integration (0002) migrations so both services publish with exactly the same
mechanics as the Activity outbox. Every function is SECURITY DEFINER with a pinned search_path. The relay role
gets EXECUTE on the five ``relay_*`` functions only and NO table privilege; the owning service's API role gets
nothing on the outbox at all (rows are written by definer functions or triggers).

``published_at`` + ``transport`` mean "handed to the configured transport" (``local-file``, ``local-lambda``,
``eventbridge`` ...). A local transport is never an AWS publication.
"""

from __future__ import annotations

import re

_IDENT = re.compile(r"[a-z_][a-z0-9_]*")

RELAY_FUNCTIONS = (
    "relay_claim(integer, timestamptz)",
    "relay_ack(bigint, text, timestamptz)",
    "relay_fail(bigint, text, timestamptz, integer)",
    "relay_status(timestamptz)",
    "relay_low_watermark(timestamptz, text)",
)


def outbox_statements(schema: str, *, relay_role: str = "svc_relay") -> list[str]:
    if not _IDENT.fullmatch(schema) or not _IDENT.fullmatch(relay_role):
        raise ValueError("schema and role must be simple lower-case identifiers")
    definer = f"LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {schema}, pg_temp"
    s = schema
    return [
        f"""CREATE TABLE {s}.outbox (
            id bigserial PRIMARY KEY,
            event_id uuid NOT NULL DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            aggregate_type text NOT NULL,
            aggregate_id uuid NOT NULL,
            event_type text NOT NULL,
            schema_version smallint NOT NULL DEFAULT 1,
            payload jsonb NOT NULL,
            correlation_id text,
            occurred_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            published_at timestamptz,
            attempts integer NOT NULL DEFAULT 0,
            transport text,
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            last_error text,
            dead_at timestamptz,
            CONSTRAINT outbox_event_id_key UNIQUE (event_id),
            CONSTRAINT outbox_delivery_shape_check CHECK (
                (published_at IS NULL) = (transport IS NULL)
                AND NOT (published_at IS NOT NULL AND dead_at IS NOT NULL))
        )""",
        f"CREATE INDEX outbox_unpublished_idx ON {s}.outbox (id) WHERE published_at IS NULL",
        f"ALTER TABLE {s}.outbox ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {s}.outbox FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY migrator_all ON {s}.outbox FOR ALL TO migrator USING (true) WITH CHECK (true)",
        f"REVOKE ALL ON {s}.outbox FROM PUBLIC",
        f"REVOKE ALL ON SEQUENCE {s}.outbox_id_seq FROM PUBLIC",
        f"""CREATE FUNCTION {s}._emit(p_tenant uuid, p_type text, p_aggregate_type text, p_aggregate uuid,
                p_payload jsonb, p_correlation text, p_occurred timestamptz)
            RETURNS void {definer} AS
            $$
            BEGIN
                INSERT INTO {s}.outbox (tenant_id, aggregate_type, aggregate_id, event_type, payload,
                                        correlation_id, occurred_at, next_attempt_at)
                VALUES (p_tenant, p_aggregate_type, p_aggregate, p_type, p_payload, p_correlation,
                        p_occurred, p_occurred);
            END $$""",
        f"REVOKE ALL ON FUNCTION {s}._emit(uuid, text, text, uuid, jsonb, text, timestamptz) FROM PUBLIC",
        f"""CREATE FUNCTION {s}.relay_claim(p_limit integer, p_now timestamptz)
            RETURNS TABLE (out_id bigint, out_event_id uuid, out_tenant_id uuid, out_event_type text,
                           out_schema_version smallint, out_payload jsonb, out_correlation_id text,
                           out_occurred_at timestamptz)
            {definer} AS
            $$
            BEGIN
                IF p_limit < 1 OR p_limit > 100 THEN
                    RAISE EXCEPTION 'batch size must be 1..100' USING ERRCODE = 'HL230';
                END IF;
                -- the row locks live until the caller's transaction ends: claim, deliver and acknowledge in ONE
                -- transaction, so a crash releases the rows and the events are delivered again (at-least-once)
                RETURN QUERY
                SELECT o.id, o.event_id, o.tenant_id, o.event_type, o.schema_version, o.payload,
                       o.correlation_id, o.occurred_at
                  FROM {s}.outbox o
                 WHERE o.published_at IS NULL AND o.dead_at IS NULL AND o.next_attempt_at <= p_now
                 ORDER BY o.id LIMIT p_limit FOR UPDATE SKIP LOCKED;
            END $$""",
        f"""CREATE FUNCTION {s}.relay_ack(p_id bigint, p_transport text, p_now timestamptz)
            RETURNS boolean {definer} AS
            $$
            DECLARE n integer;
            BEGIN
                IF p_transport IS NULL OR p_transport !~ '^[a-z][a-z0-9-]{{1,30}}$' THEN
                    RAISE EXCEPTION 'transport name required' USING ERRCODE = 'HL230';
                END IF;
                UPDATE {s}.outbox SET published_at = p_now, transport = p_transport,
                       attempts = attempts + 1, last_error = NULL
                 WHERE id = p_id AND published_at IS NULL AND dead_at IS NULL;
                GET DIAGNOSTICS n = ROW_COUNT;
                RETURN n = 1;
            END $$""",
        f"""CREATE FUNCTION {s}.relay_fail(p_id bigint, p_error text, p_now timestamptz, p_max integer)
            RETURNS integer {definer} AS
            $$
            DECLARE v_attempts integer;
            BEGIN
                UPDATE {s}.outbox
                   SET attempts = attempts + 1, last_error = left(coalesce(p_error, 'unknown'), 300),
                       next_attempt_at = p_now + least(300, power(2, attempts + 1)::integer) * interval '1 second',
                       dead_at = CASE WHEN attempts + 1 >= p_max THEN p_now END
                 WHERE id = p_id AND published_at IS NULL AND dead_at IS NULL
                RETURNING attempts INTO v_attempts;
                RETURN v_attempts;
            END $$""",
        f"""CREATE FUNCTION {s}.relay_status(p_now timestamptz)
            RETURNS TABLE (out_pending bigint, out_dead bigint, out_delivered bigint,
                           out_oldest_pending_seconds numeric)
            {definer} AS
            $$
            BEGIN
                RETURN QUERY
                SELECT count(*) FILTER (WHERE published_at IS NULL AND dead_at IS NULL),
                       count(*) FILTER (WHERE dead_at IS NOT NULL),
                       count(*) FILTER (WHERE published_at IS NOT NULL),
                       extract(epoch FROM p_now - min(occurred_at)
                               FILTER (WHERE published_at IS NULL AND dead_at IS NULL))
                  FROM {s}.outbox;
            END $$""",
        # "Every committed event whose state change happened before the returned instant has been handed to the
        # transport." Two conditions: (1) no unpublished (pending OR dead) row older than the instant; (2) no
        # transaction that already held a transaction id when the caller took its FLOOR (a fresh xid the caller
        # assigned and committed in an earlier transaction) is still running: the snapshot taken now has
        # xmin >= floor only if every older writer has finished. (A PostgreSQL snapshot does not list running
        # xids above its xmax, which is why a bare snapshot check is NOT enough and the floor is needed.)
        # When a writer is still in flight the function returns NULL: the watermark does not advance (delayed,
        # never early). RESIDUAL RACE: a transaction that has begun but not yet written its first row holds no xid
        # and cannot be seen; its event would arrive after the watermark and is then applied and marked
        # ``reconciled`` by the consumer - never lost, only reported late.
        f"""CREATE FUNCTION {s}.relay_low_watermark(p_now timestamptz, p_floor text)
            RETURNS timestamptz {definer} AS
            $$
            DECLARE v_oldest timestamptz;
            BEGIN
                IF pg_snapshot_xmin(pg_current_snapshot()) < p_floor::xid8 THEN RETURN NULL; END IF;
                SELECT min(occurred_at) INTO v_oldest FROM {s}.outbox WHERE published_at IS NULL;
                RETURN least(coalesce(v_oldest, p_now), p_now);
            END $$""",
        *[f"REVOKE ALL ON FUNCTION {s}.{f} FROM PUBLIC" for f in RELAY_FUNCTIONS],
        *[f"GRANT EXECUTE ON FUNCTION {s}.{f} TO {relay_role}" for f in RELAY_FUNCTIONS],
    ]


def outbox_downgrade_statements(schema: str) -> list[str]:
    return [
        *[f"DROP FUNCTION IF EXISTS {schema}.{f}" for f in RELAY_FUNCTIONS],
        f"DROP FUNCTION IF EXISTS {schema}._emit(uuid, text, text, uuid, jsonb, text, timestamptz)",
        f"DROP TABLE IF EXISTS {schema}.outbox",
    ]
