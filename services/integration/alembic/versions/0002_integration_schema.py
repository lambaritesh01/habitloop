"""Integration Service schema: partners, connections, habit mapping, raw events, outbox (Phase 3D).

Revision ID: 0002
Revises: 0001

Authoritative sources
* partner definitions = ``partners`` (seeded: the simulated wearable ``habitloop-connect``);
* a user's partner connection and its habit mapping = ``connections`` (tenant and user are fixed at creation and
  are the ONLY source of identity for every event arriving through that connection);
* the raw incoming event, its idempotency identity and its processing state = ``raw_events``
  (``UNIQUE (connection_id, external_event_id)`` + ``payload_hash``); this table is the authoritative record of
  what the partner sent and what became of it (PROCESSED / REJECTED with a reason code / RETRY / DEAD);
* publication for normalisation = ``outbox`` (written in the SAME transaction as the raw event).

Security model (same pattern as the other services)
* RLS ENABLED and FORCED on every table; a ``migrator_all`` policy lets the SECURITY DEFINER functions work;
* ``svc_integration`` (API) may SELECT its own caller's connections/raw events (RLS on ``app.tenant_id`` /
  ``app.user_id``) and the partner list; ALL writes go through definer functions with pinned search_path. The
  public ingestion endpoint authenticates the partner with an HMAC in application code and then calls
  ``ingest_event`` with the connection id; the function binds tenant/user/habit from the connection row;
* ``svc_relay`` executes the five ``relay_*`` functions only; ``svc_integration_worker`` (the local stand-in for
  the Lambda's database identity) executes five narrow worker functions (and, in Activity migration 0004, the
  single ``apply_integration_log``). Neither role has any table privilege.
Trust boundary: RLS and the function API limit bugs and injection; a party holding ``svc_integration`` credentials
could still call ``ingest_event`` for any connection id it knows. Connection ids are not secrets by themselves but
without the per-connection signing secret the HTTP path rejects the request.
"""

import sqlalchemy as sa
from alembic import op
from habitloop_common.outbox_sql import outbox_downgrade_statements, outbox_statements

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

D = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, integration, pg_temp"
TABLES = ("partners", "connections", "raw_events")

API_FUNCTIONS = (
    "ctx_tenant()",
    "ctx_user()",
    "create_connection(text, timestamptz)",
    "map_habit(uuid, uuid, text, numeric, timestamptz)",
    "disconnect_connection(uuid, timestamptz)",
    "ingest_get_connection(uuid)",
    "ingest_event(uuid, text, jsonb, text, timestamptz, text)",
)
WORKER_FUNCTIONS = (
    "worker_get_event(uuid)",
    "worker_record_outcome(uuid, text, text, uuid, text, timestamptz)",
    "worker_record_failure(uuid, text, timestamptz, integer)",
    "worker_replay(uuid, timestamptz)",
    "worker_status()",
)

