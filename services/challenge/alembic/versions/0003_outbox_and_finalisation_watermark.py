"""Challenge lifecycle outbox and watermark-based finalisation (Phase 3D).

Revision ID: 0003
Revises: 0002

1. Finalisation no longer waits a fixed 15 minutes. ``source_watermarks`` stores the delivery watermark reported by
   the Activity relay (``activity.relay_low_watermark``): the instant before which every committed Activity event
   has been handed to the transport, computed exactly (nothing older unpublished AND no transaction in flight).
   ``finalize_participations`` closes a participation only when its freeze instant is BEFORE that watermark, no
   event for its habit is still queued and no dead-lettered event inside its window awaits operator action. An
   eligible event that still arrives afterwards (e.g. replayed from a dead letter) is applied and marks the
   participation ``reconciled_at``: eligibility is judged on the state-change time, never on delivery time.
2. ``apply_activity_event`` is tightened: a completion counts only when BOTH the completion time reported by the
   device AND the trusted state-change time are at or after the participation start. The 2-minute future-skew
   tolerance of activity logs can otherwise let an activity submitted just before joining claim a later time.
3. A transactional outbox with lifecycle events written by triggers (so every code path - API functions and the
   event worker - emits consistently inside the same transaction): ``challenge.challenge.created|cancelled`` and
   ``challenge.participation.joined|left|progressed|completed|finalised``. Payloads carry opaque identifiers and
   state only (no alias, e-mail, token or free text). ``entity_version`` increases on every update of the row.
"""

import sqlalchemy as sa
from alembic import op
from habitloop_common.outbox_sql import outbox_downgrade_statements, outbox_statements

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

D = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, challenge, pg_temp"

COUNT_OLD = "v_counted := v_status = 'DONE' AND v_completed >= pr.joined_at;"
COUNT_NEW = (
    "v_counted := v_status = 'DONE' AND v_completed >= pr.joined_at AND v_occurred >= pr.joined_at;"
)
CTX_OLD = "d := ib.envelope->'data'; v_type := ib.envelope->>'type';"
CTX_NEW = (
    "d := ib.envelope->'data'; v_type := ib.envelope->>'type';\n"
    "            -- trigger-written lifecycle events inherit the business time and the upstream correlation id\n"
    "            PERFORM set_config('app.now', p_now::text, true);\n"
    "            PERFORM set_config('app.correlation_id', coalesce(ib.envelope->>'correlation_id', ''), true);"
)

