"""Outbox relay access path and least-privilege maintenance (Phase 3C).

Revision ID: 0003
Revises: 0002

1. Maintenance functions (``materialize_occurrences``, ``list_materialization_targets``,
   ``close_overdue``) operate across ALL tenants, so they are no longer executable by the API role
   ``svc_activity``; only ``svc_scheduler`` (a login role used by the maintenance job, never by the API)
   may run them. This closes a cross-tenant write path that existed if the API role were abused.
2. The outbox relay gets its own role ``svc_relay`` with EXECUTE on four narrow functions and NO table
   privileges. ``published_at`` means "handed to the configured transport"; ``transport`` records which
   one ('local-inbox' for the local relay), so a local delivery is never mistaken for an AWS publication.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SEC_DEFINER = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, activity, pg_temp"

MAINTENANCE = (
    "materialize_occurrences(uuid, jsonb)",
    "list_materialization_targets(timestamptz)",
    "close_overdue(timestamptz, text)",
)
RELAY = (
    "relay_claim(integer, timestamptz)",
    "relay_ack(bigint, text, timestamptz)",
    "relay_fail(bigint, text, timestamptz, integer)",
    "relay_status(timestamptz)",
)

STATEMENTS = [
    "ALTER TABLE activity.outbox ADD COLUMN transport text, "
    "ADD COLUMN next_attempt_at timestamptz NOT NULL DEFAULT now(), "
    "ADD COLUMN last_error text, ADD COLUMN dead_at timestamptz",
    "ALTER TABLE activity.outbox ADD CONSTRAINT outbox_delivery_shape_check CHECK "
    "((published_at IS NULL) = (transport IS NULL) AND NOT (published_at IS NOT NULL AND dead_at IS NOT NULL))",
    f"""CREATE FUNCTION activity.relay_claim(p_limit integer, p_now timestamptz)
        RETURNS TABLE (out_id bigint, out_event_id uuid, out_tenant_id uuid, out_event_type text,
                       out_schema_version smallint, out_payload jsonb, out_correlation_id text,
                       out_occurred_at timestamptz)
        {SEC_DEFINER} AS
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
              FROM activity.outbox o
             WHERE o.published_at IS NULL AND o.dead_at IS NULL AND o.next_attempt_at <= p_now
             ORDER BY o.id LIMIT p_limit FOR UPDATE SKIP LOCKED;
        END $$""",
    f"""CREATE FUNCTION activity.relay_ack(p_id bigint, p_transport text, p_now timestamptz)
        RETURNS boolean {SEC_DEFINER} AS
        $$
        DECLARE n integer;
        BEGIN
            IF p_transport IS NULL OR p_transport !~ '^[a-z][a-z0-9-]{{1,30}}$' THEN
                RAISE EXCEPTION 'transport name required' USING ERRCODE = 'HL230';
            END IF;
            UPDATE activity.outbox SET published_at = p_now, transport = p_transport,
                   attempts = attempts + 1, last_error = NULL
             WHERE id = p_id AND published_at IS NULL AND dead_at IS NULL;
            GET DIAGNOSTICS n = ROW_COUNT;
            RETURN n = 1;
        END $$""",
    f"""CREATE FUNCTION activity.relay_fail(p_id bigint, p_error text, p_now timestamptz, p_max integer)
        RETURNS integer {SEC_DEFINER} AS
        $$
        DECLARE v_attempts integer;
        BEGIN
            UPDATE activity.outbox
               SET attempts = attempts + 1, last_error = left(coalesce(p_error, 'unknown'), 300),
                   next_attempt_at = p_now + least(300, power(2, attempts + 1)::integer) * interval '1 second',
                   dead_at = CASE WHEN attempts + 1 >= p_max THEN p_now END
             WHERE id = p_id AND published_at IS NULL AND dead_at IS NULL
            RETURNING attempts INTO v_attempts;
            RETURN v_attempts;
        END $$""",
    f"""CREATE FUNCTION activity.relay_status(p_now timestamptz)
        RETURNS TABLE (out_pending bigint, out_dead bigint, out_delivered bigint, out_oldest_pending_seconds numeric)
        {SEC_DEFINER} AS
        $$
        BEGIN
            RETURN QUERY
            SELECT count(*) FILTER (WHERE published_at IS NULL AND dead_at IS NULL),
                   count(*) FILTER (WHERE dead_at IS NOT NULL),
                   count(*) FILTER (WHERE published_at IS NOT NULL),
                   extract(epoch FROM p_now - min(occurred_at) FILTER (WHERE published_at IS NULL AND dead_at IS NULL))
              FROM activity.outbox;
        END $$""",
    *[f"REVOKE ALL ON FUNCTION activity.{f} FROM PUBLIC" for f in RELAY],
    *[f"GRANT EXECUTE ON FUNCTION activity.{f} TO svc_relay" for f in RELAY],
    # maintenance: from the API role to the scheduler role
    *[f"REVOKE ALL ON FUNCTION activity.{f} FROM svc_activity" for f in MAINTENANCE],
    *[f"GRANT EXECUTE ON FUNCTION activity.{f} TO svc_scheduler" for f in MAINTENANCE],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    for f in MAINTENANCE:
        op.execute(sa.text(f"REVOKE ALL ON FUNCTION activity.{f} FROM svc_scheduler"))
        op.execute(sa.text(f"GRANT EXECUTE ON FUNCTION activity.{f} TO svc_activity"))
    for f in RELAY:
        op.execute(sa.text(f"DROP FUNCTION activity.{f}"))
    op.execute(sa.text("ALTER TABLE activity.outbox DROP CONSTRAINT outbox_delivery_shape_check"))
    op.execute(
        sa.text(
            "ALTER TABLE activity.outbox DROP COLUMN transport, DROP COLUMN next_attempt_at, "
            "DROP COLUMN last_error, DROP COLUMN dead_at"
        )
    )