STATEMENTS = [
    r"""CREATE FUNCTION integration.ctx_tenant() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION integration.ctx_user() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION integration.require_ctx() RETURNS void LANGUAGE plpgsql STABLE AS
        $$ BEGIN
            IF integration.ctx_tenant() IS NULL OR integration.ctx_user() IS NULL THEN
                RAISE EXCEPTION 'authenticated tenant and user context required' USING ERRCODE = 'HL400';
            END IF;
        END $$""",
    # ---- tables -------------------------------------------------------------------------------------
    r"""CREATE TABLE integration.partners (
        code text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9-]{2,40}$'),
        display_name text NOT NULL CHECK (char_length(display_name) BETWEEN 3 AND 80),
        description text NOT NULL,
        status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'DISABLED')),
        signature_scheme text NOT NULL CHECK (signature_scheme = 'hmac-sha256-v1'),
        max_payload_bytes integer NOT NULL CHECK (max_payload_bytes BETWEEN 256 AND 65536),
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    r"""INSERT INTO integration.partners (code, display_name, description, signature_scheme, max_payload_bytes)
        VALUES ('habitloop-connect', 'HabitLoop Connect',
                'Simulated lightweight wearable. Synthetic data only; no real provider account is involved.',
                'hmac-sha256-v1', 8192)""",
    r"""CREATE TABLE integration.connections (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        partner_code text NOT NULL REFERENCES integration.partners (code),
        status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'REVOKED')),
        key_version integer NOT NULL DEFAULT 1 CHECK (key_version >= 1),
        habit_id uuid,
        habit_unit text CHECK (habit_unit IS NULL OR char_length(habit_unit) BETWEEN 1 AND 32),
        habit_target numeric(12,3) CHECK (habit_target IS NULL OR habit_target > 0),
        created_at timestamptz NOT NULL,
        mapped_at timestamptz,
        revoked_at timestamptz,
        CONSTRAINT connections_revoked_shape CHECK ((status = 'REVOKED') = (revoked_at IS NOT NULL)),
        CONSTRAINT connections_mapping_shape CHECK (
            (habit_id IS NULL) = (habit_unit IS NULL) AND (habit_id IS NULL) = (habit_target IS NULL)
            AND (habit_id IS NULL) = (mapped_at IS NULL))
    )""",
    "CREATE UNIQUE INDEX connections_one_active_key ON integration.connections (tenant_id, user_id, partner_code) "
    "WHERE status = 'ACTIVE'",
    r"""CREATE TABLE integration.raw_events (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id uuid NOT NULL REFERENCES integration.connections (id),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        habit_id uuid NOT NULL,
        partner_code text NOT NULL,
        external_event_id text NOT NULL CHECK (external_event_id ~ '^[A-Za-z0-9._:-]{6,64}$'),
        payload jsonb NOT NULL,
        payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
        ingested_at timestamptz NOT NULL,
        correlation_id text,
        status text NOT NULL DEFAULT 'RECEIVED'
            CHECK (status IN ('RECEIVED', 'PROCESSED', 'REJECTED', 'RETRY', 'DEAD')),
        outcome_code text CHECK (outcome_code IS NULL OR outcome_code ~ '^[A-Z_]{3,40}$'),
        attempts integer NOT NULL DEFAULT 0,
        last_error text,
        activity_log_id uuid,
        activity_status text CHECK (activity_status IS NULL OR activity_status IN ('OPEN', 'DONE', 'MISSED')),
        conflict_count integer NOT NULL DEFAULT 0,
        processed_at timestamptz,
        CONSTRAINT raw_events_idempotency_key UNIQUE (connection_id, external_event_id),
        CONSTRAINT raw_events_terminal_shape CHECK (
            (status IN ('PROCESSED', 'REJECTED')) = (processed_at IS NOT NULL))
    )""",
    "CREATE INDEX raw_events_owner_idx ON integration.raw_events (tenant_id, user_id, ingested_at DESC)",
    "CREATE INDEX raw_events_open_idx ON integration.raw_events (status) WHERE status IN ('RECEIVED', 'RETRY', 'DEAD')",
    *outbox_statements("integration"),
    # ---- RLS ---------------------------------------------------------------------------------------
    *[
        stmt
        for t in TABLES
        for stmt in (
            f"ALTER TABLE integration.{t} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE integration.{t} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY migrator_all ON integration.{t} FOR ALL TO migrator USING (true) WITH CHECK (true)",
        )
    ],
    "CREATE POLICY partners_read ON integration.partners FOR SELECT TO svc_integration USING (true)",
    "CREATE POLICY owner_select ON integration.connections FOR SELECT TO svc_integration "
    "USING (tenant_id = integration.ctx_tenant() AND user_id = integration.ctx_user())",
    "CREATE POLICY owner_select ON integration.raw_events FOR SELECT TO svc_integration "
    "USING (tenant_id = integration.ctx_tenant() AND user_id = integration.ctx_user())",
    # ---- user-facing functions (identity from the verified token's context) ----------------------------
    f"""CREATE FUNCTION integration.create_connection(p_partner text, p_now timestamptz)
        RETURNS TABLE (out_id uuid, out_key_version integer) {D} AS
        $$
        DECLARE v_id uuid;
        BEGIN
            PERFORM integration.require_ctx();
            IF NOT EXISTS (SELECT 1 FROM integration.partners WHERE code = p_partner AND status = 'ACTIVE') THEN
                RAISE EXCEPTION 'unknown or disabled partner' USING ERRCODE = 'HL401';
            END IF;
            IF EXISTS (SELECT 1 FROM integration.connections WHERE tenant_id = integration.ctx_tenant()
                       AND user_id = integration.ctx_user() AND partner_code = p_partner AND status = 'ACTIVE') THEN
                RAISE EXCEPTION 'an active connection to this partner already exists' USING ERRCODE = 'HL405';
            END IF;
            INSERT INTO integration.connections (tenant_id, user_id, partner_code, created_at)
            VALUES (integration.ctx_tenant(), integration.ctx_user(), p_partner, p_now) RETURNING id INTO v_id;
            RETURN QUERY SELECT v_id, 1;
        END $$""",
    f"""CREATE FUNCTION integration.map_habit(p_connection uuid, p_habit uuid, p_unit text, p_target numeric,
        p_now timestamptz) RETURNS void {D} AS
        $$
        DECLARE c integration.connections%ROWTYPE;
        BEGIN
            PERFORM integration.require_ctx();
            SELECT * INTO c FROM integration.connections WHERE id = p_connection
               AND tenant_id = integration.ctx_tenant() AND user_id = integration.ctx_user() FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL402'; END IF;
            IF c.status <> 'ACTIVE' THEN RAISE EXCEPTION 'connection is not active' USING ERRCODE = 'HL403'; END IF;
            IF p_habit IS NULL OR p_unit IS NULL OR p_target IS NULL THEN
                RAISE EXCEPTION 'a verified habit is required' USING ERRCODE = 'HL406';
            END IF;
            UPDATE integration.connections SET habit_id = p_habit, habit_unit = p_unit, habit_target = p_target,
                   mapped_at = p_now WHERE id = c.id;
        END $$""",
    f"""CREATE FUNCTION integration.disconnect_connection(p_connection uuid, p_now timestamptz)
        RETURNS void {D} AS
        $$
        BEGIN
            PERFORM integration.require_ctx();
            PERFORM 1 FROM integration.connections WHERE id = p_connection
               AND tenant_id = integration.ctx_tenant() AND user_id = integration.ctx_user();
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL402'; END IF;
            UPDATE integration.connections SET status = 'REVOKED', revoked_at = p_now
             WHERE id = p_connection AND status = 'ACTIVE';  -- idempotent
        END $$""",
    # ---- ingestion (called by the API after the partner's HMAC was verified in application code) ---------
    f"""CREATE FUNCTION integration.ingest_get_connection(p_connection uuid)
        RETURNS TABLE (out_status text, out_key_version integer, out_partner_code text, out_has_habit boolean)
        {D} AS
        $$
        BEGIN
            RETURN QUERY SELECT c.status, c.key_version, c.partner_code, c.habit_id IS NOT NULL
                           FROM integration.connections c WHERE c.id = p_connection;
        END $$""",
    f"""CREATE FUNCTION integration.ingest_event(p_connection uuid, p_external_id text, p_payload jsonb,
        p_hash text, p_now timestamptz, p_correlation text)
        RETURNS TABLE (out_raw_event_id uuid, out_duplicate boolean, out_status text) {D} AS
        $$
        DECLARE c integration.connections%ROWTYPE; v_id uuid; r integration.raw_events%ROWTYPE;
        BEGIN
            SELECT * INTO c FROM integration.connections WHERE id = p_connection FOR SHARE;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL402'; END IF;
            IF c.status <> 'ACTIVE' THEN
                RAISE EXCEPTION 'connection is not active' USING ERRCODE = 'HL403';
            END IF;
            IF c.habit_id IS NULL THEN
                RAISE EXCEPTION 'the connection is not associated with a habit' USING ERRCODE = 'HL411';
            END IF;
            -- tenant, user and habit come from the TRUSTED connection row, never from the partner's payload
            INSERT INTO integration.raw_events (connection_id, tenant_id, user_id, habit_id, partner_code,
                external_event_id, payload, payload_hash, ingested_at, correlation_id)
            VALUES (c.id, c.tenant_id, c.user_id, c.habit_id, c.partner_code, p_external_id, p_payload, p_hash,
                    p_now, p_correlation)
            ON CONFLICT (connection_id, external_event_id) DO NOTHING RETURNING id INTO v_id;
            IF v_id IS NULL THEN
                SELECT * INTO r FROM integration.raw_events
                 WHERE connection_id = c.id AND external_event_id = p_external_id;
                IF r.payload_hash <> p_hash THEN
                    -- evidence of the conflicting submission is COMMITTED (no exception here): the caller answers 409
                    UPDATE integration.raw_events SET conflict_count = conflict_count + 1 WHERE id = r.id;
                    RETURN QUERY SELECT r.id, true, 'CONFLICT'::text;
                    RETURN;
                END IF;
                RETURN QUERY SELECT r.id, true, r.status;
                RETURN;
            END IF;
            -- the raw event and its outbox record commit (or roll back) together
            PERFORM integration._emit(c.tenant_id, 'integration.event.received', 'raw_event', v_id,
                jsonb_build_object('raw_event_id', v_id, 'connection_id', c.id, 'user_id', c.user_id,
                                   'habit_id', c.habit_id, 'partner_code', c.partner_code,
                                   'ingested_at', p_now),
                p_correlation, p_now);
            RETURN QUERY SELECT v_id, false, 'RECEIVED'::text;
        END $$""",
    # ---- worker (the normalisation Lambda's database identity) -----------------------------------------------
    f"""CREATE FUNCTION integration.worker_get_event(p_raw uuid)
        RETURNS TABLE (out_id uuid, out_connection_id uuid, out_tenant_id uuid, out_user_id uuid, out_habit_id uuid,
            out_partner_code text, out_external_event_id text, out_payload jsonb, out_ingested_at timestamptz,
            out_correlation_id text, out_status text, out_attempts integer, out_connection_status text,
            out_habit_unit text, out_habit_target numeric, out_activity_log_id uuid, out_outcome_code text)
        {D} AS
        $$
        BEGIN
            RETURN QUERY
            SELECT r.id, r.connection_id, r.tenant_id, r.user_id, r.habit_id, r.partner_code, r.external_event_id,
                   r.payload, r.ingested_at, r.correlation_id, r.status, r.attempts, c.status, c.habit_unit,
                   c.habit_target, r.activity_log_id, r.outcome_code
              FROM integration.raw_events r JOIN integration.connections c ON c.id = r.connection_id
             WHERE r.id = p_raw;
        END $$""",
    f"""CREATE FUNCTION integration.worker_record_outcome(p_raw uuid, p_status text, p_code text, p_log uuid,
        p_activity_status text, p_now timestamptz) RETURNS text {D} AS
        $$
        DECLARE r integration.raw_events%ROWTYPE;
        BEGIN
            IF p_status NOT IN ('PROCESSED', 'REJECTED') THEN
                RAISE EXCEPTION 'terminal status required' USING ERRCODE = 'HL413';
            END IF;
            SELECT * INTO r FROM integration.raw_events WHERE id = p_raw FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL412'; END IF;
            IF r.status IN ('PROCESSED', 'REJECTED') THEN RETURN r.status; END IF;  -- idempotent: first outcome wins
            UPDATE integration.raw_events SET status = p_status, outcome_code = p_code, activity_log_id = p_log,
                   activity_status = p_activity_status, processed_at = p_now, last_error = NULL WHERE id = p_raw;
            RETURN p_status;
        END $$""",
    f"""CREATE FUNCTION integration.worker_record_failure(p_raw uuid, p_error text, p_now timestamptz, p_max integer)
        RETURNS integer {D} AS
        $$
        DECLARE v integer;
        BEGIN
            UPDATE integration.raw_events SET attempts = attempts + 1, last_error = left(coalesce(p_error, 'unknown'), 200),
                   status = CASE WHEN attempts + 1 >= p_max THEN 'DEAD' ELSE 'RETRY' END
             WHERE id = p_raw AND status IN ('RECEIVED', 'RETRY') RETURNING attempts INTO v;
            RETURN v;
        END $$""",
    # operator replay: re-queues one DEAD/RETRY raw event as a NEW outbox record (a new event id); the handler is
    # idempotent, so replaying an event whose Activity write already committed cannot add a second log
    f"""CREATE FUNCTION integration.worker_replay(p_raw uuid, p_now timestamptz) RETURNS boolean {D} AS
        $$
        DECLARE r integration.raw_events%ROWTYPE;
        BEGIN
            SELECT * INTO r FROM integration.raw_events WHERE id = p_raw AND status IN ('RETRY', 'DEAD') FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            UPDATE integration.raw_events SET status = 'RECEIVED', attempts = 0, last_error = NULL WHERE id = r.id;
            PERFORM integration._emit(r.tenant_id, 'integration.event.received', 'raw_event', r.id,
                jsonb_build_object('raw_event_id', r.id, 'connection_id', r.connection_id, 'user_id', r.user_id,
                                   'habit_id', r.habit_id, 'partner_code', r.partner_code,
                                   'ingested_at', r.ingested_at),
                r.correlation_id, p_now);
            RETURN true;
        END $$""",
    f"""CREATE FUNCTION integration.worker_status()
        RETURNS TABLE (out_received bigint, out_processed bigint, out_rejected bigint, out_retry bigint,
                       out_dead bigint) {D} AS
        $$
        BEGIN
            RETURN QUERY SELECT count(*) FILTER (WHERE status = 'RECEIVED'), count(*) FILTER (WHERE status = 'PROCESSED'),
                count(*) FILTER (WHERE status = 'REJECTED'), count(*) FILTER (WHERE status = 'RETRY'),
                count(*) FILTER (WHERE status = 'DEAD') FROM integration.raw_events;
        END $$""",
    # ---- privileges ---------------------------------------------------------------------------------------
    "REVOKE ALL ON ALL TABLES IN SCHEMA integration FROM PUBLIC",
    "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA integration FROM PUBLIC",
    "GRANT SELECT ON integration.partners, integration.connections, integration.raw_events TO svc_integration",
    *[f"GRANT EXECUTE ON FUNCTION integration.{f} TO svc_integration" for f in API_FUNCTIONS],
    *[f"GRANT EXECUTE ON FUNCTION integration.{f} TO svc_integration_worker" for f in WORKER_FUNCTIONS],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))
    # the outbox helpers were created before the blanket revoke above ran
    op.execute(sa.text("REVOKE ALL ON FUNCTION integration._emit(uuid, text, text, uuid, jsonb, text, timestamptz) FROM PUBLIC"))


def downgrade() -> None:
    op.execute(
        sa.text(
            "DO $$ DECLARE r record; BEGIN FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'integration' LOOP "
            "EXECUTE 'DROP FUNCTION IF EXISTS ' || r.sig || ' CASCADE'; END LOOP; END $$"
        )
    )
    for stmt in outbox_downgrade_statements("integration"):
        op.execute(sa.text(stmt))
    for t in ("raw_events", "connections", "partners"):
        op.execute(sa.text(f"DROP TABLE IF EXISTS integration.{t} CASCADE"))
