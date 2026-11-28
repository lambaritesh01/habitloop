"""Conditional and idempotent schedule change (Phase 3F).

Revision ID: 0006
Revises: 0005

The Recommendation Service applies an accepted proposal through the Activity API. A pre-check in another service cannot
stop a concurrent manual edit, so the AUTHORITATIVE check lives here, inside the same transaction that holds the habit
row lock:

* ``p_expected_version``: the version number the caller based its decision on. It must equal the highest LIVE
  (non-superseded) version number, pending ones included. A newer manual edit, or a pending change, raises HL223.
* ``p_operation``: a caller-chosen idempotency identifier stored on the created version
  (``applied_operation_id``, unique per habit). A repeat returns the version it created and creates nothing; the same
  identifier with a different schedule raises HL224. The replay check runs first, so a successfully applied operation is
  still reported as applied after later edits or an archive.
* ``p_source``: ``USER`` (default) or ``RECOMMENDATION`` (stored in the existing ``created_by_source`` column).

The three new parameters are optional (defaults NULL/NULL/USER), so existing callers are unchanged. Versions stay
immutable: the new column is written only on INSERT. The previous function is replaced (same name, extended signature).
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

SEC = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, activity, pg_temp"
OLD_SIG = (
    "add_schedule_version(uuid, text, smallint[], time, time, text, date, timestamptz, jsonb, text, timestamptz)"
)
NEW_SIG = (
    "add_schedule_version(uuid, text, smallint[], time, time, text, date, timestamptz, jsonb, text, timestamptz,"
    " integer, uuid, text)"
)

COMMON_TAIL = r"""
            -- later edits before the boundary replace earlier pending ones (latest wins); the replaced
            -- versions stay in the history, marked superseded
            SELECT coalesce(array_agg(id), ARRAY[]::uuid[]) INTO v_super
              FROM activity.habit_schedule_versions
             WHERE habit_id = p_habit AND superseded_at IS NULL AND effective_from_utc > p_now;
            UPDATE activity.habit_schedule_versions SET superseded_at = p_now, superseded_by = v_new
             WHERE id = ANY (v_super);
            DELETE FROM activity.occurrences o WHERE o.habit_id = p_habit AND o.status = 'OPEN'
               AND o.closes_at > p_effective_from_utc
               AND NOT EXISTS (SELECT 1 FROM activity.activity_logs l WHERE l.occurrence_id = o.id);
            GET DIAGNOSTICS v_removed = ROW_COUNT;
            SELECT coalesce(max(version_number), 0) + 1 INTO v_number
              FROM activity.habit_schedule_versions WHERE habit_id = p_habit;
"""

EVENT = r"""
            PERFORM activity._emit(h.tenant_id, 'activity.schedule.version_created', 'habit', h.id,
                jsonb_build_object('habit_id', h.id, 'user_id', h.user_id, 'schedule_version_id', v_new,
                    'version_number', v_number, 'frequency', p_frequency, 'weekdays', p_weekdays,
                    'window_start', p_ws, 'window_end', p_we, 'timezone', p_tz,
                    'effective_from', p_effective_from, 'effective_from_utc', p_effective_from_utc,
                    'superseded_version_ids', to_jsonb(v_super)), p_correlation, p_now);
