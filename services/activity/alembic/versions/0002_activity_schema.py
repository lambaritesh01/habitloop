"""Activity Service schema: habits, immutable schedule versions, occurrences, activity logs, outbox.

Revision ID: 0002
Revises: 0001

Authoritative sources: habit configuration = ``habits``; schedule history = ``habit_schedule_versions``
(immutable; only the supersession markers may be set once); occurrence state = ``occurrences``
(state machine enforced by trigger); recorded quantities = ``activity_logs`` (append-only).

Security model (same pattern as the User Service):
* every object is owned by ``migrator``; RLS is ENABLED and FORCED on all tables;
* ``svc_activity`` (runtime) can only SELECT rows of its own tenant AND user (RLS on the
  transaction-local ``app.tenant_id`` / ``app.user_id``), and EXECUTE the functions below. It has NO
  INSERT/UPDATE/DELETE privilege and cannot read the outbox, so every write goes through a
  SECURITY DEFINER function that re-derives identity from the same context and enforces the rules;
* functions never accept a tenant or user argument.
Trust boundary: the application sets the context from a verified JWT. A fully compromised
application that can run arbitrary SQL could set any context, so RLS limits bugs and injection
fallout, not a malicious application role.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SEC_DEFINER = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, activity, pg_temp"

STATEMENTS = [
    # ---- context and validation helpers ---------------------------------------------------------
    r"""CREATE FUNCTION activity.ctx_tenant() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION activity.ctx_user() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION activity.require_ctx() RETURNS void LANGUAGE plpgsql STABLE AS
        $$ BEGIN
            IF activity.ctx_tenant() IS NULL OR activity.ctx_user() IS NULL THEN
                RAISE EXCEPTION 'authenticated tenant and user context required' USING ERRCODE = 'HL200';
            END IF;
        END $$""",
    r"""CREATE FUNCTION activity.weekdays_valid(p_frequency text, p_weekdays smallint[])
        RETURNS boolean LANGUAGE sql IMMUTABLE AS
        $$ SELECT CASE p_frequency
             WHEN 'DAILY' THEN p_weekdays = ARRAY[1,2,3,4,5,6,7]::smallint[]
             WHEN 'WEEKLY_DAYS' THEN
                  cardinality(p_weekdays) BETWEEN 1 AND 6
                  AND p_weekdays <@ ARRAY[1,2,3,4,5,6,7]::smallint[]
                  AND p_weekdays = (SELECT array_agg(d ORDER BY d)
                                    FROM (SELECT DISTINCT d FROM unnest(p_weekdays) AS d) AS s)
             ELSE false END $$""",
    r"""CREATE FUNCTION activity.touch_updated_at() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN NEW.updated_at := now(); RETURN NEW; END $$""",
    # ---- tables ---------------------------------------------------------------------------------
    r"""CREATE TABLE activity.habits (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80 AND name = btrim(name)),
        description text CHECK (description IS NULL OR char_length(description) <= 500),
        unit text NOT NULL DEFAULT 'times'
             CHECK (char_length(unit) BETWEEN 1 AND 20 AND unit = btrim(unit)),
        target_value numeric(12,3) NOT NULL DEFAULT 1
             CHECK (target_value > 0 AND target_value <= 1000000),
        integration_metric text CHECK (integration_metric IS NULL OR
             integration_metric IN ('steps','workout_minutes','sleep_hours','mindful_minutes')),
        status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','ARCHIVED')),
        archived_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT habits_archive_shape_check CHECK ((status = 'ARCHIVED') = (archived_at IS NOT NULL)),
        CONSTRAINT habits_id_tenant_user_key UNIQUE (id, tenant_id, user_id)
    )""",
    "CREATE INDEX habits_owner_idx ON activity.habits (tenant_id, user_id, status, created_at)",
    r"""CREATE TABLE activity.habit_schedule_versions (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        habit_id uuid NOT NULL,
        version_number integer NOT NULL CHECK (version_number >= 1),
        frequency text NOT NULL CHECK (frequency IN ('DAILY','WEEKLY_DAYS')),
        weekdays smallint[] NOT NULL,
        window_start time NOT NULL,
        window_end time NOT NULL,
        timezone text NOT NULL CHECK (char_length(timezone) BETWEEN 1 AND 64),
        effective_from date NOT NULL,
        effective_from_utc timestamptz NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        created_by_source text NOT NULL DEFAULT 'USER' CHECK (created_by_source IN ('USER','RECOMMENDATION')),
        superseded_at timestamptz,
        superseded_by uuid,
        CONSTRAINT versions_weekdays_check CHECK (activity.weekdays_valid(frequency, weekdays)),
        CONSTRAINT versions_window_check CHECK (window_start < window_end),
        CONSTRAINT versions_supersession_shape_check CHECK ((superseded_at IS NULL) = (superseded_by IS NULL)),
        CONSTRAINT versions_habit_fk FOREIGN KEY (habit_id, tenant_id, user_id)
            REFERENCES activity.habits (id, tenant_id, user_id) ON DELETE CASCADE,
        CONSTRAINT versions_superseded_by_fk FOREIGN KEY (superseded_by)
            REFERENCES activity.habit_schedule_versions (id) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT versions_habit_number_key UNIQUE (habit_id, version_number),
        CONSTRAINT versions_composite_key UNIQUE (id, habit_id, tenant_id, user_id)
    )""",
    # at most one live (non-superseded) version per effective instant => no ambiguous versions
    "CREATE UNIQUE INDEX versions_one_live_per_instant ON activity.habit_schedule_versions "
    "(habit_id, effective_from_utc) WHERE superseded_at IS NULL",
    r"""CREATE TABLE activity.occurrences (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        habit_id uuid NOT NULL,
        schedule_version_id uuid NOT NULL,
        local_date date NOT NULL,
        day_start_utc timestamptz NOT NULL,
        window_start_utc timestamptz NOT NULL,
        window_end_utc timestamptz NOT NULL,
        closes_at timestamptz NOT NULL,
        late_deadline timestamptz NOT NULL,
        target_value numeric(12,3) NOT NULL CHECK (target_value > 0),
        progress_value numeric(14,3) NOT NULL DEFAULT 0 CHECK (progress_value >= 0),
        status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','DONE','MISSED')),
        missed_reason text CHECK (missed_reason IN ('AUTO_CLOSED','EXPLICIT')),
        completed_at timestamptz,
        late boolean NOT NULL DEFAULT false,
        state_version integer NOT NULL DEFAULT 1 CHECK (state_version >= 1),
        status_changed_at timestamptz NOT NULL DEFAULT now(),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT occurrences_times_check CHECK (day_start_utc <= window_start_utc
            AND window_start_utc < window_end_utc AND window_end_utc <= closes_at),
        CONSTRAINT occurrences_deadline_check CHECK (late_deadline = closes_at + interval '24 hours'),
        CONSTRAINT occurrences_missed_shape_check CHECK ((status = 'MISSED') = (missed_reason IS NOT NULL)),
        CONSTRAINT occurrences_done_shape_check CHECK ((status = 'DONE') = (completed_at IS NOT NULL)),
        CONSTRAINT occurrences_done_target_check CHECK (status <> 'DONE' OR progress_value >= target_value),
        CONSTRAINT occurrences_open_target_check CHECK (status <> 'OPEN' OR progress_value < target_value),
        CONSTRAINT occurrences_late_only_when_done_check CHECK (NOT late OR status = 'DONE'),
        CONSTRAINT occurrences_habit_fk FOREIGN KEY (habit_id, tenant_id, user_id)
            REFERENCES activity.habits (id, tenant_id, user_id) ON DELETE CASCADE,
        CONSTRAINT occurrences_version_fk FOREIGN KEY (schedule_version_id, habit_id, tenant_id, user_id)
            REFERENCES activity.habit_schedule_versions (id, habit_id, tenant_id, user_id),
        CONSTRAINT occurrences_habit_date_key UNIQUE (habit_id, local_date),
        CONSTRAINT occurrences_owner_key UNIQUE (id, tenant_id, user_id)
    )""",
    "CREATE INDEX occurrences_lookup_idx ON activity.occurrences (habit_id, day_start_utc, closes_at)",
    "CREATE INDEX occurrences_open_closing_idx ON activity.occurrences (closes_at) WHERE status = 'OPEN'",
    "CREATE INDEX occurrences_owner_idx ON activity.occurrences (tenant_id, user_id, local_date)",
    r"""CREATE TABLE activity.activity_logs (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        habit_id uuid NOT NULL,
        occurrence_id uuid NOT NULL,
        source text NOT NULL DEFAULT 'MANUAL' CHECK (source IN ('MANUAL','INTEGRATION')),
        idempotency_key text NOT NULL CHECK (char_length(idempotency_key) BETWEEN 8 AND 128),
        request_fingerprint text NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
        external_ref text CHECK (external_ref IS NULL OR char_length(external_ref) <= 128),
        value numeric(12,3) NOT NULL CHECK (value > 0 AND value <= 1000000),
        event_time timestamptz NOT NULL,
        ingested_at timestamptz NOT NULL,
        note text CHECK (note IS NULL OR char_length(note) <= 500),
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT logs_not_future_check CHECK (event_time <= ingested_at + interval '2 minutes'),
        CONSTRAINT logs_habit_fk FOREIGN KEY (habit_id, tenant_id, user_id)
            REFERENCES activity.habits (id, tenant_id, user_id) ON DELETE CASCADE,
        CONSTRAINT logs_occurrence_fk FOREIGN KEY (occurrence_id, tenant_id, user_id)
            REFERENCES activity.occurrences (id, tenant_id, user_id),
        CONSTRAINT logs_idempotency_key UNIQUE (tenant_id, user_id, source, idempotency_key)
    )""",
    "CREATE INDEX logs_habit_event_idx ON activity.activity_logs (habit_id, event_time DESC)",
    "CREATE INDEX logs_occurrence_idx ON activity.activity_logs (occurrence_id)",
    r"""CREATE TABLE activity.outbox (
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
        CONSTRAINT outbox_event_id_key UNIQUE (event_id)
    )""",
    "CREATE INDEX outbox_unpublished_idx ON activity.outbox (id) WHERE published_at IS NULL",
    # ---- triggers ---------------------------------------------------------------------------------
    *[
        f"CREATE TRIGGER {t}_touch BEFORE UPDATE ON activity.{t} FOR EACH ROW "
        "EXECUTE FUNCTION activity.touch_updated_at()"
        for t in ("habits", "occurrences")
    ],
    r"""CREATE FUNCTION activity.versions_guard() RETURNS trigger LANGUAGE plpgsql AS
    $$ BEGIN
        IF TG_OP = 'INSERT' THEN
            -- versions are strictly ordered in time among the live ones: no overlap, no ambiguity
            IF EXISTS (SELECT 1 FROM activity.habit_schedule_versions v
                       WHERE v.habit_id = NEW.habit_id AND v.superseded_at IS NULL
                         AND v.effective_from_utc >= NEW.effective_from_utc) THEN
                RAISE EXCEPTION 'schedule version must take effect after every live version'
                    USING ERRCODE = 'HL212';
            END IF;
            RETURN NEW;
        END IF;
        -- UPDATE: a version is immutable; only the supersession markers may be set (once)
        IF (NEW.id, NEW.tenant_id, NEW.user_id, NEW.habit_id, NEW.version_number, NEW.frequency,
            NEW.weekdays, NEW.window_start, NEW.window_end, NEW.timezone, NEW.effective_from,
            NEW.effective_from_utc, NEW.created_at, NEW.created_by_source)
           IS DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.user_id, OLD.habit_id, OLD.version_number, OLD.frequency,
            OLD.weekdays, OLD.window_start, OLD.window_end, OLD.timezone, OLD.effective_from,
            OLD.effective_from_utc, OLD.created_at, OLD.created_by_source) THEN
            RAISE EXCEPTION 'schedule versions are immutable' USING ERRCODE = 'HL214';
        END IF;
        IF OLD.superseded_at IS NOT NULL THEN
            RAISE EXCEPTION 'schedule version is already superseded' USING ERRCODE = 'HL214';
        END IF;
        RETURN NEW;
    END $$""",
    "CREATE TRIGGER versions_guard_ins BEFORE INSERT ON activity.habit_schedule_versions "
    "FOR EACH ROW EXECUTE FUNCTION activity.versions_guard()",
    "CREATE TRIGGER versions_guard_upd BEFORE UPDATE ON activity.habit_schedule_versions "
    "FOR EACH ROW EXECUTE FUNCTION activity.versions_guard()",
    r"""CREATE FUNCTION activity.occurrences_guard() RETURNS trigger LANGUAGE plpgsql AS
    $$ BEGIN
        IF TG_OP = 'INSERT' THEN
            IF EXISTS (SELECT 1 FROM activity.occurrences o
                       WHERE o.habit_id = NEW.habit_id AND o.id <> NEW.id
                         AND o.day_start_utc < NEW.closes_at AND NEW.day_start_utc < o.closes_at) THEN
                RAISE EXCEPTION 'occurrence overlaps another occurrence of the same habit'
                    USING ERRCODE = 'HL213';
            END IF;
            RETURN NEW;
        END IF;
        IF (NEW.tenant_id, NEW.user_id, NEW.habit_id, NEW.schedule_version_id, NEW.local_date,
            NEW.day_start_utc, NEW.window_start_utc, NEW.window_end_utc, NEW.closes_at,
            NEW.late_deadline, NEW.target_value)
           IS DISTINCT FROM
           (OLD.tenant_id, OLD.user_id, OLD.habit_id, OLD.schedule_version_id, OLD.local_date,
            OLD.day_start_utc, OLD.window_start_utc, OLD.window_end_utc, OLD.closes_at,
            OLD.late_deadline, OLD.target_value) THEN
            RAISE EXCEPTION 'occurrence identity is immutable' USING ERRCODE = 'HL214';
        END IF;
        IF NEW.progress_value < OLD.progress_value THEN
            RAISE EXCEPTION 'recorded progress cannot decrease' USING ERRCODE = 'HL217';
        END IF;
        IF NEW.status <> OLD.status THEN
            -- OPEN -> DONE | MISSED, MISSED -> DONE. DONE is final: it can never regress.
            IF NOT ((OLD.status = 'OPEN' AND NEW.status IN ('DONE', 'MISSED'))
                    OR (OLD.status = 'MISSED' AND NEW.status = 'DONE')) THEN
                RAISE EXCEPTION 'illegal occurrence transition % -> %', OLD.status, NEW.status
                    USING ERRCODE = 'HL215';
            END IF;
            IF NEW.state_version <> OLD.state_version + 1 THEN
                RAISE EXCEPTION 'state_version must increase by one on a state change'
                    USING ERRCODE = 'HL216';
            END IF;
        ELSIF NEW.state_version <> OLD.state_version THEN
            RAISE EXCEPTION 'state_version changes only with the state' USING ERRCODE = 'HL216';
        END IF;
        RETURN NEW;
    END $$""",
    "CREATE TRIGGER occurrences_guard_ins BEFORE INSERT ON activity.occurrences "
    "FOR EACH ROW EXECUTE FUNCTION activity.occurrences_guard()",
    "CREATE TRIGGER occurrences_guard_upd BEFORE UPDATE ON activity.occurrences "
    "FOR EACH ROW EXECUTE FUNCTION activity.occurrences_guard()",
    r"""CREATE FUNCTION activity.logs_append_only() RETURNS trigger LANGUAGE plpgsql AS
    $$ BEGIN RAISE EXCEPTION 'activity logs are append-only' USING ERRCODE = 'HL214'; END $$""",
    "CREATE TRIGGER logs_append_only BEFORE UPDATE ON activity.activity_logs "
    "FOR EACH ROW EXECUTE FUNCTION activity.logs_append_only()",
    # ---- row-level security (ENABLED + FORCED; migrator policy lets the definer functions work) ---
    *[
        stmt
        for t in ("habits", "habit_schedule_versions", "occurrences", "activity_logs", "outbox")
        for stmt in (
            f"ALTER TABLE activity.{t} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE activity.{t} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY migrator_all ON activity.{t} FOR ALL TO migrator "
            "USING (true) WITH CHECK (true)",
        )
    ],
    *[
        f"CREATE POLICY owner_select ON activity.{t} FOR SELECT TO svc_activity "
        "USING (tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user())"
        for t in ("habits", "habit_schedule_versions", "occurrences", "activity_logs")
    ],
    # ---- grants: read-only for the runtime role; the outbox is not readable by it -----------------
    "REVOKE ALL ON ALL TABLES IN SCHEMA activity FROM svc_activity",
    "REVOKE ALL ON ALL TABLES IN SCHEMA activity FROM PUBLIC",
    "REVOKE ALL ON ALL SEQUENCES IN SCHEMA activity FROM svc_activity",
    *[
        f"GRANT SELECT ON activity.{t} TO svc_activity"
        for t in ("habits", "habit_schedule_versions", "occurrences", "activity_logs")
    ],
    "GRANT EXECUTE ON FUNCTION activity.ctx_tenant() TO svc_activity",
    "GRANT EXECUTE ON FUNCTION activity.ctx_user() TO svc_activity",
    # ---- internal helpers (callable only from the definer functions below) ------------------------
    r"""CREATE FUNCTION activity._emit(p_tenant uuid, p_type text, p_aggregate_type text,
        p_aggregate uuid, p_payload jsonb, p_correlation text, p_occurred timestamptz)
        RETURNS void LANGUAGE sql AS
        $$ INSERT INTO activity.outbox (tenant_id, aggregate_type, aggregate_id, event_type,
               payload, correlation_id, occurred_at)
           VALUES (p_tenant, p_aggregate_type, p_aggregate, p_type, p_payload, p_correlation, p_occurred) $$""",
    r"""CREATE FUNCTION activity._occurrence_payload(o activity.occurrences, p_cause text, p_previous text)
        RETURNS jsonb LANGUAGE sql IMMUTABLE AS
        $$ SELECT jsonb_build_object('occurrence_id', o.id, 'habit_id', o.habit_id,
               'user_id', o.user_id, 'local_date', o.local_date, 'status', o.status,
               'previous_status', p_previous, 'progress_value', o.progress_value,
               'target_value', o.target_value, 'state_version', o.state_version,
               'completed_at', o.completed_at, 'closes_at', o.closes_at, 'late', o.late,
               'cause', p_cause) $$""",
    f"""CREATE FUNCTION activity._insert_occurrences(p_version uuid, p_rows jsonb) RETURNS integer
        {SEC_DEFINER} AS
        $$
        DECLARE v activity.habit_schedule_versions%ROWTYPE; h activity.habits%ROWTYPE;
                r jsonb; n integer := 0; v_next timestamptz; v_date date; v_start timestamptz;
        BEGIN
            SELECT * INTO v FROM activity.habit_schedule_versions WHERE id = p_version;
            IF NOT FOUND THEN RAISE EXCEPTION 'schedule version not found' USING ERRCODE = 'HL204'; END IF;
            SELECT * INTO h FROM activity.habits WHERE id = v.habit_id;
            IF h.status <> 'ACTIVE' THEN
                RAISE EXCEPTION 'habit is archived' USING ERRCODE = 'HL205';
            END IF;
            IF v.superseded_at IS NOT NULL THEN
                RAISE EXCEPTION 'schedule version is superseded' USING ERRCODE = 'HL218';
            END IF;
            SELECT min(x.effective_from_utc) INTO v_next FROM activity.habit_schedule_versions x
             WHERE x.habit_id = v.habit_id AND x.superseded_at IS NULL
               AND x.effective_from_utc > v.effective_from_utc;
            FOR r IN SELECT jsonb_array_elements(p_rows) LOOP
                v_date := (r->>'local_date')::date;
                v_start := (r->>'day_start_utc')::timestamptz;
                IF v_date < v.effective_from OR v_start < v.effective_from_utc
                   OR NOT (extract(isodow FROM v_date)::smallint = ANY (v.weekdays))
                   OR (v_next IS NOT NULL AND v_start >= v_next) THEN
                    RAISE EXCEPTION 'occurrence % does not belong to schedule version', v_date
                        USING ERRCODE = 'HL218';
                END IF;
                INSERT INTO activity.occurrences (tenant_id, user_id, habit_id, schedule_version_id,
                    local_date, day_start_utc, window_start_utc, window_end_utc, closes_at,
                    late_deadline, target_value)
                VALUES (h.tenant_id, h.user_id, h.id, v.id, v_date, v_start,
                    (r->>'window_start_utc')::timestamptz, (r->>'window_end_utc')::timestamptz,
                    (r->>'closes_at')::timestamptz,
                    (r->>'closes_at')::timestamptz + interval '24 hours', h.target_value)
                ON CONFLICT (habit_id, local_date) DO NOTHING;
                IF FOUND THEN n := n + 1; END IF;
            END LOOP;
            RETURN n;
        END $$""",
    # ---- public write API (SECURITY DEFINER; identity only from the context) ---------------------
    f"""CREATE FUNCTION activity.create_habit(p_name text, p_description text, p_unit text,
        p_target numeric, p_metric text, p_frequency text, p_weekdays smallint[], p_ws time,
        p_we time, p_tz text, p_effective_from date, p_effective_from_utc timestamptz,
        p_occurrences jsonb, p_correlation text, p_now timestamptz)
        RETURNS TABLE (out_habit_id uuid, out_version_id uuid, out_occurrences integer)
        {SEC_DEFINER} AS
        $$
        DECLARE v_habit uuid; v_version uuid; v_n integer;
        BEGIN
            PERFORM activity.require_ctx();
            INSERT INTO activity.habits (tenant_id, user_id, name, description, unit, target_value,
                                         integration_metric, created_at, updated_at)
            VALUES (activity.ctx_tenant(), activity.ctx_user(), p_name, p_description, p_unit,
                    p_target, p_metric, p_now, p_now) RETURNING id INTO v_habit;
            INSERT INTO activity.habit_schedule_versions (tenant_id, user_id, habit_id, version_number,
                frequency, weekdays, window_start, window_end, timezone, effective_from,
                effective_from_utc, created_at)
            VALUES (activity.ctx_tenant(), activity.ctx_user(), v_habit, 1, p_frequency, p_weekdays,
                    p_ws, p_we, p_tz, p_effective_from, p_effective_from_utc, p_now)
            RETURNING id INTO v_version;
            v_n := activity._insert_occurrences(v_version, p_occurrences);
            PERFORM activity._emit(activity.ctx_tenant(), 'activity.habit.created', 'habit', v_habit,
                jsonb_build_object('habit_id', v_habit, 'user_id', activity.ctx_user(), 'unit', p_unit,
                    'target_value', p_target, 'integration_metric', p_metric, 'status', 'ACTIVE'),
                p_correlation, p_now);
            PERFORM activity._emit(activity.ctx_tenant(), 'activity.schedule.version_created',
                'habit', v_habit,
                jsonb_build_object('habit_id', v_habit, 'schedule_version_id', v_version,
                    'version_number', 1, 'frequency', p_frequency, 'weekdays', p_weekdays,
                    'window_start', p_ws, 'window_end', p_we, 'timezone', p_tz,
                    'effective_from', p_effective_from, 'effective_from_utc', p_effective_from_utc,
                    'superseded_version_ids', '[]'::jsonb),
                p_correlation, p_now);
            RETURN QUERY SELECT v_habit, v_version, v_n;
        END $$""",
    f"""CREATE FUNCTION activity.update_habit(p_habit uuid, p_name text, p_description text,
        p_unit text, p_correlation text, p_now timestamptz)
        RETURNS TABLE (out_changed boolean) {SEC_DEFINER} AS
        $$
        DECLARE h activity.habits%ROWTYPE; v_fields text[] := ARRAY[]::text[];
        BEGIN
            PERFORM activity.require_ctx();
            SELECT * INTO h FROM activity.habits
             WHERE id = p_habit AND tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'habit not found' USING ERRCODE = 'HL204'; END IF;
            IF h.status <> 'ACTIVE' THEN RAISE EXCEPTION 'habit is archived' USING ERRCODE = 'HL205'; END IF;
            IF p_name IS DISTINCT FROM h.name THEN v_fields := array_append(v_fields, 'name'); END IF;
            IF p_description IS DISTINCT FROM h.description THEN v_fields := array_append(v_fields, 'description'); END IF;
            IF p_unit IS DISTINCT FROM h.unit THEN v_fields := array_append(v_fields, 'unit'); END IF;
            IF cardinality(v_fields) = 0 THEN RETURN QUERY SELECT false; RETURN; END IF;
            UPDATE activity.habits SET name = p_name, description = p_description, unit = p_unit,
                   updated_at = p_now WHERE id = p_habit;
            PERFORM activity._emit(h.tenant_id, 'activity.habit.updated', 'habit', h.id,
                jsonb_build_object('habit_id', h.id, 'user_id', h.user_id, 'changed_fields', to_jsonb(v_fields)),
                p_correlation, p_now);
            RETURN QUERY SELECT true;
        END $$""",
    f"""CREATE FUNCTION activity.archive_habit(p_habit uuid, p_correlation text, p_now timestamptz)
        RETURNS TABLE (out_changed boolean, out_removed integer) {SEC_DEFINER} AS
        $$
        DECLARE h activity.habits%ROWTYPE; v_removed integer;
        BEGIN
            PERFORM activity.require_ctx();
            SELECT * INTO h FROM activity.habits
             WHERE id = p_habit AND tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'habit not found' USING ERRCODE = 'HL204'; END IF;
            IF h.status = 'ARCHIVED' THEN RETURN QUERY SELECT false, 0; RETURN; END IF;
            UPDATE activity.habits SET status = 'ARCHIVED', archived_at = p_now, updated_at = p_now
             WHERE id = p_habit;
            -- Only occurrences that have not closed and carry no activity are removed; closed
            -- occurrences and every activity log are preserved.
            DELETE FROM activity.occurrences o WHERE o.habit_id = p_habit AND o.status = 'OPEN'
               AND o.closes_at > p_now
               AND NOT EXISTS (SELECT 1 FROM activity.activity_logs l WHERE l.occurrence_id = o.id);
            GET DIAGNOSTICS v_removed = ROW_COUNT;
            PERFORM activity._emit(h.tenant_id, 'activity.habit.archived', 'habit', h.id,
                jsonb_build_object('habit_id', h.id, 'user_id', h.user_id,
                                   'removed_open_occurrences', v_removed), p_correlation, p_now);
            RETURN QUERY SELECT true, v_removed;
        END $$""",
    f"""CREATE FUNCTION activity.add_schedule_version(p_habit uuid, p_frequency text,
        p_weekdays smallint[], p_ws time, p_we time, p_tz text, p_effective_from date,
        p_effective_from_utc timestamptz, p_occurrences jsonb, p_correlation text, p_now timestamptz)
        RETURNS TABLE (out_version_id uuid, out_superseded integer, out_removed integer)
        {SEC_DEFINER} AS
        $$
        DECLARE h activity.habits%ROWTYPE; cur activity.habit_schedule_versions%ROWTYPE;
                v_new uuid := gen_random_uuid(); v_number integer; v_super uuid[]; v_removed integer;
                v_pending boolean;
        BEGIN
            PERFORM activity.require_ctx();
            -- the habit row lock serialises concurrent edits and occurrence generation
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
            END IF;
            -- later edits before the boundary replace earlier pending ones (latest wins); the replaced
            -- versions stay in the history, marked superseded
            SELECT coalesce(array_agg(id), ARRAY[]::uuid[]) INTO v_super
              FROM activity.habit_schedule_versions
             WHERE habit_id = p_habit AND superseded_at IS NULL AND effective_from_utc > p_now;
            UPDATE activity.habit_schedule_versions SET superseded_at = p_now, superseded_by = v_new
             WHERE id = ANY (v_super);
            -- not-yet-started occurrences that end after the new version starts are regenerated (this
            -- also removes old-zone days that would overlap the new zone's first day)
            DELETE FROM activity.occurrences o WHERE o.habit_id = p_habit AND o.status = 'OPEN'
               AND o.closes_at > p_effective_from_utc
               AND NOT EXISTS (SELECT 1 FROM activity.activity_logs l WHERE l.occurrence_id = o.id);
            GET DIAGNOSTICS v_removed = ROW_COUNT;
            SELECT coalesce(max(version_number), 0) + 1 INTO v_number
              FROM activity.habit_schedule_versions WHERE habit_id = p_habit;
            INSERT INTO activity.habit_schedule_versions (id, tenant_id, user_id, habit_id,
                version_number, frequency, weekdays, window_start, window_end, timezone,
                effective_from, effective_from_utc, created_at)
            VALUES (v_new, h.tenant_id, h.user_id, p_habit, v_number, p_frequency, p_weekdays,
                    p_ws, p_we, p_tz, p_effective_from, p_effective_from_utc, p_now);
            PERFORM activity._insert_occurrences(v_new, p_occurrences);
            PERFORM activity._emit(h.tenant_id, 'activity.schedule.version_created', 'habit', h.id,
                jsonb_build_object('habit_id', h.id, 'schedule_version_id', v_new,
                    'version_number', v_number, 'frequency', p_frequency, 'weekdays', p_weekdays,
                    'window_start', p_ws, 'window_end', p_we, 'timezone', p_tz,
                    'effective_from', p_effective_from, 'effective_from_utc', p_effective_from_utc,
                    'superseded_version_ids', to_jsonb(v_super)), p_correlation, p_now);
            RETURN QUERY SELECT v_new, cardinality(v_super), v_removed;
        END $$""",
    # ---- maintenance (no caller context; idempotent) -------------------------------------------
    f"""CREATE FUNCTION activity.materialize_occurrences(p_version uuid, p_rows jsonb)
        RETURNS integer {SEC_DEFINER} AS
        $$
        DECLARE v_habit uuid;
        BEGIN
            SELECT habit_id INTO v_habit FROM activity.habit_schedule_versions WHERE id = p_version;
            IF NOT FOUND THEN RAISE EXCEPTION 'schedule version not found' USING ERRCODE = 'HL204'; END IF;
            PERFORM 1 FROM activity.habits WHERE id = v_habit FOR UPDATE;
            RETURN activity._insert_occurrences(p_version, p_rows);
        END $$""",
    f"""CREATE FUNCTION activity.list_materialization_targets(p_now timestamptz)
        RETURNS TABLE (out_version_id uuid, out_habit_id uuid, out_frequency text,
            out_weekdays smallint[], out_window_start time, out_window_end time, out_timezone text,
            out_effective_from date, out_effective_from_utc timestamptz,
            out_next_effective_utc timestamptz, out_last_local_date date)
        {SEC_DEFINER} AS
        $$
        BEGIN
            RETURN QUERY
            SELECT v.id, v.habit_id, v.frequency, v.weekdays, v.window_start, v.window_end, v.timezone,
                   v.effective_from, v.effective_from_utc,
                   (SELECT min(x.effective_from_utc) FROM activity.habit_schedule_versions x
                     WHERE x.habit_id = v.habit_id AND x.superseded_at IS NULL
                       AND x.effective_from_utc > v.effective_from_utc),
                   (SELECT max(o.local_date) FROM activity.occurrences o WHERE o.schedule_version_id = v.id)
              FROM activity.habit_schedule_versions v JOIN activity.habits h ON h.id = v.habit_id
             WHERE h.status = 'ACTIVE' AND v.superseded_at IS NULL;
        END $$""",
    f"""CREATE FUNCTION activity.close_overdue(p_now timestamptz, p_correlation text)
        RETURNS integer {SEC_DEFINER} AS
        $$
        DECLARE o activity.occurrences%ROWTYPE; r activity.occurrences%ROWTYPE; n integer := 0;
        BEGIN
            -- only OPEN occurrences are touched: a DONE (or already MISSED) occurrence never regresses
            FOR o IN SELECT * FROM activity.occurrences WHERE status = 'OPEN' AND closes_at <= p_now
                     ORDER BY closes_at FOR UPDATE SKIP LOCKED LOOP
                UPDATE activity.occurrences SET status = 'MISSED', missed_reason = 'AUTO_CLOSED',
                       state_version = state_version + 1, status_changed_at = p_now
                 WHERE id = o.id RETURNING * INTO r;
                PERFORM activity._emit(r.tenant_id, 'activity.occurrence.missed', 'occurrence', r.id,
                    activity._occurrence_payload(r, 'AUTO_CLOSED', 'OPEN'), p_correlation, p_now);
                n := n + 1;
            END LOOP;
            RETURN n;
        END $$""",
    f"""CREATE FUNCTION activity.mark_missed(p_occurrence uuid, p_now timestamptz, p_correlation text)
        RETURNS TABLE (out_status text, out_changed boolean, out_state_version integer)
        {SEC_DEFINER} AS
        $$
        DECLARE o activity.occurrences%ROWTYPE; v_reason text;
        BEGIN
            PERFORM activity.require_ctx();
            SELECT * INTO o FROM activity.occurrences
             WHERE id = p_occurrence AND tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'occurrence not found' USING ERRCODE = 'HL204'; END IF;
            IF o.status = 'DONE' THEN
                RAISE EXCEPTION 'a completed occurrence cannot be marked missed' USING ERRCODE = 'HL209';
            END IF;
            IF o.status = 'MISSED' THEN
                RETURN QUERY SELECT o.status, false, o.state_version; RETURN;
            END IF;
            IF p_now < o.day_start_utc THEN
                RAISE EXCEPTION 'occurrence has not started' USING ERRCODE = 'HL221';
            END IF;
            v_reason := CASE WHEN p_now >= o.closes_at THEN 'AUTO_CLOSED' ELSE 'EXPLICIT' END;
            UPDATE activity.occurrences SET status = 'MISSED', missed_reason = v_reason,
                   state_version = state_version + 1, status_changed_at = p_now
             WHERE id = o.id RETURNING * INTO o;
            PERFORM activity._emit(o.tenant_id, 'activity.occurrence.missed', 'occurrence', o.id,
                activity._occurrence_payload(o, v_reason, 'OPEN'), p_correlation, p_now);
            RETURN QUERY SELECT o.status, true, o.state_version;
        END $$""",
    f"""CREATE FUNCTION activity.log_activity(p_habit uuid, p_event_time timestamptz, p_value numeric,
        p_source text, p_idempotency_key text, p_fingerprint text, p_note text, p_external_ref text,
        p_ingested_at timestamptz, p_correlation text)
        RETURNS TABLE (out_log_id uuid, out_duplicate boolean, out_occurrence_id uuid,
            out_status text, out_progress numeric, out_state_version integer,
            out_transition text, out_late boolean)
        {SEC_DEFINER} AS
        $$
        DECLARE h activity.habits%ROWTYPE; o activity.occurrences%ROWTYPE; l record;
                v_value numeric; v_prev text; v_new_log uuid; v_transition text := 'NONE';
        BEGIN
            PERFORM activity.require_ctx();
            SELECT * INTO h FROM activity.habits
             WHERE id = p_habit AND tenant_id = activity.ctx_tenant() AND user_id = activity.ctx_user();
            IF NOT FOUND THEN RAISE EXCEPTION 'habit not found' USING ERRCODE = 'HL204'; END IF;
            IF h.status <> 'ACTIVE' THEN RAISE EXCEPTION 'habit is archived' USING ERRCODE = 'HL205'; END IF;
            v_value := coalesce(p_value, CASE WHEN h.target_value = 1 THEN 1 END);
            IF v_value IS NULL OR v_value <= 0 OR v_value > 1000000 THEN
                RAISE EXCEPTION 'a positive value is required' USING ERRCODE = 'HL210';
            END IF;
            IF p_event_time > p_ingested_at + interval '2 minutes' THEN
                RAISE EXCEPTION 'activity cannot be in the future' USING ERRCODE = 'HL206';
            END IF;
            -- EVENT time picks the occurrence; the row lock serialises concurrent submissions
            SELECT * INTO o FROM activity.occurrences
             WHERE habit_id = p_habit AND tenant_id = h.tenant_id AND user_id = h.user_id
               AND day_start_utc <= p_event_time AND p_event_time < closes_at
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'no scheduled occurrence at that time' USING ERRCODE = 'HL207';
            END IF;
            -- idempotency is checked AFTER the lock so concurrent duplicates serialise
            SELECT id, request_fingerprint, occurrence_id INTO l FROM activity.activity_logs
             WHERE tenant_id = h.tenant_id AND user_id = h.user_id AND source = p_source
               AND idempotency_key = p_idempotency_key;
            IF FOUND THEN
                IF l.request_fingerprint <> p_fingerprint THEN
                    RAISE EXCEPTION 'idempotency key reused with a different request' USING ERRCODE = 'HL208';
                END IF;
                SELECT * INTO o FROM activity.occurrences WHERE id = l.occurrence_id;
                RETURN QUERY SELECT l.id, true, o.id, o.status, o.progress_value, o.state_version,
                                    'NONE'::text, o.late;
                RETURN;
            END IF;
            -- INGESTION time decides whether the occurrence has closed / the correction window passed
            IF o.status = 'OPEN' AND p_ingested_at >= o.closes_at THEN
                UPDATE activity.occurrences SET status = 'MISSED', missed_reason = 'AUTO_CLOSED',
                       state_version = state_version + 1, status_changed_at = p_ingested_at
                 WHERE id = o.id RETURNING * INTO o;
                PERFORM activity._emit(o.tenant_id, 'activity.occurrence.missed', 'occurrence', o.id,
                    activity._occurrence_payload(o, 'AUTO_CLOSED', 'OPEN'), p_correlation, p_ingested_at);
            END IF;
            IF p_ingested_at > o.late_deadline THEN
                RAISE EXCEPTION 'the correction window for this occurrence has closed'
                    USING ERRCODE = 'HL222';
            END IF;
            INSERT INTO activity.activity_logs (tenant_id, user_id, habit_id, occurrence_id, source,
                idempotency_key, request_fingerprint, external_ref, value, event_time, ingested_at, note)
            VALUES (h.tenant_id, h.user_id, h.id, o.id, p_source, p_idempotency_key, p_fingerprint,
                    p_external_ref, v_value, p_event_time, p_ingested_at, p_note)
            RETURNING id INTO v_new_log;
            v_prev := o.status;
            UPDATE activity.occurrences SET
                   progress_value = progress_value + v_value,
                   status = CASE WHEN status <> 'DONE' AND progress_value + v_value >= target_value
                                 THEN 'DONE' ELSE status END,
                   completed_at = CASE WHEN status <> 'DONE' AND progress_value + v_value >= target_value
                                       THEN p_event_time ELSE completed_at END,
                   late = CASE WHEN status <> 'DONE' AND progress_value + v_value >= target_value
                               THEN p_ingested_at >= closes_at ELSE late END,
                   missed_reason = CASE WHEN status <> 'DONE' AND progress_value + v_value >= target_value
                                        THEN NULL ELSE missed_reason END,
                   state_version = state_version + CASE WHEN status <> 'DONE'
                                        AND progress_value + v_value >= target_value THEN 1 ELSE 0 END,
                   status_changed_at = CASE WHEN status <> 'DONE' AND progress_value + v_value >= target_value
                                            THEN p_ingested_at ELSE status_changed_at END
             WHERE id = o.id RETURNING * INTO o;
            IF v_prev <> 'DONE' AND o.status = 'DONE' THEN
                v_transition := CASE WHEN v_prev = 'MISSED' THEN 'CORRECTED' ELSE 'COMPLETED' END;
                PERFORM activity._emit(o.tenant_id,
                    CASE WHEN v_prev = 'MISSED' THEN 'activity.occurrence.corrected'
                         ELSE 'activity.occurrence.completed' END,
                    'occurrence', o.id,
                    activity._occurrence_payload(o, upper(p_source) || '_LOG', v_prev),
                    p_correlation, p_ingested_at);
            END IF;
            RETURN QUERY SELECT v_new_log, false, o.id, o.status, o.progress_value, o.state_version,
                                v_transition, o.late;
        END $$""",
    # ---- function privileges ---------------------------------------------------------------------------
    # PostgreSQL grants EXECUTE to PUBLIC on every new function; close that for the whole schema first.
    "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA activity FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION activity.ctx_tenant() TO svc_activity",
    "GRANT EXECUTE ON FUNCTION activity.ctx_user() TO svc_activity",
    *[
        stmt
        for f in (
            "_emit(uuid, text, text, uuid, jsonb, text, timestamptz)",
            "_occurrence_payload(activity.occurrences, text, text)",
            "_insert_occurrences(uuid, jsonb)",
        )
        for stmt in (f"REVOKE ALL ON FUNCTION activity.{f} FROM PUBLIC",)
    ],
    *[
        stmt
        for f in (
            "create_habit(text, text, text, numeric, text, text, smallint[], time, time, text, date, timestamptz, jsonb, text, timestamptz)",
            "update_habit(uuid, text, text, text, text, timestamptz)",
            "archive_habit(uuid, text, timestamptz)",
            "add_schedule_version(uuid, text, smallint[], time, time, text, date, timestamptz, jsonb, text, timestamptz)",
            "materialize_occurrences(uuid, jsonb)",
            "list_materialization_targets(timestamptz)",
            "close_overdue(timestamptz, text)",
            "mark_missed(uuid, timestamptz, text)",
            "log_activity(uuid, timestamptz, numeric, text, text, text, text, text, timestamptz, text)",
        )
        for stmt in (
            f"REVOKE ALL ON FUNCTION activity.{f} FROM PUBLIC",
            f"GRANT EXECUTE ON FUNCTION activity.{f} TO svc_activity",
        )
    ],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    for obj in (
        "FUNCTION activity.log_activity(uuid, timestamptz, numeric, text, text, text, text, text, timestamptz, text)",
        "FUNCTION activity.mark_missed(uuid, timestamptz, text)",
        "FUNCTION activity.close_overdue(timestamptz, text)",
        "FUNCTION activity.list_materialization_targets(timestamptz)",
        "FUNCTION activity.materialize_occurrences(uuid, jsonb)",
        "FUNCTION activity.add_schedule_version(uuid, text, smallint[], time, time, text, date, timestamptz, jsonb, text, timestamptz)",
        "FUNCTION activity.archive_habit(uuid, text, timestamptz)",
        "FUNCTION activity.update_habit(uuid, text, text, text, text, timestamptz)",
        "FUNCTION activity.create_habit(text, text, text, numeric, text, text, smallint[], time, time, text, date, timestamptz, jsonb, text, timestamptz)",
        "FUNCTION activity._insert_occurrences(uuid, jsonb)",
        "FUNCTION activity._occurrence_payload(activity.occurrences, text, text)",
        "FUNCTION activity._emit(uuid, text, text, uuid, jsonb, text, timestamptz)",
        "TABLE activity.outbox",
        "TABLE activity.activity_logs",
        "TABLE activity.occurrences",
        "TABLE activity.habit_schedule_versions",
        "TABLE activity.habits",
        "FUNCTION activity.logs_append_only()",
        "FUNCTION activity.occurrences_guard()",
        "FUNCTION activity.versions_guard()",
        "FUNCTION activity.touch_updated_at()",
        "FUNCTION activity.weekdays_valid(text, smallint[])",
        "FUNCTION activity.require_ctx()",
        "FUNCTION activity.ctx_user()",
        "FUNCTION activity.ctx_tenant()",
    ):
        op.execute(sa.text(f"DROP {obj}"))
