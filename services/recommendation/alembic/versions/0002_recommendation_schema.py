"""Recommendation Service schema: proposals, lifecycle and an append-only status history.

Revision ID: 0002
Revises: 0001

Ownership and authority
* the Recommendation Service owns proposals and their lifecycle; Activity stays authoritative for schedules.
  There is NO cross-schema foreign key: ``habit_id`` / schedule version ids are references checked through APIs.
* ``recommendations`` holds at most ONE open proposal per habit (partial unique index over ACTIVE/ACCEPTING).
  Statuses: ACTIVE -> ACCEPTING -> ACCEPTED | STALE; ACTIVE -> DISMISSED | STALE | EXPIRED.
  ``ACCEPTING`` is the durable "acceptance started" marker that makes a cross-service failure recoverable: the
  Activity call is idempotent per recommendation id, so an authenticated retry completes the acceptance.
* the proposal itself (rule, original/proposed schedule, evidence, fingerprint, source version, observation
  window) is IMMUTABLE after insertion (trigger); only the lifecycle columns change.

Security model (same pattern as the earlier services)
* every object is owned by ``migrator``; RLS is ENABLED and FORCED; ``migrator_all`` lets the SECURITY DEFINER
  functions work; ``svc_recommendation`` has SELECT only, restricted to the caller's own tenant AND user (no
  administrator exception: recommendations are private to their owner) and EXECUTE on the lifecycle functions
  only. It has no INSERT/UPDATE/DELETE privilege and no access to any other schema.
* functions pin ``search_path``, derive identity from the transaction-local context, and PUBLIC has no EXECUTE.
* state transitions RETURN their outcome instead of raising, because an exception would roll back the very
  transition (for example EXPIRED) that has to persist.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

D = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, recommendation, pg_temp"
TABLES = ("recommendations", "status_history")
FUNCTIONS = (
    "ctx_tenant()",
    "ctx_user()",
    "create_recommendation(uuid, jsonb, timestamptz)",
    "mark_stale(uuid, text, timestamptz)",
    "expire_due(timestamptz)",
    "begin_accept(uuid, timestamptz)",
    "complete_accept(uuid, uuid, integer, date, timestamptz)",
    "dismiss(uuid, text, timestamptz)",
)
OWN = "tenant_id = recommendation.ctx_tenant() AND user_id = recommendation.ctx_user()"

STATEMENTS = [
    r"""CREATE FUNCTION recommendation.ctx_tenant() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION recommendation.ctx_user() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION recommendation.require_ctx() RETURNS void LANGUAGE plpgsql STABLE AS
        $$ BEGIN
            IF recommendation.ctx_tenant() IS NULL OR recommendation.ctx_user() IS NULL THEN
                RAISE EXCEPTION 'authenticated tenant and user context required' USING ERRCODE = 'HL500';
            END IF;
        END $$""",
    r"""CREATE TABLE recommendation.recommendations (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        habit_id uuid NOT NULL,
        rule text NOT NULL CHECK (rule IN ('R1', 'R2', 'R3')),
        type text NOT NULL CHECK (type IN ('TIMING_SHIFT', 'FREQUENCY_REDUCTION', 'FREQUENCY_INCREASE')),
        algorithm_version text NOT NULL CHECK (char_length(algorithm_version) BETWEEN 1 AND 40),
        status text NOT NULL DEFAULT 'ACTIVE'
            CHECK (status IN ('ACTIVE', 'ACCEPTING', 'ACCEPTED', 'DISMISSED', 'STALE', 'EXPIRED')),
        source_schedule_version_id uuid NOT NULL,
        source_schedule_version integer NOT NULL CHECK (source_schedule_version >= 1),
        observation_from date NOT NULL,
        observation_to date NOT NULL,
        as_of_date date NOT NULL,
        analytics_revision integer,
        analytics_dashboard_version integer,
        analytics_summary_updated_at timestamptz,
        original_schedule jsonb NOT NULL,
        proposed_schedule jsonb NOT NULL,
        evidence jsonb NOT NULL,
        explanation text NOT NULL CHECK (char_length(explanation) BETWEEN 1 AND 1000),
        confidence numeric(6, 4) NOT NULL CHECK (confidence >= 0),
        fingerprint text NOT NULL CHECK (char_length(fingerprint) = 64),
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        expires_at timestamptz NOT NULL,
        decided_at timestamptz,
        accept_started_at timestamptz,
        dismiss_reason text CHECK (dismiss_reason IS NULL OR char_length(dismiss_reason) <= 200),
        stale_reason text CHECK (stale_reason IS NULL OR char_length(stale_reason) <= 80),
        accepted_schedule_version_id uuid,
        accepted_schedule_version integer,
        accepted_effective_from date,
        CONSTRAINT recommendations_window_check CHECK (observation_from <= observation_to),
        CONSTRAINT recommendations_accept_shape_check CHECK (
            (status = 'ACCEPTED') = (accepted_schedule_version_id IS NOT NULL
                                     AND accepted_schedule_version IS NOT NULL
                                     AND accepted_effective_from IS NOT NULL)),
        CONSTRAINT recommendations_decided_shape_check CHECK (
            (status IN ('ACTIVE', 'ACCEPTING')) = (decided_at IS NULL)),
        CONSTRAINT recommendations_dismiss_shape_check CHECK (
            dismiss_reason IS NULL OR status = 'DISMISSED')
    )""",
    # at most one OPEN proposal per habit (the habit is one user's, so this is per owner too)
    "CREATE UNIQUE INDEX recommendations_one_open_per_habit ON recommendation.recommendations (habit_id) "
    "WHERE status IN ('ACTIVE', 'ACCEPTING')",
    "CREATE INDEX recommendations_owner_idx ON recommendation.recommendations "
    "(tenant_id, user_id, created_at DESC, id)",
    "CREATE INDEX recommendations_cooldown_idx ON recommendation.recommendations "
    "(habit_id, fingerprint, decided_at) WHERE status = 'DISMISSED'",
    r"""CREATE TABLE recommendation.status_history (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        recommendation_id uuid NOT NULL REFERENCES recommendation.recommendations (id) ON DELETE CASCADE,
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        from_status text,
        to_status text NOT NULL,
        reason text CHECK (reason IS NULL OR char_length(reason) <= 200),
        at timestamptz NOT NULL
    )""",
    "CREATE INDEX status_history_rec_idx ON recommendation.status_history (recommendation_id, id)",
    # ---- the proposal is immutable; only lifecycle columns may change -------------------------------
    r"""CREATE FUNCTION recommendation.recommendations_guard() RETURNS trigger LANGUAGE plpgsql AS
    $$ BEGIN
        IF (NEW.id, NEW.tenant_id, NEW.user_id, NEW.habit_id, NEW.rule, NEW.type, NEW.algorithm_version,
            NEW.source_schedule_version_id, NEW.source_schedule_version, NEW.observation_from,
            NEW.observation_to, NEW.as_of_date, NEW.analytics_revision, NEW.analytics_dashboard_version,
            NEW.analytics_summary_updated_at, NEW.original_schedule, NEW.proposed_schedule, NEW.evidence,
            NEW.explanation, NEW.confidence, NEW.fingerprint, NEW.created_at, NEW.expires_at)
           IS DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.user_id, OLD.habit_id, OLD.rule, OLD.type, OLD.algorithm_version,
            OLD.source_schedule_version_id, OLD.source_schedule_version, OLD.observation_from,
            OLD.observation_to, OLD.as_of_date, OLD.analytics_revision, OLD.analytics_dashboard_version,
            OLD.analytics_summary_updated_at, OLD.original_schedule, OLD.proposed_schedule, OLD.evidence,
            OLD.explanation, OLD.confidence, OLD.fingerprint, OLD.created_at, OLD.expires_at) THEN
            RAISE EXCEPTION 'a recommendation proposal is immutable' USING ERRCODE = 'HL506';
        END IF;
        IF OLD.status IN ('ACCEPTED', 'DISMISSED', 'STALE', 'EXPIRED') AND NEW.status <> OLD.status THEN
            RAISE EXCEPTION 'a decided recommendation cannot change status' USING ERRCODE = 'HL506';
        END IF;
        RETURN NEW;
    END $$""",
    "CREATE TRIGGER recommendations_guard_upd BEFORE UPDATE ON recommendation.recommendations "
    "FOR EACH ROW EXECUTE FUNCTION recommendation.recommendations_guard()",
    r"""CREATE FUNCTION recommendation.history_guard() RETURNS trigger LANGUAGE plpgsql AS
    $$ BEGIN
        -- append-only; the one exception is the cascade from deleting the parent recommendation (retention/cleanup by
        -- the migrator: pg_trigger_depth() > 1 inside the foreign-key action), never a direct UPDATE/DELETE
        IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1 THEN RETURN OLD; END IF;
        RAISE EXCEPTION 'status history is append-only' USING ERRCODE = 'HL506';
    END $$""",
    "CREATE TRIGGER history_guard_upd BEFORE UPDATE OR DELETE ON recommendation.status_history "
    "FOR EACH ROW EXECUTE FUNCTION recommendation.history_guard()",
    # ---- row-level security ---------------------------------------------------------------------
    *[
        stmt
        for t in TABLES
        for stmt in (
            f"ALTER TABLE recommendation.{t} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE recommendation.{t} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY migrator_all ON recommendation.{t} FOR ALL TO migrator USING (true) WITH CHECK (true)",
            f"CREATE POLICY owner_select ON recommendation.{t} FOR SELECT TO svc_recommendation USING ({OWN})",
        )
    ],
    # ---- lifecycle functions ----------------------------------------------------------------------
    f"""CREATE FUNCTION recommendation._log(p_rec recommendation.recommendations, p_from text, p_reason text,
        p_now timestamptz) RETURNS void {D} AS
        $$ BEGIN
            INSERT INTO recommendation.status_history (recommendation_id, tenant_id, user_id, from_status,
                                                       to_status, reason, at)
            VALUES (p_rec.id, p_rec.tenant_id, p_rec.user_id, p_from, p_rec.status, left(p_reason, 200), p_now);
        END $$""",
    f"""CREATE FUNCTION recommendation.create_recommendation(p_habit uuid, p jsonb, p_now timestamptz)
        RETURNS TABLE (out_id uuid, out_created boolean) {D} AS
        $$
        DECLARE cur recommendation.recommendations%ROWTYPE; v_new recommendation.recommendations%ROWTYPE;
        BEGIN
            PERFORM recommendation.require_ctx();
            SELECT * INTO cur FROM recommendation.recommendations
             WHERE habit_id = p_habit AND tenant_id = recommendation.ctx_tenant()
               AND user_id = recommendation.ctx_user() AND status IN ('ACTIVE', 'ACCEPTING') FOR UPDATE;
            IF FOUND THEN
                IF cur.status = 'ACCEPTING' THEN
                    RAISE EXCEPTION 'an acceptance is in progress' USING ERRCODE = 'HL504';
                END IF;
                IF cur.fingerprint = p->>'fingerprint' AND cur.expires_at > p_now THEN
                    RETURN QUERY SELECT cur.id, false;
                    RETURN;
                END IF;
                UPDATE recommendation.recommendations
                   SET status = 'STALE', stale_reason = 'REPLACED', decided_at = p_now, updated_at = p_now
                 WHERE id = cur.id RETURNING * INTO cur;
                PERFORM recommendation._log(cur, 'ACTIVE', 'replaced by a newer proposal', p_now);
            END IF;
            INSERT INTO recommendation.recommendations (tenant_id, user_id, habit_id, rule, type,
                algorithm_version, source_schedule_version_id, source_schedule_version, observation_from,
                observation_to, as_of_date, analytics_revision, analytics_dashboard_version,
                analytics_summary_updated_at, original_schedule, proposed_schedule, evidence, explanation,
                confidence, fingerprint, created_at, updated_at, expires_at)
            VALUES (recommendation.ctx_tenant(), recommendation.ctx_user(), p_habit, p->>'rule', p->>'type',
                p->>'algorithm_version', (p->>'source_schedule_version_id')::uuid,
                (p->>'source_schedule_version')::integer, (p->>'observation_from')::date,
                (p->>'observation_to')::date, (p->>'as_of_date')::date,
                (p->>'analytics_revision')::integer, (p->>'analytics_dashboard_version')::integer,
                (p->>'analytics_summary_updated_at')::timestamptz, p->'original_schedule',
                p->'proposed_schedule', p->'evidence', p->>'explanation', (p->>'confidence')::numeric,
                p->>'fingerprint', p_now, p_now, (p->>'expires_at')::timestamptz)
            RETURNING * INTO v_new;
            PERFORM recommendation._log(v_new, NULL, 'generated', p_now);
            RETURN QUERY SELECT v_new.id, true;
        END $$""",
    f"""CREATE FUNCTION recommendation.mark_stale(p_id uuid, p_reason text, p_now timestamptz)
        RETURNS TABLE (out_status text) {D} AS
        $$
        DECLARE cur recommendation.recommendations%ROWTYPE; v_from text;
        BEGIN
            PERFORM recommendation.require_ctx();
            SELECT * INTO cur FROM recommendation.recommendations
             WHERE id = p_id AND tenant_id = recommendation.ctx_tenant() AND user_id = recommendation.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'recommendation not found' USING ERRCODE = 'HL501'; END IF;
            IF cur.status IN ('ACTIVE', 'ACCEPTING') THEN
                v_from := cur.status;
                UPDATE recommendation.recommendations
                   SET status = 'STALE', stale_reason = left(p_reason, 80), decided_at = p_now, updated_at = p_now
                 WHERE id = cur.id RETURNING * INTO cur;
                PERFORM recommendation._log(cur, v_from, p_reason, p_now);
            END IF;
            RETURN QUERY SELECT cur.status;
        END $$""",
    f"""CREATE FUNCTION recommendation.expire_due(p_now timestamptz)
        RETURNS integer {D} AS
        $$
        DECLARE r recommendation.recommendations%ROWTYPE; n integer := 0;
        BEGIN
            PERFORM recommendation.require_ctx();
            FOR r IN SELECT * FROM recommendation.recommendations
                      WHERE tenant_id = recommendation.ctx_tenant() AND user_id = recommendation.ctx_user()
                        AND status = 'ACTIVE' AND expires_at <= p_now FOR UPDATE LOOP
                UPDATE recommendation.recommendations SET status = 'EXPIRED', decided_at = p_now,
                       updated_at = p_now WHERE id = r.id RETURNING * INTO r;
                PERFORM recommendation._log(r, 'ACTIVE', 'expired', p_now);
                n := n + 1;
            END LOOP;
            RETURN n;
        END $$""",
    f"""CREATE FUNCTION recommendation.begin_accept(p_id uuid, p_now timestamptz)
        RETURNS TABLE (out_status text, out_first boolean, out_habit uuid, out_source_version integer,
                       out_proposed jsonb) {D} AS
        $$
        DECLARE cur recommendation.recommendations%ROWTYPE;
        BEGIN
            PERFORM recommendation.require_ctx();
            SELECT * INTO cur FROM recommendation.recommendations
             WHERE id = p_id AND tenant_id = recommendation.ctx_tenant() AND user_id = recommendation.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'recommendation not found' USING ERRCODE = 'HL501'; END IF;
            IF cur.status = 'ACTIVE' THEN
                IF cur.expires_at <= p_now THEN
                    UPDATE recommendation.recommendations SET status = 'EXPIRED', decided_at = p_now,
                           updated_at = p_now WHERE id = cur.id RETURNING * INTO cur;
                    PERFORM recommendation._log(cur, 'ACTIVE', 'expired', p_now);
                ELSE
                    UPDATE recommendation.recommendations SET status = 'ACCEPTING', accept_started_at = p_now,
                           updated_at = p_now WHERE id = cur.id RETURNING * INTO cur;
                    PERFORM recommendation._log(cur, 'ACTIVE', 'acceptance started', p_now);
                    RETURN QUERY SELECT cur.status, true, cur.habit_id, cur.source_schedule_version,
                                        cur.proposed_schedule;
                    RETURN;
                END IF;
            END IF;
            RETURN QUERY SELECT cur.status, false, cur.habit_id, cur.source_schedule_version,
                                cur.proposed_schedule;
        END $$""",
    f"""CREATE FUNCTION recommendation.complete_accept(p_id uuid, p_version_id uuid, p_version integer,
        p_effective date, p_now timestamptz) RETURNS TABLE (out_status text) {D} AS
        $$
        DECLARE cur recommendation.recommendations%ROWTYPE;
        BEGIN
            PERFORM recommendation.require_ctx();
            SELECT * INTO cur FROM recommendation.recommendations
             WHERE id = p_id AND tenant_id = recommendation.ctx_tenant() AND user_id = recommendation.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'recommendation not found' USING ERRCODE = 'HL501'; END IF;
            IF cur.status = 'ACCEPTED' THEN
                IF cur.accepted_schedule_version_id <> p_version_id THEN
                    RAISE EXCEPTION 'already accepted with a different schedule version' USING ERRCODE = 'HL505';
                END IF;
                RETURN QUERY SELECT cur.status;
                RETURN;
            END IF;
            IF cur.status <> 'ACCEPTING' THEN
                RAISE EXCEPTION 'recommendation is not being accepted' USING ERRCODE = 'HL502';
            END IF;
            UPDATE recommendation.recommendations SET status = 'ACCEPTED', decided_at = p_now, updated_at = p_now,
                   accepted_schedule_version_id = p_version_id, accepted_schedule_version = p_version,
                   accepted_effective_from = p_effective WHERE id = cur.id RETURNING * INTO cur;
            PERFORM recommendation._log(cur, 'ACCEPTING', 'applied', p_now);
            RETURN QUERY SELECT cur.status;
        END $$""",
    f"""CREATE FUNCTION recommendation.dismiss(p_id uuid, p_reason text, p_now timestamptz)
        RETURNS TABLE (out_status text) {D} AS
        $$
        DECLARE cur recommendation.recommendations%ROWTYPE;
        BEGIN
            PERFORM recommendation.require_ctx();
            SELECT * INTO cur FROM recommendation.recommendations
             WHERE id = p_id AND tenant_id = recommendation.ctx_tenant() AND user_id = recommendation.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'recommendation not found' USING ERRCODE = 'HL501'; END IF;
            IF cur.status = 'ACTIVE' THEN
                IF cur.expires_at <= p_now THEN
                    UPDATE recommendation.recommendations SET status = 'EXPIRED', decided_at = p_now,
                           updated_at = p_now WHERE id = cur.id RETURNING * INTO cur;
                    PERFORM recommendation._log(cur, 'ACTIVE', 'expired', p_now);
                ELSE
                    UPDATE recommendation.recommendations SET status = 'DISMISSED', decided_at = p_now,
                           updated_at = p_now, dismiss_reason = left(p_reason, 200)
                     WHERE id = cur.id RETURNING * INTO cur;
                    PERFORM recommendation._log(cur, 'ACTIVE', p_reason, p_now);
                END IF;
            END IF;
            RETURN QUERY SELECT cur.status;
        END $$""",
    # ---- privileges -------------------------------------------------------------------------------
    "REVOKE ALL ON ALL TABLES IN SCHEMA recommendation FROM PUBLIC",
    "REVOKE ALL ON ALL SEQUENCES IN SCHEMA recommendation FROM PUBLIC",
    "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA recommendation FROM PUBLIC",
    # the migration bookkeeping table is not the runtime role's business (earlier bootstraps left default grants on it)
    "REVOKE ALL ON recommendation.alembic_version FROM svc_recommendation",
    *[f"GRANT SELECT ON recommendation.{t} TO svc_recommendation" for t in TABLES],
    *[f"GRANT EXECUTE ON FUNCTION recommendation.{f} TO svc_recommendation" for f in FUNCTIONS],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    op.execute(
        sa.text(
            "DO $$ DECLARE r record; BEGIN FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'recommendation' LOOP "
            "EXECUTE 'DROP FUNCTION IF EXISTS ' || r.sig || ' CASCADE'; END LOOP; END $$"
        )
    )
    for t in reversed(TABLES):
        op.execute(sa.text(f"DROP TABLE IF EXISTS recommendation.{t} CASCADE"))
