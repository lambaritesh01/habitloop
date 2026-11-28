"""Challenge Service schema: communities, challenges, invitations, participations, progress ledger, inbox.

Revision ID: 0002
Revises: 0001

Authoritative sources
* challenge definition = ``challenges`` (target and dates become immutable once anyone participates);
* participation and its habit association = ``participations`` (identity columns immutable);
* progress = ``progress_ledger`` (one row per participation and occurrence, versioned by the Activity
  ``state_version``). ``participations.progress`` is a DERIVED aggregate recomputed from the ledger as
  ``count(counted)``; it is never incremented blindly;
* event de-duplication = ``processed_events`` (+ ``inbox.event_id`` unique).

Security model (same pattern as 3A/3B)
* every object is owned by ``migrator``; RLS is ENABLED and FORCED on all tables; a ``migrator_all`` policy
  lets the SECURITY DEFINER functions (owned by migrator) work;
* ``svc_challenge`` (API) has SELECT only on its own communities / memberships / participations /
  invitations / ledger rows (RLS on the transaction-local ``app.tenant_id`` / ``app.user_id`` /
  ``app.role``) and NO privilege at all on ``challenges``: every challenge read goes through
  ``list_challenges``, which exposes only the columns a viewer may see (no owner tenant, no creator id);
  all writes go through definer functions that derive identity from the context;
* ``svc_relay`` may execute ``enqueue_event`` only; ``svc_challenge_worker`` may execute the five worker
  functions only, and can only apply events that are already stored in the inbox;
* functions pin ``search_path`` and PUBLIC has no EXECUTE.
Trust boundary: the API sets the context from a verified JWT. A fully compromised API process that can run
arbitrary SQL as ``svc_challenge`` could set any context; RLS limits bugs and injection fallout, not a
malicious application role.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

D = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, challenge, pg_temp"
TABLES = (
    "communities",
    "community_members",
    "challenges",
    "invitations",
    "participations",
    "progress_ledger",
    "processed_events",
    "inbox",
)
SUBSCRIBED = (
    "'activity.occurrence.completed','activity.occurrence.missed','activity.occurrence.corrected'"
)

STATEMENTS = [
    # ---- context helpers ------------------------------------------------------------------------
    r"""CREATE FUNCTION challenge.ctx_tenant() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION challenge.ctx_user() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$""",
    r"""CREATE FUNCTION challenge.ctx_role() RETURNS text LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.role', true), '') $$""",
    r"""CREATE FUNCTION challenge.require_ctx() RETURNS void LANGUAGE plpgsql STABLE AS
        $$ BEGIN
            IF challenge.ctx_tenant() IS NULL OR challenge.ctx_user() IS NULL THEN
                RAISE EXCEPTION 'authenticated tenant and user context required' USING ERRCODE = 'HL300';
            END IF;
        END $$""",
    # ---- tables ---------------------------------------------------------------------------------
    r"""CREATE TABLE challenge.communities (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL,
        name text NOT NULL CHECK (char_length(name) BETWEEN 2 AND 80),
        description text CHECK (description IS NULL OR char_length(description) <= 500),
        created_by uuid NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE UNIQUE INDEX communities_tenant_name_key ON challenge.communities (tenant_id, lower(name))",
    r"""CREATE TABLE challenge.community_members (
        community_id uuid NOT NULL REFERENCES challenge.communities (id) ON DELETE CASCADE,
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        role text NOT NULL CHECK (role IN ('OWNER', 'MEMBER')),
        joined_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (community_id, user_id)
    )""",
    r"""CREATE TABLE challenge.challenges (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        owner_tenant_id uuid NOT NULL,
        created_by uuid NOT NULL,
        community_id uuid REFERENCES challenge.communities (id),
        name text NOT NULL CHECK (char_length(name) BETWEEN 3 AND 80),
        description text CHECK (description IS NULL OR char_length(description) <= 1000),
        visibility text NOT NULL CHECK (visibility IN ('PUBLIC', 'PRIVATE')),
        target_type text NOT NULL DEFAULT 'COMPLETIONS' CHECK (target_type = 'COMPLETIONS'),
        target_value integer NOT NULL CHECK (target_value BETWEEN 1 AND 1000),
        starts_on date NOT NULL,
        ends_on date NOT NULL,
        status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CANCELLED')),
        cancelled_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT challenges_dates_check CHECK (ends_on >= starts_on AND ends_on - starts_on <= 365),
        CONSTRAINT challenges_cancel_shape_check CHECK ((status = 'CANCELLED') = (cancelled_at IS NOT NULL))
    )""",
    r"""CREATE TABLE challenge.invitations (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        challenge_id uuid NOT NULL REFERENCES challenge.challenges (id) ON DELETE CASCADE,
        owner_tenant_id uuid NOT NULL,
        inviter_id uuid NOT NULL,
        invitee_user_id uuid NOT NULL,
        status text NOT NULL DEFAULT 'PENDING'
            CHECK (status IN ('PENDING', 'ACCEPTED', 'DECLINED', 'EXPIRED')),
        created_at timestamptz NOT NULL,
        expires_at timestamptz NOT NULL,
        decided_at timestamptz,
        CONSTRAINT invitations_expiry_check CHECK (expires_at > created_at)
    )""",
    "CREATE UNIQUE INDEX invitations_active_key ON challenge.invitations (challenge_id, invitee_user_id) "
    "WHERE status IN ('PENDING', 'ACCEPTED')",
    r"""CREATE TABLE challenge.participations (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        challenge_id uuid NOT NULL REFERENCES challenge.challenges (id) ON DELETE CASCADE,
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        habit_id uuid NOT NULL,
        display_alias text NOT NULL CHECK (char_length(display_alias) BETWEEN 1 AND 60),
        timezone text NOT NULL,
        status text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'COMPLETED', 'LEFT')),
        progress integer NOT NULL DEFAULT 0 CHECK (progress >= 0),
        joined_at timestamptz NOT NULL,
        completed_at timestamptz,
        freeze_at timestamptz NOT NULL,
        finalized_at timestamptz,
        reconciled_at timestamptz,
        left_at timestamptz,
        invitation_id uuid REFERENCES challenge.invitations (id),
        CONSTRAINT participations_one_per_user_key UNIQUE (challenge_id, user_id),
        CONSTRAINT participations_shape_check CHECK (
            (status = 'COMPLETED') = (completed_at IS NOT NULL) AND (status = 'LEFT') = (left_at IS NOT NULL))
    )""",
    "CREATE INDEX participations_event_match_idx ON challenge.participations (tenant_id, user_id, habit_id)",
    "CREATE INDEX participations_leaderboard_idx ON challenge.participations (challenge_id, progress DESC)",
    r"""CREATE TABLE challenge.progress_ledger (
        participation_id uuid NOT NULL REFERENCES challenge.participations (id) ON DELETE CASCADE,
        occurrence_id uuid NOT NULL,
        challenge_id uuid NOT NULL,
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        local_date date NOT NULL,
        state_version integer NOT NULL CHECK (state_version >= 1),
        status text NOT NULL CHECK (status IN ('DONE', 'MISSED')),
        counted boolean NOT NULL,
        completed_at timestamptz,
        reason text NOT NULL CHECK (reason IN ('COUNTED', 'BEFORE_JOIN', 'NOT_DONE')),
        last_event_id uuid NOT NULL,
        updated_at timestamptz NOT NULL,
        PRIMARY KEY (participation_id, occurrence_id),
        CONSTRAINT ledger_counted_shape_check CHECK (NOT counted OR (status = 'DONE' AND completed_at IS NOT NULL))
    )""",
    r"""CREATE TABLE challenge.processed_events (
        event_id uuid PRIMARY KEY,
        consumer text NOT NULL,
        payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
        outcome text NOT NULL,
        processed_at timestamptz NOT NULL
    )""",
    r"""CREATE TABLE challenge.inbox (
        id bigserial PRIMARY KEY,
        event_id uuid NOT NULL UNIQUE,
        tenant_id uuid NOT NULL,
        user_id uuid,
        habit_id uuid,
        event_type text NOT NULL,
        envelope jsonb NOT NULL,
        payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
        status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'DONE', 'DEAD')),
        attempts integer NOT NULL DEFAULT 0,
        next_attempt_at timestamptz NOT NULL DEFAULT now(),
        last_error text,
        received_at timestamptz NOT NULL DEFAULT now(),
        processed_at timestamptz
    )""",
    "CREATE INDEX inbox_pending_idx ON challenge.inbox (id) WHERE status = 'PENDING'",
    # ---- integrity triggers -----------------------------------------------------------------------
    r"""CREATE FUNCTION challenge.participations_guard() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            IF NEW.challenge_id <> OLD.challenge_id OR NEW.tenant_id <> OLD.tenant_id
               OR NEW.user_id <> OLD.user_id OR NEW.habit_id <> OLD.habit_id
               OR NEW.joined_at <> OLD.joined_at OR NEW.freeze_at <> OLD.freeze_at
               OR NEW.timezone <> OLD.timezone THEN
                RAISE EXCEPTION 'participation identity is immutable' USING ERRCODE = 'HL340';
            END IF;
            IF OLD.status = 'LEFT' AND NEW.status <> 'LEFT'
               OR OLD.status = 'COMPLETED' AND NEW.status = 'ACTIVE' THEN
                RAISE EXCEPTION 'invalid participation transition' USING ERRCODE = 'HL341';
            END IF;
            RETURN NEW;
        END $$""",
    "CREATE TRIGGER participations_guard BEFORE UPDATE ON challenge.participations "
    "FOR EACH ROW EXECUTE FUNCTION challenge.participations_guard()",
    r"""CREATE FUNCTION challenge.ledger_guard() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            IF NEW.state_version < OLD.state_version THEN
                RAISE EXCEPTION 'an older state version can never replace a newer one' USING ERRCODE = 'HL342';
            END IF;
            RETURN NEW;
        END $$""",
    "CREATE TRIGGER ledger_guard BEFORE UPDATE ON challenge.progress_ledger "
    "FOR EACH ROW EXECUTE FUNCTION challenge.ledger_guard()",
    r"""CREATE FUNCTION challenge.challenges_guard() RETURNS trigger LANGUAGE plpgsql AS
        $$ BEGIN
            IF (NEW.target_value <> OLD.target_value OR NEW.starts_on <> OLD.starts_on
                OR NEW.ends_on <> OLD.ends_on OR NEW.visibility <> OLD.visibility)
               AND EXISTS (SELECT 1 FROM challenge.participations p WHERE p.challenge_id = OLD.id) THEN
                RAISE EXCEPTION 'challenge rules are locked once participants joined' USING ERRCODE = 'HL308';
            END IF;
            IF OLD.status = 'CANCELLED' AND NEW.status <> 'CANCELLED' THEN
                RAISE EXCEPTION 'a cancelled challenge cannot be reopened' USING ERRCODE = 'HL309';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END $$""",
    "CREATE TRIGGER challenges_guard BEFORE UPDATE ON challenge.challenges "
    "FOR EACH ROW EXECUTE FUNCTION challenge.challenges_guard()",
    # ---- row-level security ------------------------------------------------------------------------
    *[
        stmt
        for t in TABLES
        for stmt in (
            f"ALTER TABLE challenge.{t} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE challenge.{t} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY migrator_all ON challenge.{t} FOR ALL TO migrator USING (true) WITH CHECK (true)",
        )
    ],
    "CREATE POLICY tenant_select ON challenge.communities FOR SELECT TO svc_challenge "
    "USING (tenant_id = challenge.ctx_tenant())",
    "CREATE POLICY tenant_select ON challenge.community_members FOR SELECT TO svc_challenge "
    "USING (tenant_id = challenge.ctx_tenant())",
    "CREATE POLICY owner_select ON challenge.participations FOR SELECT TO svc_challenge "
    "USING (tenant_id = challenge.ctx_tenant() AND user_id = challenge.ctx_user())",
    "CREATE POLICY owner_select ON challenge.progress_ledger FOR SELECT TO svc_challenge "
    "USING (tenant_id = challenge.ctx_tenant() AND user_id = challenge.ctx_user())",
    "CREATE POLICY party_select ON challenge.invitations FOR SELECT TO svc_challenge "
    "USING (owner_tenant_id = challenge.ctx_tenant() AND (invitee_user_id = challenge.ctx_user() "
    "OR inviter_id = challenge.ctx_user() OR challenge.ctx_role() = 'TENANT_ADMIN'))",
    # ---- internal helpers (not callable by any runtime role) --------------------------------------
    r"""CREATE FUNCTION challenge._can_manage(p_challenge uuid) RETURNS boolean LANGUAGE sql STABLE AS
        $$ SELECT EXISTS (SELECT 1 FROM challenge.challenges c WHERE c.id = p_challenge
              AND c.owner_tenant_id = challenge.ctx_tenant()
              AND (c.created_by = challenge.ctx_user() OR challenge.ctx_role() = 'TENANT_ADMIN')) $$""",
    r"""CREATE FUNCTION challenge._can_see(p_challenge uuid, p_now timestamptz) RETURNS boolean
        LANGUAGE sql STABLE AS
        $$ SELECT EXISTS (SELECT 1 FROM challenge.challenges c WHERE c.id = p_challenge AND (
              c.visibility = 'PUBLIC'
              OR challenge._can_manage(c.id)
              OR EXISTS (SELECT 1 FROM challenge.participations p WHERE p.challenge_id = c.id
                         AND p.user_id = challenge.ctx_user() AND p.tenant_id = challenge.ctx_tenant())
              OR EXISTS (SELECT 1 FROM challenge.invitations i WHERE i.challenge_id = c.id
                         AND i.invitee_user_id = challenge.ctx_user()
                         AND i.owner_tenant_id = challenge.ctx_tenant()
                         AND i.status = 'PENDING' AND i.expires_at > p_now))) $$""",
    f"""CREATE FUNCTION challenge._enroll(p_challenge uuid, p_habit uuid, p_alias text, p_tz text,
        p_now timestamptz, p_invitation uuid) RETURNS uuid {D} AS
        $$
        DECLARE c challenge.challenges%ROWTYPE; v_id uuid;
        BEGIN
            SELECT * INTO c FROM challenge.challenges WHERE id = p_challenge FOR SHARE;
            IF c.status <> 'ACTIVE' THEN RAISE EXCEPTION 'challenge is cancelled' USING ERRCODE = 'HL309'; END IF;
            -- joining is allowed through the final challenge day, judged in the participant's own time zone
            IF (p_now AT TIME ZONE p_tz)::date > c.ends_on THEN
                RAISE EXCEPTION 'the challenge has ended' USING ERRCODE = 'HL315';
            END IF;
            IF EXISTS (SELECT 1 FROM challenge.participations
                        WHERE challenge_id = c.id AND user_id = challenge.ctx_user()) THEN
                RAISE EXCEPTION 'already participating' USING ERRCODE = 'HL316';
            END IF;
            -- freeze = the last eligible occurrence's late-correction deadline: the start of the day after
            -- ends_on in the participant's zone plus exactly 24 ELAPSED hours (ADR-016)
            INSERT INTO challenge.participations (challenge_id, tenant_id, user_id, habit_id, display_alias,
                timezone, joined_at, freeze_at, invitation_id)
            VALUES (c.id, challenge.ctx_tenant(), challenge.ctx_user(), p_habit, p_alias, p_tz, p_now,
                    ((c.ends_on + 1)::timestamp AT TIME ZONE p_tz) + interval '24 hours', p_invitation)
            RETURNING id INTO v_id;
            RETURN v_id;
        END $$""",
    # ---- communities --------------------------------------------------------------------------------
    f"""CREATE FUNCTION challenge.create_community(p_name text, p_description text, p_now timestamptz)
        RETURNS uuid {D} AS
        $$
        DECLARE v_id uuid;
        BEGIN
            PERFORM challenge.require_ctx();
            BEGIN
                INSERT INTO challenge.communities (tenant_id, name, description, created_by, created_at)
                VALUES (challenge.ctx_tenant(), p_name, p_description, challenge.ctx_user(), p_now)
                RETURNING id INTO v_id;
            EXCEPTION WHEN unique_violation THEN
                RAISE EXCEPTION 'a community with this name exists' USING ERRCODE = 'HL302';
            END;
            INSERT INTO challenge.community_members (community_id, tenant_id, user_id, role, joined_at)
            VALUES (v_id, challenge.ctx_tenant(), challenge.ctx_user(), 'OWNER', p_now);
            RETURN v_id;
        END $$""",
    f"""CREATE FUNCTION challenge.join_community(p_id uuid, p_now timestamptz) RETURNS void {D} AS
        $$
        BEGIN
            PERFORM challenge.require_ctx();
            IF NOT EXISTS (SELECT 1 FROM challenge.communities WHERE id = p_id AND tenant_id = challenge.ctx_tenant()) THEN
                RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304';
            END IF;
            INSERT INTO challenge.community_members (community_id, tenant_id, user_id, role, joined_at)
            VALUES (p_id, challenge.ctx_tenant(), challenge.ctx_user(), 'MEMBER', p_now)
            ON CONFLICT DO NOTHING;
        END $$""",
    f"""CREATE FUNCTION challenge.leave_community(p_id uuid) RETURNS void {D} AS
        $$
        DECLARE v_role text;
        BEGIN
            PERFORM challenge.require_ctx();
            SELECT role INTO v_role FROM challenge.community_members
             WHERE community_id = p_id AND user_id = challenge.ctx_user() AND tenant_id = challenge.ctx_tenant();
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF v_role = 'OWNER' THEN RAISE EXCEPTION 'the owner cannot leave' USING ERRCODE = 'HL305'; END IF;
            DELETE FROM challenge.community_members WHERE community_id = p_id AND user_id = challenge.ctx_user();
        END $$""",
    f"""CREATE FUNCTION challenge.remove_community_member(p_id uuid, p_user uuid) RETURNS void {D} AS
        $$
        DECLARE v_role text;
        BEGIN
            PERFORM challenge.require_ctx();
            IF NOT EXISTS (SELECT 1 FROM challenge.communities WHERE id = p_id AND tenant_id = challenge.ctx_tenant()) THEN
                RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304';
            END IF;
            IF challenge.ctx_role() <> 'TENANT_ADMIN' AND NOT EXISTS (
                SELECT 1 FROM challenge.community_members WHERE community_id = p_id
                   AND user_id = challenge.ctx_user() AND role = 'OWNER') THEN
                RAISE EXCEPTION 'only the community owner or a tenant administrator may remove members'
                    USING ERRCODE = 'HL307';
            END IF;
            SELECT role INTO v_role FROM challenge.community_members WHERE community_id = p_id AND user_id = p_user;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF v_role = 'OWNER' THEN RAISE EXCEPTION 'the owner cannot be removed' USING ERRCODE = 'HL305'; END IF;
            DELETE FROM challenge.community_members WHERE community_id = p_id AND user_id = p_user;
        END $$""",
    # ---- challenges -----------------------------------------------------------------------------------
    f"""CREATE FUNCTION challenge.create_challenge(p_name text, p_description text, p_visibility text,
        p_target integer, p_starts date, p_ends date, p_community uuid, p_now timestamptz)
        RETURNS uuid {D} AS
        $$
        DECLARE v_id uuid;
        BEGIN
            PERFORM challenge.require_ctx();
            IF p_ends < (p_now AT TIME ZONE 'UTC')::date - 1 THEN
                RAISE EXCEPTION 'a challenge cannot end in the past' USING ERRCODE = 'HL301';
            END IF;
            IF p_community IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM challenge.community_members m WHERE m.community_id = p_community
                   AND m.user_id = challenge.ctx_user() AND m.tenant_id = challenge.ctx_tenant()) THEN
                RAISE EXCEPTION 'community not found' USING ERRCODE = 'HL304';
            END IF;
            INSERT INTO challenge.challenges (owner_tenant_id, created_by, community_id, name, description,
                visibility, target_value, starts_on, ends_on, created_at, updated_at)
            VALUES (challenge.ctx_tenant(), challenge.ctx_user(), p_community, p_name, p_description,
                    p_visibility, p_target, p_starts, p_ends, p_now, p_now)
            RETURNING id INTO v_id;
            RETURN v_id;
        END $$""",
    f"""CREATE FUNCTION challenge.update_challenge(p_id uuid, p_fields jsonb, p_now timestamptz)
        RETURNS void {D} AS
        $$
        DECLARE c challenge.challenges%ROWTYPE; v_locked boolean;
        BEGIN
            PERFORM challenge.require_ctx();
            IF NOT challenge._can_see(p_id, p_now) THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF NOT challenge._can_manage(p_id) THEN
                RAISE EXCEPTION 'only the creator or a tenant administrator may change a challenge' USING ERRCODE = 'HL307';
            END IF;
            SELECT * INTO c FROM challenge.challenges WHERE id = p_id FOR UPDATE;
            IF c.status = 'CANCELLED' THEN RAISE EXCEPTION 'challenge is cancelled' USING ERRCODE = 'HL309'; END IF;
            v_locked := EXISTS (SELECT 1 FROM challenge.participations WHERE challenge_id = p_id);
            IF v_locked AND (p_fields ?| ARRAY['target_value','starts_on','ends_on','visibility','community_id']) THEN
                RAISE EXCEPTION 'rules cannot change once participants joined' USING ERRCODE = 'HL308';
            END IF;
            IF p_fields ? 'community_id' AND p_fields->>'community_id' IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM challenge.community_members m WHERE m.community_id = (p_fields->>'community_id')::uuid
                   AND m.user_id = challenge.ctx_user() AND m.tenant_id = challenge.ctx_tenant()) THEN
                RAISE EXCEPTION 'community not found' USING ERRCODE = 'HL304';
            END IF;
            UPDATE challenge.challenges SET
                name = CASE WHEN p_fields ? 'name' THEN p_fields->>'name' ELSE name END,
                description = CASE WHEN p_fields ? 'description' THEN p_fields->>'description' ELSE description END,
                visibility = CASE WHEN p_fields ? 'visibility' THEN p_fields->>'visibility' ELSE visibility END,
                target_value = CASE WHEN p_fields ? 'target_value' THEN (p_fields->>'target_value')::integer ELSE target_value END,
                starts_on = CASE WHEN p_fields ? 'starts_on' THEN (p_fields->>'starts_on')::date ELSE starts_on END,
                ends_on = CASE WHEN p_fields ? 'ends_on' THEN (p_fields->>'ends_on')::date ELSE ends_on END,
                community_id = CASE WHEN p_fields ? 'community_id' THEN (p_fields->>'community_id')::uuid ELSE community_id END,
                updated_at = p_now
             WHERE id = p_id;
        EXCEPTION WHEN check_violation THEN
            RAISE EXCEPTION 'invalid challenge configuration' USING ERRCODE = 'HL301';
        END $$""",
    f"""CREATE FUNCTION challenge.cancel_challenge(p_id uuid, p_now timestamptz) RETURNS void {D} AS
        $$
        BEGIN
            PERFORM challenge.require_ctx();
            IF NOT challenge._can_see(p_id, p_now) THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF NOT challenge._can_manage(p_id) THEN
                RAISE EXCEPTION 'only the creator or a tenant administrator may cancel' USING ERRCODE = 'HL307';
            END IF;
            UPDATE challenge.challenges SET status = 'CANCELLED', cancelled_at = p_now, updated_at = p_now
             WHERE id = p_id AND status = 'ACTIVE';
        END $$""",
    f"""CREATE FUNCTION challenge.list_challenges(p_scope text, p_id uuid, p_community uuid, p_limit integer,
        p_now timestamptz)
        RETURNS TABLE (out_id uuid, out_name text, out_description text, out_visibility text,
            out_target_type text, out_target_value integer, out_starts_on date, out_ends_on date,
            out_status text, out_phase text, out_participant_count bigint, out_community_id uuid,
            out_can_manage boolean, out_my_status text, out_my_invitation_id uuid)
        {D} AS
        $$
        BEGIN
            PERFORM challenge.require_ctx();
            IF p_scope NOT IN ('feed', 'mine', 'public') THEN
                RAISE EXCEPTION 'unknown scope' USING ERRCODE = 'HL301';
            END IF;
            RETURN QUERY
            SELECT s.id, s.name, s.description, s.visibility, s.target_type, s.target_value, s.starts_on,
                   s.ends_on, s.status, s.phase, s.cnt, s.community_id, s.mg, s.my_status, s.my_inv
              FROM (
                SELECT c.id, c.name, c.description, c.visibility, c.target_type, c.target_value, c.starts_on,
                       c.ends_on, c.status, c.community_id, c.created_at,
                       CASE WHEN c.status = 'CANCELLED' THEN 'CANCELLED'
                            WHEN (p_now AT TIME ZONE 'UTC')::date < c.starts_on THEN 'UPCOMING'
                            WHEN (p_now AT TIME ZONE 'UTC')::date <= c.ends_on THEN 'RUNNING'
                            ELSE 'ENDED' END AS phase,
                       (SELECT count(*) FROM challenge.participations x
                         WHERE x.challenge_id = c.id AND x.status <> 'LEFT') AS cnt,
                       (c.owner_tenant_id = challenge.ctx_tenant()
                        AND (c.created_by = challenge.ctx_user() OR challenge.ctx_role() = 'TENANT_ADMIN')) AS mg,
                       p.status AS my_status, i.id AS my_inv
                  FROM challenge.challenges c
                  LEFT JOIN challenge.participations p ON p.challenge_id = c.id
                       AND p.user_id = challenge.ctx_user() AND p.tenant_id = challenge.ctx_tenant()
                  LEFT JOIN challenge.invitations i ON i.challenge_id = c.id
                       AND i.invitee_user_id = challenge.ctx_user() AND i.owner_tenant_id = challenge.ctx_tenant()
                       AND i.status = 'PENDING' AND i.expires_at > p_now
                 WHERE (p_id IS NULL OR c.id = p_id) AND (p_community IS NULL OR c.community_id = p_community)
              ) s
             WHERE (s.visibility = 'PUBLIC' OR s.mg OR s.my_status IS NOT NULL OR s.my_inv IS NOT NULL)
               AND (p_scope = 'feed'
                    OR (p_scope = 'public' AND s.visibility = 'PUBLIC')
                    OR (p_scope = 'mine' AND (s.mg OR s.my_status IS NOT NULL OR s.my_inv IS NOT NULL)))
             ORDER BY s.starts_on DESC, s.created_at DESC, s.id
             LIMIT greatest(1, least(coalesce(p_limit, 50), 100));
        END $$""",
    f"""CREATE FUNCTION challenge.leaderboard(p_challenge uuid, p_limit integer, p_now timestamptz)
        RETURNS TABLE (out_rank bigint, out_alias text, out_progress integer, out_is_me boolean)
        {D} AS
        $$
        BEGIN
            PERFORM challenge.require_ctx();
            IF NOT challenge._can_see(p_challenge, p_now) THEN
                RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304';
            END IF;
            RETURN QUERY
            SELECT rank() OVER (ORDER BY p.progress DESC), p.display_alias, p.progress,
                   (p.user_id = challenge.ctx_user() AND p.tenant_id = challenge.ctx_tenant())
              FROM challenge.participations p
             WHERE p.challenge_id = p_challenge AND p.status <> 'LEFT'
             ORDER BY 1, 2, p.id
             LIMIT greatest(1, least(coalesce(p_limit, 50), 100));
        END $$""",
    # ---- invitations and participation -----------------------------------------------------------------
    f"""CREATE FUNCTION challenge.create_invitation(p_challenge uuid, p_invitee uuid, p_now timestamptz)
        RETURNS TABLE (out_id uuid, out_expires_at timestamptz) {D} AS
        $$
        DECLARE c challenge.challenges%ROWTYPE; v_id uuid; v_exp timestamptz;
        BEGIN
            PERFORM challenge.require_ctx();
            IF NOT challenge._can_see(p_challenge, p_now) THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF NOT challenge._can_manage(p_challenge) THEN
                RAISE EXCEPTION 'only the creator or a tenant administrator may invite' USING ERRCODE = 'HL307';
            END IF;
            SELECT * INTO c FROM challenge.challenges WHERE id = p_challenge FOR UPDATE;
            IF c.visibility <> 'PRIVATE' THEN
                RAISE EXCEPTION 'invitations are for private challenges' USING ERRCODE = 'HL310';
            END IF;
            IF c.status <> 'ACTIVE' THEN RAISE EXCEPTION 'challenge is cancelled' USING ERRCODE = 'HL309'; END IF;
            IF p_invitee = challenge.ctx_user() THEN
                RAISE EXCEPTION 'you cannot invite yourself' USING ERRCODE = 'HL311';
            END IF;
            UPDATE challenge.invitations SET status = 'EXPIRED', decided_at = p_now
             WHERE challenge_id = p_challenge AND invitee_user_id = p_invitee
               AND status = 'PENDING' AND expires_at <= p_now;
            IF EXISTS (SELECT 1 FROM challenge.participations WHERE challenge_id = p_challenge
                        AND user_id = p_invitee AND tenant_id = c.owner_tenant_id) THEN
                RAISE EXCEPTION 'already participating' USING ERRCODE = 'HL312';
            END IF;
            v_exp := p_now + interval '7 days';
            BEGIN
                INSERT INTO challenge.invitations (challenge_id, owner_tenant_id, inviter_id, invitee_user_id,
                    created_at, expires_at)
                VALUES (p_challenge, c.owner_tenant_id, challenge.ctx_user(), p_invitee, p_now, v_exp)
                RETURNING id INTO v_id;
            EXCEPTION WHEN unique_violation THEN
                RAISE EXCEPTION 'already invited' USING ERRCODE = 'HL312';
            END;
            RETURN QUERY SELECT v_id, v_exp;
        END $$""",
    f"""CREATE FUNCTION challenge.decide_invitation(p_id uuid, p_accept boolean, p_habit uuid, p_alias text,
        p_tz text, p_now timestamptz) RETURNS TABLE (out_result text, out_participation_id uuid) {D} AS
        $$
        DECLARE i challenge.invitations%ROWTYPE; v_part uuid;
        BEGIN
            PERFORM challenge.require_ctx();
            SELECT * INTO i FROM challenge.invitations
             WHERE id = p_id AND invitee_user_id = challenge.ctx_user() AND owner_tenant_id = challenge.ctx_tenant()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF i.status <> 'PENDING' THEN RAISE EXCEPTION 'invitation already decided' USING ERRCODE = 'HL313'; END IF;
            IF i.expires_at <= p_now THEN
                UPDATE challenge.invitations SET status = 'EXPIRED', decided_at = p_now WHERE id = i.id;
                RETURN QUERY SELECT 'EXPIRED'::text, NULL::uuid; RETURN;
            END IF;
            IF NOT p_accept THEN
                UPDATE challenge.invitations SET status = 'DECLINED', decided_at = p_now WHERE id = i.id;
                RETURN QUERY SELECT 'DECLINED'::text, NULL::uuid; RETURN;
            END IF;
            v_part := challenge._enroll(i.challenge_id, p_habit, p_alias, p_tz, p_now, i.id);
            UPDATE challenge.invitations SET status = 'ACCEPTED', decided_at = p_now WHERE id = i.id;
            RETURN QUERY SELECT 'ACCEPTED'::text, v_part;
        END $$""",
    f"""CREATE FUNCTION challenge.join_challenge(p_id uuid, p_habit uuid, p_alias text, p_tz text,
        p_now timestamptz) RETURNS uuid {D} AS
        $$
        DECLARE c challenge.challenges%ROWTYPE;
        BEGIN
            PERFORM challenge.require_ctx();
            SELECT * INTO c FROM challenge.challenges WHERE id = p_id;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            -- public: any authenticated user of any tenant; private: only the creator joins without an
            -- invitation (everyone else accepts an invitation, which also fixes the tenant to the owner's)
            IF c.visibility = 'PRIVATE' AND NOT (c.owner_tenant_id = challenge.ctx_tenant()
                                                  AND c.created_by = challenge.ctx_user()) THEN
                RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304';
            END IF;
            RETURN challenge._enroll(p_id, p_habit, p_alias, p_tz, p_now, NULL);
        END $$""",
    f"""CREATE FUNCTION challenge.leave_challenge(p_id uuid, p_now timestamptz) RETURNS void {D} AS
        $$
        DECLARE p challenge.participations%ROWTYPE;
        BEGIN
            PERFORM challenge.require_ctx();
            SELECT * INTO p FROM challenge.participations
             WHERE challenge_id = p_id AND user_id = challenge.ctx_user() AND tenant_id = challenge.ctx_tenant()
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF p.status = 'COMPLETED' THEN
                RAISE EXCEPTION 'a completed participation cannot be left' USING ERRCODE = 'HL317';
            END IF;
            UPDATE challenge.participations SET status = 'LEFT', left_at = coalesce(left_at, p_now) WHERE id = p.id;
        END $$""",
    # ---- local inbox (relay side) -----------------------------------------------------------------------
    f"""CREATE FUNCTION challenge.enqueue_event(p_envelope jsonb, p_now timestamptz)
        RETURNS text {D} AS
        $$
        DECLARE v_id uuid; v_type text; v_hash text; v_existing text; n integer;
        BEGIN
            BEGIN
                v_id := (p_envelope->>'event_id')::uuid; v_type := p_envelope->>'type';
                PERFORM (p_envelope->>'tenant_id')::uuid, (p_envelope->>'occurred_at')::timestamptz;
            EXCEPTION WHEN others THEN
                RAISE EXCEPTION 'malformed event envelope' USING ERRCODE = 'HL334';
            END;
            IF v_id IS NULL OR v_type IS NULL OR jsonb_typeof(p_envelope->'data') <> 'object' THEN
                RAISE EXCEPTION 'malformed event envelope' USING ERRCODE = 'HL334';
            END IF;
            -- routing rule: only the lifecycle events this consumer subscribes to are queued
            IF v_type NOT IN ({SUBSCRIBED}) THEN RETURN 'NOT_SUBSCRIBED'; END IF;
            v_hash := encode(sha256(convert_to(p_envelope::text, 'UTF8')), 'hex');
            INSERT INTO challenge.inbox (event_id, tenant_id, user_id, habit_id, event_type, envelope,
                                         payload_hash, received_at, next_attempt_at)
            VALUES (v_id, (p_envelope->>'tenant_id')::uuid,
                    NULLIF(p_envelope#>>'{{data,user_id}}', '')::uuid, NULLIF(p_envelope#>>'{{data,habit_id}}', '')::uuid,
                    v_type, p_envelope, v_hash, p_now, p_now)
            ON CONFLICT (event_id) DO NOTHING;
            GET DIAGNOSTICS n = ROW_COUNT;
            IF n = 1 THEN RETURN 'ENQUEUED'; END IF;
            SELECT payload_hash INTO v_existing FROM challenge.inbox WHERE event_id = v_id;
            IF v_existing <> v_hash THEN
                RAISE EXCEPTION 'event id reused with a different payload' USING ERRCODE = 'HL330';
            END IF;
            RETURN 'DUPLICATE';
        END $$""",
    # ---- worker side --------------------------------------------------------------------------------------
    f"""CREATE FUNCTION challenge.claim_event(p_now timestamptz)
        RETURNS TABLE (out_id bigint, out_event_id uuid, out_event_type text, out_envelope jsonb, out_attempts integer)
        {D} AS
        $$
        BEGIN
            RETURN QUERY
            SELECT i.id, i.event_id, i.event_type, i.envelope, i.attempts FROM challenge.inbox i
             WHERE i.status = 'PENDING' AND i.next_attempt_at <= p_now
             ORDER BY i.id LIMIT 1 FOR UPDATE SKIP LOCKED;
        END $$""",
    f"""CREATE FUNCTION challenge.fail_event(p_id bigint, p_error text, p_now timestamptz, p_max integer)
        RETURNS integer {D} AS
        $$
        DECLARE v_attempts integer;
        BEGIN
            UPDATE challenge.inbox SET attempts = attempts + 1, last_error = left(coalesce(p_error, 'unknown'), 300),
                   next_attempt_at = p_now + least(300, power(2, attempts + 1)::integer) * interval '1 second',
                   status = CASE WHEN attempts + 1 >= p_max THEN 'DEAD' ELSE status END
             WHERE id = p_id AND status = 'PENDING' RETURNING attempts INTO v_attempts;
            RETURN v_attempts;
        END $$""",
    f"""CREATE FUNCTION challenge.dead_letter_event(p_id bigint, p_reason text, p_now timestamptz)
        RETURNS void {D} AS
        $$
        BEGIN
            UPDATE challenge.inbox SET status = 'DEAD', last_error = left(coalesce(p_reason, 'unknown'), 300),
                   processed_at = p_now, attempts = attempts + 1
             WHERE id = p_id AND status = 'PENDING';
        END $$""",
    f"""CREATE FUNCTION challenge.apply_activity_event(p_inbox_id bigint, p_now timestamptz)
        RETURNS TABLE (out_outcome text, out_affected integer) {D} AS
        $$
        DECLARE ib challenge.inbox%ROWTYPE; d jsonb; v_type text; v_status text; v_version integer;
                v_occ uuid; v_habit uuid; v_user uuid; v_local date; v_completed timestamptz;
                v_occurred timestamptz; v_existing text; pr record; l challenge.progress_ledger%ROWTYPE;
                v_counted boolean; v_reason text; v_prog integer; v_affected integer := 0;
        BEGIN
            SELECT * INTO ib FROM challenge.inbox WHERE id = p_inbox_id FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE = 'HL304'; END IF;
            IF ib.status <> 'PENDING' THEN RETURN QUERY SELECT 'ALREADY_PROCESSED'::text, 0; RETURN; END IF;
            INSERT INTO challenge.processed_events (event_id, consumer, payload_hash, outcome, processed_at)
            VALUES (ib.event_id, 'challenge-progress', ib.payload_hash, 'PENDING', p_now)
            ON CONFLICT (event_id) DO NOTHING;
            IF NOT FOUND THEN
                SELECT payload_hash INTO v_existing FROM challenge.processed_events WHERE event_id = ib.event_id;
                IF v_existing <> ib.payload_hash THEN
                    RAISE EXCEPTION 'event id reused with a different payload' USING ERRCODE = 'HL330';
                END IF;
                UPDATE challenge.inbox SET status = 'DONE', processed_at = p_now WHERE id = ib.id;
                RETURN QUERY SELECT 'DUPLICATE'::text, 0; RETURN;
            END IF;
            d := ib.envelope->'data'; v_type := ib.envelope->>'type';
            IF (ib.envelope->>'version')::integer IS DISTINCT FROM 1 THEN
                RAISE EXCEPTION 'unsupported schema version' USING ERRCODE = 'HL331';
            END IF;
            v_status := d->>'status';
            IF v_status NOT IN ('DONE', 'MISSED')
               OR (v_type IN ('activity.occurrence.completed', 'activity.occurrence.corrected') AND v_status <> 'DONE')
               OR (v_type = 'activity.occurrence.missed' AND v_status <> 'MISSED') THEN
                RAISE EXCEPTION 'event type and state disagree' USING ERRCODE = 'HL332';
            END IF;
            v_version := (d->>'state_version')::integer; v_occ := (d->>'occurrence_id')::uuid;
            v_habit := (d->>'habit_id')::uuid; v_user := (d->>'user_id')::uuid;
            v_local := (d->>'local_date')::date; v_completed := NULLIF(d->>'completed_at', '')::timestamptz;
            v_occurred := (ib.envelope->>'occurred_at')::timestamptz;
            IF v_version IS NULL OR v_version < 1 OR v_occ IS NULL OR v_habit IS NULL OR v_user IS NULL
               OR v_local IS NULL OR (v_status = 'DONE' AND v_completed IS NULL) THEN
                RAISE EXCEPTION 'incomplete occurrence state' USING ERRCODE = 'HL332';
            END IF;
            FOR pr IN
                SELECT p.id, p.joined_at, p.freeze_at, p.status, p.progress, p.finalized_at,
                       c.id AS cid, c.target_value, c.starts_on, c.ends_on, c.status AS cstatus
                  FROM challenge.participations p JOIN challenge.challenges c ON c.id = p.challenge_id
                 WHERE p.tenant_id = ib.tenant_id AND p.user_id = v_user AND p.habit_id = v_habit
                   AND p.status IN ('ACTIVE', 'COMPLETED')
                 ORDER BY p.id FOR UPDATE OF p
            LOOP
                -- eligibility uses BUSINESS timestamps, never the delivery time: the occurrence's local date
                -- inside the inclusive window, and a state change committed no later than the freeze instant
                CONTINUE WHEN pr.cstatus <> 'ACTIVE' OR v_local < pr.starts_on OR v_local > pr.ends_on
                              OR v_occurred > pr.freeze_at;
                SELECT * INTO l FROM challenge.progress_ledger
                 WHERE participation_id = pr.id AND occurrence_id = v_occ;
                IF FOUND THEN
                    IF v_version < l.state_version THEN CONTINUE; END IF;  -- stale: a newer state is recorded
                    IF v_version = l.state_version THEN
                        IF l.status IS DISTINCT FROM v_status OR l.completed_at IS DISTINCT FROM v_completed THEN
                            RAISE EXCEPTION 'two different states claim the same version' USING ERRCODE = 'HL333';
                        END IF;
                        CONTINUE;  -- already applied
                    END IF;
                END IF;
                v_counted := v_status = 'DONE' AND v_completed >= pr.joined_at;
                v_reason := CASE WHEN v_counted THEN 'COUNTED' WHEN v_status = 'DONE' THEN 'BEFORE_JOIN' ELSE 'NOT_DONE' END;
                INSERT INTO challenge.progress_ledger (participation_id, occurrence_id, challenge_id, tenant_id,
                    user_id, local_date, state_version, status, counted, completed_at, reason, last_event_id, updated_at)
                VALUES (pr.id, v_occ, pr.cid, ib.tenant_id, v_user, v_local, v_version, v_status, v_counted,
                        v_completed, v_reason, ib.event_id, p_now)
                ON CONFLICT (participation_id, occurrence_id) DO UPDATE SET
                    state_version = EXCLUDED.state_version, status = EXCLUDED.status, counted = EXCLUDED.counted,
                    completed_at = EXCLUDED.completed_at, reason = EXCLUDED.reason,
                    last_event_id = EXCLUDED.last_event_id, updated_at = EXCLUDED.updated_at;
                -- progress is DERIVED from the ledger, never incremented
                SELECT count(*) INTO v_prog FROM challenge.progress_ledger WHERE participation_id = pr.id AND counted;
                UPDATE challenge.participations SET
                    progress = v_prog,
                    status = CASE WHEN status = 'ACTIVE' AND v_prog >= pr.target_value THEN 'COMPLETED' ELSE status END,
                    completed_at = CASE WHEN status = 'ACTIVE' AND v_prog >= pr.target_value THEN v_completed ELSE completed_at END,
                    reconciled_at = CASE WHEN finalized_at IS NOT NULL AND v_prog <> progress THEN p_now ELSE reconciled_at END
                 WHERE id = pr.id;
                v_affected := v_affected + 1;
            END LOOP;
            UPDATE challenge.processed_events SET outcome = CASE WHEN v_affected > 0 THEN 'APPLIED' ELSE 'NO_CHANGE' END
             WHERE event_id = ib.event_id;
            UPDATE challenge.inbox SET status = 'DONE', processed_at = p_now, last_error = NULL WHERE id = ib.id;
            RETURN QUERY SELECT CASE WHEN v_affected > 0 THEN 'APPLIED' ELSE 'NO_CHANGE' END::text, v_affected;
        END $$""",
    f"""CREATE FUNCTION challenge.finalize_participations(p_now timestamptz, p_grace_seconds integer)
        RETURNS integer {D} AS
        $$
        DECLARE n integer;
        BEGIN
            -- a participation is finalized when its freeze instant (plus a small relay-lag allowance) has
            -- passed AND no queued event is still waiting for that participant's habit. An event committed
            -- before the freeze but delivered later is still applied (see apply_activity_event) and marks the
            -- participation as reconciled.
            UPDATE challenge.participations p SET finalized_at = p_now
             WHERE p.finalized_at IS NULL AND p.status IN ('ACTIVE', 'COMPLETED')
               AND p.freeze_at + make_interval(secs => p_grace_seconds) <= p_now
               AND NOT EXISTS (SELECT 1 FROM challenge.inbox i WHERE i.status = 'PENDING'
                                AND i.tenant_id = p.tenant_id AND i.user_id = p.user_id AND i.habit_id = p.habit_id);
            GET DIAGNOSTICS n = ROW_COUNT;
            RETURN n;
        END $$""",
    f"""CREATE FUNCTION challenge.worker_status() RETURNS TABLE (out_pending bigint, out_dead bigint, out_done bigint)
        {D} AS
        $$
        BEGIN
            RETURN QUERY SELECT count(*) FILTER (WHERE status = 'PENDING'), count(*) FILTER (WHERE status = 'DEAD'),
                                count(*) FILTER (WHERE status = 'DONE') FROM challenge.inbox;
        END $$""",
    # ---- privileges ----------------------------------------------------------------------------------------------
    "REVOKE ALL ON ALL TABLES IN SCHEMA challenge FROM PUBLIC",
    "REVOKE ALL ON ALL SEQUENCES IN SCHEMA challenge FROM PUBLIC",
    "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA challenge FROM PUBLIC",
    *[
        f"GRANT SELECT ON challenge.{t} TO svc_challenge"
        for t in ("communities", "community_members", "participations", "progress_ledger", "invitations")
    ],
    *[
        f"GRANT EXECUTE ON FUNCTION challenge.{f} TO svc_challenge"
        for f in (
            "ctx_tenant()",
            "ctx_user()",
            "ctx_role()",
            "create_community(text, text, timestamptz)",
            "join_community(uuid, timestamptz)",
            "leave_community(uuid)",
            "remove_community_member(uuid, uuid)",
            "create_challenge(text, text, text, integer, date, date, uuid, timestamptz)",
            "update_challenge(uuid, jsonb, timestamptz)",
            "cancel_challenge(uuid, timestamptz)",
            "list_challenges(text, uuid, uuid, integer, timestamptz)",
            "leaderboard(uuid, integer, timestamptz)",
            "create_invitation(uuid, uuid, timestamptz)",
            "decide_invitation(uuid, boolean, uuid, text, text, timestamptz)",
            "join_challenge(uuid, uuid, text, text, timestamptz)",
            "leave_challenge(uuid, timestamptz)",
        )
    ],
    "GRANT EXECUTE ON FUNCTION challenge.enqueue_event(jsonb, timestamptz) TO svc_relay",
    *[
        f"GRANT EXECUTE ON FUNCTION challenge.{f} TO svc_challenge_worker"
        for f in (
            "claim_event(timestamptz)",
            "fail_event(bigint, text, timestamptz, integer)",
            "dead_letter_event(bigint, text, timestamptz)",
            "apply_activity_event(bigint, timestamptz)",
            "finalize_participations(timestamptz, integer)",
            "worker_status()",
        )
    ],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    op.execute(
        sa.text(
            "DO $$ DECLARE r record; BEGIN FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'challenge' LOOP "
            "EXECUTE 'DROP FUNCTION IF EXISTS ' || r.sig || ' CASCADE'; END LOOP; END $$"
        )
    )
    for t in reversed(TABLES):
        op.execute(sa.text(f"DROP TABLE IF EXISTS challenge.{t} CASCADE"))