STATEMENTS = [
    "ALTER TABLE challenge.challenges ADD COLUMN entity_version integer NOT NULL DEFAULT 1",
    "ALTER TABLE challenge.participations ADD COLUMN entity_version integer NOT NULL DEFAULT 1",
    # ---- delivery watermark ------------------------------------------------------------------------
    """CREATE TABLE challenge.source_watermarks (
        source text PRIMARY KEY CHECK (source IN ('activity')),
        watermark timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )""",
    "ALTER TABLE challenge.source_watermarks ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE challenge.source_watermarks FORCE ROW LEVEL SECURITY",
    "CREATE POLICY migrator_all ON challenge.source_watermarks FOR ALL TO migrator USING (true) WITH CHECK (true)",
    "REVOKE ALL ON challenge.source_watermarks FROM PUBLIC",
    f"""CREATE FUNCTION challenge.record_watermark(p_source text, p_watermark timestamptz, p_now timestamptz)
        RETURNS timestamptz {D} AS
        $$
        DECLARE v timestamptz;
        BEGIN
            IF p_source IS NULL OR p_watermark IS NULL THEN
                RAISE EXCEPTION 'source and watermark are required' USING ERRCODE = 'HL334';
            END IF;
            INSERT INTO challenge.source_watermarks (source, watermark, updated_at)
            VALUES (p_source, p_watermark, p_now)
            ON CONFLICT (source) DO UPDATE
               SET watermark = greatest(challenge.source_watermarks.watermark, EXCLUDED.watermark),
                   updated_at = EXCLUDED.updated_at
            RETURNING watermark INTO v;
            RETURN v;
        END $$""",
    "REVOKE ALL ON FUNCTION challenge.record_watermark(text, timestamptz, timestamptz) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION challenge.record_watermark(text, timestamptz, timestamptz) TO svc_relay",
    "REVOKE ALL ON FUNCTION challenge.finalize_participations(timestamptz, integer) FROM svc_challenge_worker",
    "DROP FUNCTION challenge.finalize_participations(timestamptz, integer)",
    f"""CREATE FUNCTION challenge.finalize_participations(p_now timestamptz)
        RETURNS integer {D} AS
        $$
        DECLARE n integer;
        BEGIN
            UPDATE challenge.participations p SET finalized_at = p_now
             WHERE p.finalized_at IS NULL AND p.status IN ('ACTIVE', 'COMPLETED')
               -- every committed Activity event older than the watermark has been delivered
               AND p.freeze_at < (SELECT w.watermark FROM challenge.source_watermarks w WHERE w.source = 'activity')
               -- ... and applied (nothing queued for this participant's habit)
               AND NOT EXISTS (SELECT 1 FROM challenge.inbox i WHERE i.status = 'PENDING'
                                AND i.tenant_id = p.tenant_id AND i.user_id = p.user_id AND i.habit_id = p.habit_id)
               -- ... and no dead-lettered event inside the window is waiting for an operator
               AND NOT EXISTS (SELECT 1 FROM challenge.inbox i WHERE i.status = 'DEAD'
                                AND i.tenant_id = p.tenant_id AND i.user_id = p.user_id AND i.habit_id = p.habit_id
                                AND (i.envelope->>'occurred_at')::timestamptz <= p.freeze_at);
            GET DIAGNOSTICS n = ROW_COUNT;
            RETURN n;
        END $$""",
    "REVOKE ALL ON FUNCTION challenge.finalize_participations(timestamptz) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION challenge.finalize_participations(timestamptz) TO svc_challenge_worker",
    # ---- outbox + lifecycle triggers -----------------------------------------------------------------
    *outbox_statements("challenge"),
    r"""CREATE FUNCTION challenge._correlation(p_default uuid) RETURNS text LANGUAGE sql STABLE AS
        $$ SELECT coalesce(NULLIF(current_setting('app.correlation_id', true), ''), 'challenge:' || p_default::text) $$""",
    r"""CREATE FUNCTION challenge._event_now() RETURNS timestamptz LANGUAGE sql STABLE AS
        $$ SELECT coalesce(NULLIF(current_setting('app.now', true), '')::timestamptz, now()) $$""",
    r"""CREATE FUNCTION challenge._bump_version() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN NEW.entity_version := OLD.entity_version + 1; RETURN NEW; END $$""",
    "CREATE TRIGGER challenges_version BEFORE UPDATE ON challenge.challenges "
    "FOR EACH ROW EXECUTE FUNCTION challenge._bump_version()",
    "CREATE TRIGGER participations_version BEFORE UPDATE ON challenge.participations "
    "FOR EACH ROW EXECUTE FUNCTION challenge._bump_version()",
    f"""CREATE FUNCTION challenge.challenges_emit() RETURNS trigger {D} AS
        $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                PERFORM challenge._emit(NEW.owner_tenant_id, 'challenge.challenge.created', 'challenge', NEW.id,
                    jsonb_build_object('challenge_id', NEW.id, 'owner_tenant_id', NEW.owner_tenant_id,
                        'visibility', NEW.visibility, 'target_value', NEW.target_value,
                        'starts_on', NEW.starts_on, 'ends_on', NEW.ends_on, 'community_id', NEW.community_id,
                        'entity_version', NEW.entity_version),
                    challenge._correlation(NEW.id), NEW.created_at);
            ELSIF OLD.status <> 'CANCELLED' AND NEW.status = 'CANCELLED' THEN
                PERFORM challenge._emit(NEW.owner_tenant_id, 'challenge.challenge.cancelled', 'challenge', NEW.id,
                    jsonb_build_object('challenge_id', NEW.id, 'owner_tenant_id', NEW.owner_tenant_id,
                        'cancelled_at', NEW.cancelled_at, 'entity_version', NEW.entity_version),
                    challenge._correlation(NEW.id), NEW.cancelled_at);
            END IF;
            RETURN NULL;
        END $$""",
    "CREATE TRIGGER challenges_emit AFTER INSERT OR UPDATE ON challenge.challenges "
    "FOR EACH ROW EXECUTE FUNCTION challenge.challenges_emit()",
    f"""CREATE FUNCTION challenge._participation_payload(p challenge.participations) RETURNS jsonb {D} AS
        $$
        DECLARE c challenge.challenges%ROWTYPE;
        BEGIN
            SELECT * INTO c FROM challenge.challenges WHERE id = p.challenge_id;
            RETURN jsonb_build_object('participation_id', p.id, 'challenge_id', p.challenge_id,
                'owner_tenant_id', c.owner_tenant_id, 'tenant_id', p.tenant_id, 'user_id', p.user_id,
                'habit_id', p.habit_id, 'visibility', c.visibility, 'target_value', c.target_value,
                'status', p.status, 'progress', p.progress, 'joined_at', p.joined_at,
                'completed_at', p.completed_at, 'finalized_at', p.finalized_at,
                'reconciled', p.reconciled_at IS NOT NULL, 'entity_version', p.entity_version);
        END $$""",
    f"""CREATE FUNCTION challenge.participations_emit() RETURNS trigger {D} AS
        $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                PERFORM challenge._emit(NEW.tenant_id, 'challenge.participation.joined', 'participation', NEW.id,
                    challenge._participation_payload(NEW), challenge._correlation(NEW.id), NEW.joined_at);
                RETURN NULL;
            END IF;
            IF OLD.status <> 'LEFT' AND NEW.status = 'LEFT' THEN
                PERFORM challenge._emit(NEW.tenant_id, 'challenge.participation.left', 'participation', NEW.id,
                    challenge._participation_payload(NEW), challenge._correlation(NEW.id), NEW.left_at);
            END IF;
            IF NEW.progress IS DISTINCT FROM OLD.progress THEN
                PERFORM challenge._emit(NEW.tenant_id, 'challenge.participation.progressed', 'participation', NEW.id,
                    challenge._participation_payload(NEW), challenge._correlation(NEW.id), challenge._event_now());
            END IF;
            IF OLD.status = 'ACTIVE' AND NEW.status = 'COMPLETED' THEN
                PERFORM challenge._emit(NEW.tenant_id, 'challenge.participation.completed', 'participation', NEW.id,
                    challenge._participation_payload(NEW), challenge._correlation(NEW.id), NEW.completed_at);
            END IF;
            IF OLD.finalized_at IS NULL AND NEW.finalized_at IS NOT NULL THEN
                PERFORM challenge._emit(NEW.tenant_id, 'challenge.participation.finalised', 'participation', NEW.id,
                    challenge._participation_payload(NEW), challenge._correlation(NEW.id), NEW.finalized_at);
            END IF;
            RETURN NULL;
        END $$""",
    "CREATE TRIGGER participations_emit AFTER INSERT OR UPDATE ON challenge.participations "
    "FOR EACH ROW EXECUTE FUNCTION challenge.participations_emit()",
    "REVOKE ALL ON FUNCTION challenge._correlation(uuid), challenge._event_now(), challenge._bump_version(), "
    "challenge.challenges_emit(), challenge.participations_emit() FROM PUBLIC",
    "REVOKE ALL ON FUNCTION challenge._participation_payload(challenge.participations) FROM PUBLIC",
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))
    # patch the event applier in place: stricter completion rule + correlation/business-time context
    conn = op.get_bind()
    src = conn.execute(
        sa.text(
            "SELECT prosrc FROM pg_proc WHERE oid = 'challenge.apply_activity_event(bigint, timestamptz)'::regprocedure"
        )
    ).scalar_one()
    assert COUNT_OLD in src and CTX_OLD in src, "apply_activity_event changed unexpectedly"
    patched = src.replace(COUNT_OLD, COUNT_NEW).replace(CTX_OLD, CTX_NEW)
    op.execute(
        sa.text(
            "CREATE OR REPLACE FUNCTION challenge.apply_activity_event(p_inbox_id bigint, p_now timestamptz) "
            f"RETURNS TABLE (out_outcome text, out_affected integer) {D} AS $hl$" + patched + "$hl$"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    src = conn.execute(
        sa.text(
            "SELECT prosrc FROM pg_proc WHERE oid = 'challenge.apply_activity_event(bigint, timestamptz)'::regprocedure"
        )
    ).scalar_one()
    original = src.replace(COUNT_NEW, COUNT_OLD).replace(CTX_NEW, CTX_OLD)
    op.execute(
        sa.text(
            "CREATE OR REPLACE FUNCTION challenge.apply_activity_event(p_inbox_id bigint, p_now timestamptz) "
            f"RETURNS TABLE (out_outcome text, out_affected integer) {D} AS $hl$" + original + "$hl$"
        )
    )
    for stmt in (
        "DROP TRIGGER participations_emit ON challenge.participations",
        "DROP TRIGGER challenges_emit ON challenge.challenges",
        "DROP TRIGGER participations_version ON challenge.participations",
        "DROP TRIGGER challenges_version ON challenge.challenges",
        "DROP FUNCTION challenge.participations_emit()",
        "DROP FUNCTION challenge._participation_payload(challenge.participations)",
        "DROP FUNCTION challenge.challenges_emit()",
        "DROP FUNCTION challenge._bump_version()",
        "DROP FUNCTION challenge._event_now()",
        "DROP FUNCTION challenge._correlation(uuid)",
        *outbox_downgrade_statements("challenge"),
        "DROP FUNCTION challenge.finalize_participations(timestamptz)",
        f"""CREATE FUNCTION challenge.finalize_participations(p_now timestamptz, p_grace_seconds integer)
            RETURNS integer {D} AS
            $$
            DECLARE n integer;
            BEGIN
                UPDATE challenge.participations p SET finalized_at = p_now
                 WHERE p.finalized_at IS NULL AND p.status IN ('ACTIVE', 'COMPLETED')
                   AND p.freeze_at + make_interval(secs => p_grace_seconds) <= p_now
                   AND NOT EXISTS (SELECT 1 FROM challenge.inbox i WHERE i.status = 'PENDING'
                                    AND i.tenant_id = p.tenant_id AND i.user_id = p.user_id AND i.habit_id = p.habit_id);
                GET DIAGNOSTICS n = ROW_COUNT;
                RETURN n;
            END $$""",
        "REVOKE ALL ON FUNCTION challenge.finalize_participations(timestamptz, integer) FROM PUBLIC",
        "GRANT EXECUTE ON FUNCTION challenge.finalize_participations(timestamptz, integer) TO svc_challenge_worker",
        "DROP FUNCTION challenge.record_watermark(text, timestamptz, timestamptz)",
        "DROP TABLE challenge.source_watermarks",
        "ALTER TABLE challenge.participations DROP COLUMN entity_version",
        "ALTER TABLE challenge.challenges DROP COLUMN entity_version",
    ):
        op.execute(sa.text(stmt))