"""

NEW_FUNCTION = (
    r"""CREATE FUNCTION activity.add_schedule_version(p_habit uuid, p_frequency text,
        p_weekdays smallint[], p_ws time, p_we time, p_tz text, p_effective_from date,
        p_effective_from_utc timestamptz, p_occurrences jsonb, p_correlation text, p_now timestamptz,
        p_expected_version integer DEFAULT NULL, p_operation uuid DEFAULT NULL,
        p_source text DEFAULT 'USER')
        RETURNS TABLE (out_version_id uuid, out_superseded integer, out_removed integer, out_replayed boolean)
        """
    + SEC
    + r""" AS
        $$
        DECLARE h activity.habits%ROWTYPE; cur activity.habit_schedule_versions%ROWTYPE;
                prev activity.habit_schedule_versions%ROWTYPE;
                v_new uuid := gen_random_uuid(); v_number integer; v_super uuid[]; v_removed integer;
                v_pending boolean; v_latest integer;
        BEGIN
            PERFORM activity.require_ctx();
            -- the habit row lock serialises concurrent edits, replays and occurrence generation
            SELECT * INTO h FROM activity.habits
             WHERE id = p_habit AND tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'habit not found' USING ERRCODE = 'HL204'; END IF;
            IF p_operation IS NOT NULL THEN
                SELECT * INTO prev FROM activity.habit_schedule_versions
                 WHERE habit_id = p_habit AND applied_operation_id = p_operation;
                IF FOUND THEN
                    IF (prev.frequency, prev.weekdays, prev.window_start, prev.window_end, prev.timezone)
                       IS DISTINCT FROM (p_frequency, p_weekdays, p_ws, p_we, p_tz) THEN
                        RAISE EXCEPTION 'operation id already used for a different schedule' USING ERRCODE = 'HL224';
                    END IF;
                    RETURN QUERY SELECT prev.id, 0, 0, true;
                    RETURN;
                END IF;
            END IF;
            IF h.status <> 'ACTIVE' THEN RAISE EXCEPTION 'habit is archived' USING ERRCODE = 'HL205'; END IF;
            SELECT * INTO cur FROM activity.habit_schedule_versions
             WHERE habit_id = p_habit AND superseded_at IS NULL AND effective_from_utc <= p_now
             ORDER BY effective_from_utc DESC LIMIT 1;
            IF NOT FOUND THEN RAISE EXCEPTION 'no schedule version in force' USING ERRCODE = 'HL219'; END IF;
            IF p_expected_version IS NOT NULL THEN
                SELECT max(version_number) INTO v_latest FROM activity.habit_schedule_versions
                 WHERE habit_id = p_habit AND superseded_at IS NULL;
                IF v_latest IS DISTINCT FROM p_expected_version THEN
                    RAISE EXCEPTION 'the schedule changed since the expected version' USING ERRCODE = 'HL223';
                END IF;
            END IF;
            IF p_effective_from_utc <= p_now OR p_effective_from_utc <= cur.effective_from_utc THEN
                RAISE EXCEPTION 'a schedule change must take effect in the future' USING ERRCODE = 'HL211';
            END IF;
            SELECT EXISTS (SELECT 1 FROM activity.habit_schedule_versions
                           WHERE habit_id = p_habit AND superseded_at IS NULL
                             AND effective_from_utc > p_now) INTO v_pending;
            IF NOT v_pending AND cur.frequency = p_frequency AND cur.weekdays = p_weekdays
               AND cur.window_start = p_ws AND cur.window_end = p_we AND cur.timezone = p_tz THEN
                RAISE EXCEPTION 'schedule is unchanged' USING ERRCODE = 'HL220';
            END IF;"""
    + COMMON_TAIL
    + r"""            INSERT INTO activity.habit_schedule_versions (id, tenant_id, user_id, habit_id,
                version_number, frequency, weekdays, window_start, window_end, timezone,
                effective_from, effective_from_utc, created_at, created_by_source, applied_operation_id)
            VALUES (v_new, h.tenant_id, h.user_id, p_habit, v_number, p_frequency, p_weekdays,
                    p_ws, p_we, p_tz, p_effective_from, p_effective_from_utc, p_now,
                    coalesce(p_source, 'USER'), p_operation);
            PERFORM activity._insert_occurrences(v_new, p_occurrences);"""
    + EVENT
    + r"""            RETURN QUERY SELECT v_new, cardinality(v_super), v_removed, false;
        END $$"""
)

OLD_FUNCTION = (
    r"""CREATE FUNCTION activity.add_schedule_version(p_habit uuid, p_frequency text,
        p_weekdays smallint[], p_ws time, p_we time, p_tz text, p_effective_from date,
        p_effective_from_utc timestamptz, p_occurrences jsonb, p_correlation text, p_now timestamptz)
        RETURNS TABLE (out_version_id uuid, out_superseded integer, out_removed integer)
        """
    + SEC
    + r""" AS
        $$
        DECLARE h activity.habits%ROWTYPE; cur activity.habit_schedule_versions%ROWTYPE;
                v_new uuid := gen_random_uuid(); v_number integer; v_super uuid[]; v_removed integer;
                v_pending boolean;
        BEGIN
            PERFORM activity.require_ctx();
            SELECT * INTO h FROM activity.habits
             WHERE id = p_habit AND tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'habit not found' USING ERRCODE = 'HL204'; END IF;
            IF h.status <> 'ACTIVE' THEN RAISE EXCEPTION 'habit is archived' USING ERRCODE = 'HL205'; END IF;
            SELECT * INTO cur FROM activity.habit_schedule_versions
             WHERE habit_id = p_habit AND superseded_at IS NULL AND effective_from_utc <= p_now
             ORDER BY effective_from_utc DESC LIMIT 1;
            IF NOT FOUND THEN RAISE EXCEPTION 'no schedule version in force' USING ERRCODE = 'HL219'; END IF;
            IF p_effective_from_utc <= p_now OR p_effective_from_utc <= cur.effective_from_utc THEN
                RAISE EXCEPTION 'a schedule change must take effect in the future' USING ERRCODE = 'HL211';
            END IF;
            SELECT EXISTS (SELECT 1 FROM activity.habit_schedule_versions
                           WHERE habit_id = p_habit AND superseded_at IS NULL
                             AND effective_from_utc > p_now) INTO v_pending;
            IF NOT v_pending AND cur.frequency = p_frequency AND cur.weekdays = p_weekdays
               AND cur.window_start = p_ws AND cur.window_end = p_we AND cur.timezone = p_tz THEN
                RAISE EXCEPTION 'schedule is unchanged' USING ERRCODE = 'HL220';
            END IF;"""
    + COMMON_TAIL
    + r"""            INSERT INTO activity.habit_schedule_versions (id, tenant_id, user_id, habit_id,
                version_number, frequency, weekdays, window_start, window_end, timezone,
                effective_from, effective_from_utc, created_at)
            VALUES (v_new, h.tenant_id, h.user_id, p_habit, v_number, p_frequency, p_weekdays,
                    p_ws, p_we, p_tz, p_effective_from, p_effective_from_utc, p_now);
            PERFORM activity._insert_occurrences(v_new, p_occurrences);"""
    + EVENT
    + r"""            RETURN QUERY SELECT v_new, cardinality(v_super), v_removed;
        END $$"""
)


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE activity.habit_schedule_versions ADD COLUMN applied_operation_id uuid"))
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX versions_operation_key ON activity.habit_schedule_versions "
            "(habit_id, applied_operation_id) WHERE applied_operation_id IS NOT NULL"
        )
    )
    op.execute(sa.text(f"DROP FUNCTION activity.{OLD_SIG}"))
    op.execute(sa.text(NEW_FUNCTION))
    op.execute(sa.text(f"REVOKE ALL ON FUNCTION activity.{NEW_SIG} FROM PUBLIC"))
    op.execute(sa.text(f"GRANT EXECUTE ON FUNCTION activity.{NEW_SIG} TO svc_activity"))


def downgrade() -> None:
    op.execute(sa.text(f"DROP FUNCTION activity.{NEW_SIG}"))
    op.execute(sa.text(OLD_FUNCTION))
    op.execute(sa.text(f"REVOKE ALL ON FUNCTION activity.{OLD_SIG} FROM PUBLIC"))
    op.execute(sa.text(f"GRANT EXECUTE ON FUNCTION activity.{OLD_SIG} TO svc_activity"))
    op.execute(sa.text("DROP INDEX activity.versions_operation_key"))
    op.execute(sa.text("ALTER TABLE activity.habit_schedule_versions DROP COLUMN applied_operation_id"))
