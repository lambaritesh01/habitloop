"""Trusted integration logging path and the delivery watermark (Phase 3D).

Revision ID: 0004
Revises: 0003

1. ``apply_integration_log`` is the trusted INTERNAL contract the Integration worker uses to record an activity
   log for a user WITHOUT that user's JWT. It is not an HTTP endpoint. It is executable only by the dedicated
   role ``svc_integration_worker`` (never by the API role, PUBLIC or the relay). The tenant/user/habit identity
   comes from the Integration worker's trusted raw-event record (which was bound to a server-side connection at
   ingestion); the function sets the transaction-local context and delegates to ``log_activity``, so every
   approved rule is enforced by the same code as for manual logs:
   * the EVENT time selects the occurrence by local date;
   * the trusted ORIGINAL ingestion time (``p_ingested_at``, not the worker's execution time) decides the
     auto-close and the 24-hour correction deadline;
   * idempotency is unique per (tenant, user, source='INTEGRATION', key), so a replay never adds a second log
     or a second state-transition event, which also makes a crash after this commit but before Integration
     records its outcome safe to repeat.
2. ``relay_low_watermark`` lets the relay report how far Activity event delivery has progressed (see
   ``habitloop_common.outbox_sql``); Challenge uses it instead of a fixed delay to decide when a participation
   can be finalised.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SEC_DEFINER = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, activity, pg_temp"
APPLY = (
    "apply_integration_log(uuid, uuid, uuid, timestamptz, numeric, text, text, text, timestamptz, text)"
)

STATEMENTS = [
    f"""CREATE FUNCTION activity.apply_integration_log(p_tenant uuid, p_user uuid, p_habit uuid,
        p_event_time timestamptz, p_value numeric, p_idempotency_key text, p_fingerprint text,
        p_external_ref text, p_ingested_at timestamptz, p_correlation text)
        RETURNS TABLE (out_log_id uuid, out_duplicate boolean, out_occurrence_id uuid,
            out_status text, out_progress numeric, out_state_version integer,
            out_transition text, out_late boolean)
        {SEC_DEFINER} AS
        $$
        DECLARE v_prev_t text := current_setting('app.tenant_id', true);
                v_prev_u text := current_setting('app.user_id', true);
        BEGIN
            IF p_tenant IS NULL OR p_user IS NULL OR p_habit IS NULL THEN
                RAISE EXCEPTION 'tenant, user and habit are required' USING ERRCODE = 'HL200';
            END IF;
            PERFORM set_config('app.tenant_id', p_tenant::text, true);
            PERFORM set_config('app.user_id', p_user::text, true);
            RETURN QUERY SELECT * FROM activity.log_activity(p_habit, p_event_time, p_value, 'INTEGRATION',
                p_idempotency_key, p_fingerprint, NULL, p_external_ref, p_ingested_at, p_correlation);
            PERFORM set_config('app.tenant_id', coalesce(v_prev_t, ''), true);
            PERFORM set_config('app.user_id', coalesce(v_prev_u, ''), true);
        END $$""",
    f"REVOKE ALL ON FUNCTION activity.{APPLY} FROM PUBLIC",
    f"GRANT EXECUTE ON FUNCTION activity.{APPLY} TO svc_integration_worker",
    f"""CREATE FUNCTION activity.relay_low_watermark(p_now timestamptz, p_floor text)
        RETURNS timestamptz {SEC_DEFINER} AS
        $$
        DECLARE v_oldest timestamptz;
        BEGIN
            -- see habitloop_common.outbox_sql: nothing older unpublished AND no writer older than the floor in flight
            IF pg_snapshot_xmin(pg_current_snapshot()) < p_floor::xid8 THEN RETURN NULL; END IF;
            SELECT min(occurred_at) INTO v_oldest FROM activity.outbox WHERE published_at IS NULL;
            RETURN least(coalesce(v_oldest, p_now), p_now);
        END $$""",
    "REVOKE ALL ON FUNCTION activity.relay_low_watermark(timestamptz, text) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION activity.relay_low_watermark(timestamptz, text) TO svc_relay",
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    op.execute(sa.text("DROP FUNCTION IF EXISTS activity.relay_low_watermark(timestamptz, text)"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS activity.relay_low_watermark(timestamptz)"))  # pre-release signature
    op.execute(sa.text(f"DROP FUNCTION activity.{APPLY}"))
