"""Analytics data contract and restricted export (Phase 3E).

Revision ID: 0005
Revises: 0004

1. The occurrence event payload gains two ADDITIVE, backward-compatible fields the Analytics projection needs and could
   otherwise only guess from the user's CURRENT schedule: ``schedule_version_id`` (the immutable version the occurrence was
   generated under) and ``timezone`` (that version's IANA zone, used to derive the local completion hour). Existing consumers
   (Challenge) ignore unknown fields; events written before this migration lack them and the Analytics consumer treats such
   events as "needs rebuild from the authoritative snapshot" rather than inventing values.
2. ``activity.schedule.version_created`` gains an additive ``user_id`` (the other lifecycle events already carry it); without it a
   consumer cannot attribute a version to its owner. The two emitting functions are patched in place (asserted, reversible).
3. A narrow, read-only EXPORT contract for rebuilding the Analytics projection without cross-schema table access. The functions
   are executable only by ``svc_analytics_operator`` (a login role with no table privileges, used by the operator CLI): they return
   closed occurrences, immutable schedule versions and habit metadata in the same shape as the events, including each
   occurrence's ``state_version``, so a rebuild applies through the same versioned, idempotent projector as live events.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

D = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, activity, pg_temp"
EXPORTS = (
    "export_scopes()",
    "export_habits(uuid, uuid)",
    "export_history(uuid, uuid, uuid)",
)

PATCHES = (
    (
        "create_habit",
        "jsonb_build_object('habit_id', v_habit, 'schedule_version_id', v_version,",
        "jsonb_build_object('habit_id', v_habit, 'user_id', activity.ctx_user(), 'schedule_version_id', v_version,",
    ),
    (
        "add_schedule_version",
        "jsonb_build_object('habit_id', h.id, 'schedule_version_id', v_new,",
        "jsonb_build_object('habit_id', h.id, 'user_id', h.user_id, 'schedule_version_id', v_new,",
    ),
)


def _patch(reverse: bool) -> None:
    conn = op.get_bind()
    for name, old, new in PATCHES:
        old, new = (new, old) if reverse else (old, new)
        definition = conn.execute(
            sa.text("SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'activity' AND p.proname = :n"),
            {"n": name},
        ).scalar_one()
        if old not in definition:
            assert new in definition, f"{name} changed unexpectedly"
            continue  # already in the target shape (idempotent)
        op.execute(sa.text(definition.replace(old, new, 1)))


STATEMENTS = [
    r"""CREATE OR REPLACE FUNCTION activity._occurrence_payload(o activity.occurrences, p_cause text, p_previous text)
        RETURNS jsonb LANGUAGE sql STABLE AS
        $$ SELECT jsonb_build_object('occurrence_id', o.id, 'habit_id', o.habit_id,
               'user_id', o.user_id, 'local_date', o.local_date, 'status', o.status,
               'previous_status', p_previous, 'progress_value', o.progress_value,
               'target_value', o.target_value, 'state_version', o.state_version,
               'completed_at', o.completed_at, 'closes_at', o.closes_at, 'late', o.late,
               'cause', p_cause, 'schedule_version_id', o.schedule_version_id,
               'timezone', (SELECT v.timezone FROM activity.habit_schedule_versions v
                             WHERE v.id = o.schedule_version_id)) $$""",
    f"""CREATE FUNCTION activity.export_scopes()
        RETURNS TABLE (out_tenant_id uuid, out_user_id uuid) {D} AS
        $$ BEGIN
            RETURN QUERY SELECT DISTINCT h.tenant_id, h.user_id FROM activity.habits h
                          ORDER BY h.tenant_id, h.user_id;
        END $$""",
    f"""CREATE FUNCTION activity.export_habits(p_tenant uuid, p_user uuid)
        RETURNS TABLE (out_habit_id uuid, out_status text, out_unit text, out_target_value numeric) {D} AS
        $$ BEGIN
            RETURN QUERY SELECT h.id, h.status, h.unit, h.target_value FROM activity.habits h
                          WHERE h.tenant_id = p_tenant AND h.user_id = p_user ORDER BY h.created_at, h.id;
        END $$""",
    f"""CREATE FUNCTION activity.export_history(p_tenant uuid, p_user uuid, p_habit uuid)
        RETURNS jsonb {D} AS
        $$
        BEGIN
            RETURN jsonb_build_object(
              'versions', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'schedule_version_id', v.id, 'version_number', v.version_number, 'frequency', v.frequency,
                    'weekdays', v.weekdays, 'window_start', v.window_start, 'window_end', v.window_end,
                    'timezone', v.timezone, 'effective_from', v.effective_from,
                    'effective_from_utc', v.effective_from_utc, 'superseded', v.superseded_at IS NOT NULL)
                    ORDER BY v.version_number)
                  FROM activity.habit_schedule_versions v
                 WHERE v.habit_id = p_habit AND v.tenant_id = p_tenant AND v.user_id = p_user), '[]'::jsonb),
              'occurrences', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'occurrence_id', o.id, 'local_date', o.local_date, 'status', o.status,
                    'state_version', o.state_version, 'completed_at', o.completed_at, 'late', o.late,
                    'schedule_version_id', o.schedule_version_id, 'closes_at', o.closes_at,
                    'status_changed_at', o.status_changed_at,
                    'timezone', (SELECT v.timezone FROM activity.habit_schedule_versions v
                                  WHERE v.id = o.schedule_version_id))
                    ORDER BY o.local_date)
                  FROM activity.occurrences o
                 WHERE o.habit_id = p_habit AND o.tenant_id = p_tenant AND o.user_id = p_user
                   AND o.status IN ('DONE', 'MISSED')), '[]'::jsonb));
        END $$""",
    *[f"REVOKE ALL ON FUNCTION activity.{f} FROM PUBLIC" for f in EXPORTS],
    *[f"GRANT EXECUTE ON FUNCTION activity.{f} TO svc_analytics_operator" for f in EXPORTS],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))
    _patch(reverse=False)


def downgrade() -> None:
    _patch(reverse=True)
    for f in EXPORTS:
        op.execute(sa.text(f"DROP FUNCTION activity.{f}"))
    op.execute(
        sa.text(
            """CREATE OR REPLACE FUNCTION activity._occurrence_payload(o activity.occurrences, p_cause text, p_previous text)
        RETURNS jsonb LANGUAGE sql IMMUTABLE AS
        $$ SELECT jsonb_build_object('occurrence_id', o.id, 'habit_id', o.habit_id,
               'user_id', o.user_id, 'local_date', o.local_date, 'status', o.status,
               'previous_status', p_previous, 'progress_value', o.progress_value,
               'target_value', o.target_value, 'state_version', o.state_version,
               'completed_at', o.completed_at, 'closes_at', o.closes_at, 'late', o.late,
               'cause', p_cause) $$"""
        )
    )
