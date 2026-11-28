"""User Service schema: tenants, users (one membership each), tenant invitations, RLS, bootstrap functions.

Revision ID: 0002
Revises: 0001

Security model (all objects owned by the ``migrator`` role, which never runs at request time):
* ``svc_user`` (runtime) owns nothing, has COLUMN-level SELECT (no password_hash / token_hash), may INSERT
  only (tenant_id, token_hash, created_by) into invitations, and has no UPDATE/DELETE anywhere.
* Row-level security is ENABLED and FORCED on every table. Runtime policies are scoped to the
  transaction-local ``app.tenant_id`` and fail closed (no context -> no rows).
* Pre-tenant-context operations (login lookup, registration, invitation redemption) are the ONLY
  SECURITY DEFINER functions, each narrowly scoped, EXECUTE revoked from PUBLIC.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

STATEMENTS = [
    # ---- helper functions used by RLS policies (invoker rights, immutable per statement) -------
    r"""
    CREATE FUNCTION users.current_tenant_id() RETURNS uuid
    LANGUAGE sql STABLE AS
    $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$
    """,
    r"""
    CREATE FUNCTION users.current_user_id() RETURNS uuid
    LANGUAGE sql STABLE AS
    $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$
    """,
    r"""
    CREATE FUNCTION users.current_app_role() RETURNS text
    LANGUAGE sql STABLE AS
    $$ SELECT NULLIF(current_setting('app.role', true), '') $$
    """,
    r"""
    CREATE FUNCTION users.touch_updated_at() RETURNS trigger
    LANGUAGE plpgsql AS
    $$ BEGIN NEW.updated_at := now(); RETURN NEW; END $$
    """,
    # ---- tables --------------------------------------------------------------------------------
    r"""
    CREATE TABLE users.tenants (
        id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        name       text NOT NULL
                   CONSTRAINT tenants_name_check
                   CHECK (char_length(name) BETWEEN 2 AND 80 AND name = btrim(name)),
        slug       text NOT NULL
                   CONSTRAINT tenants_slug_check
                   CHECK (char_length(slug) <= 63 AND slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT tenants_slug_key UNIQUE (slug)
    )
    """,
    # A user row IS the single tenant membership: tenant_id is NOT NULL, a single column, and
    # immutable (trigger below) => exactly one membership per user; many users per tenant.
    r"""
    CREATE TABLE users.users (
        id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id           uuid NOT NULL REFERENCES users.tenants (id) ON DELETE CASCADE,
        email               text NOT NULL
                            CONSTRAINT users_email_check
                            CHECK (char_length(email) <= 254 AND email = btrim(email)
                                   AND email ~ '^[^@\s]+@[^@\s]+[.][^@\s]+$'),
        email_normalized    text GENERATED ALWAYS AS (lower(email)) STORED,
        display_name        text NOT NULL
                            CONSTRAINT users_display_name_check
                            CHECK (char_length(display_name) BETWEEN 2 AND 30
                                   AND display_name !~ '[@\x01-\x1f\x7f]'),
        password_hash       text NOT NULL
                            CONSTRAINT users_password_hash_check
                            CHECK (password_hash LIKE '$argon2id$%'),
        role                text NOT NULL
                            CONSTRAINT users_role_check CHECK (role IN ('TENANT_ADMIN', 'MEMBER')),
        timezone            text NOT NULL
                            CONSTRAINT users_timezone_check
                            CHECK (char_length(timezone) BETWEEN 1 AND 64),
        status              text NOT NULL DEFAULT 'ACTIVE'
                            CONSTRAINT users_status_check CHECK (status IN ('ACTIVE', 'INACTIVE')),
        failed_login_count  integer NOT NULL DEFAULT 0
                            CONSTRAINT users_failed_login_count_check CHECK (failed_login_count >= 0),
        locked_until        timestamptz,
        created_at          timestamptz NOT NULL DEFAULT now(),
        updated_at          timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT users_email_normalized_key UNIQUE (email_normalized),
        CONSTRAINT users_tenant_id_id_key UNIQUE (tenant_id, id)
    )
    """,
    "CREATE INDEX users_tenant_id_idx ON users.users (tenant_id)",
    r"""
    CREATE TABLE users.tenant_invitations (
        id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id   uuid NOT NULL REFERENCES users.tenants (id) ON DELETE CASCADE,
        token_hash  text NOT NULL
                    CONSTRAINT tenant_invitations_token_hash_check CHECK (token_hash ~ '^[0-9a-f]{64}$'),
        created_by  uuid NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT now(),
        expires_at  timestamptz NOT NULL DEFAULT (now() + interval '7 days'),
        redeemed_at timestamptz,
        redeemed_by uuid,
        updated_at  timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT tenant_invitations_token_hash_key UNIQUE (token_hash),
        CONSTRAINT tenant_invitations_expiry_check
            CHECK (expires_at = created_at + interval '7 days'),
        CONSTRAINT tenant_invitations_single_use_check
            CHECK ((redeemed_at IS NULL) = (redeemed_by IS NULL)),
        CONSTRAINT tenant_invitations_redeemed_in_time_check
            CHECK (redeemed_at IS NULL OR redeemed_at <= expires_at),
        CONSTRAINT tenant_invitations_creator_fk
            FOREIGN KEY (tenant_id, created_by) REFERENCES users.users (tenant_id, id),
        CONSTRAINT tenant_invitations_redeemer_fk
            FOREIGN KEY (tenant_id, redeemed_by) REFERENCES users.users (tenant_id, id)
    )
    """,
    "CREATE INDEX tenant_invitations_tenant_id_idx ON users.tenant_invitations (tenant_id)",
    # ---- triggers ------------------------------------------------------------------------------
    *[
        f"CREATE TRIGGER {t}_touch BEFORE UPDATE ON users.{t} "
        "FOR EACH ROW EXECUTE FUNCTION users.touch_updated_at()"
        for t in ("tenants", "users", "tenant_invitations")
    ],
    r"""
    CREATE FUNCTION users.forbid_membership_change() RETURNS trigger
    LANGUAGE plpgsql AS
    $$ BEGIN
        IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
            RAISE EXCEPTION 'a user''s tenant membership is immutable' USING ERRCODE = 'HL010';
        END IF;
        RETURN NEW;
    END $$
    """,
    "CREATE TRIGGER users_membership_immutable BEFORE UPDATE ON users.users "
    "FOR EACH ROW EXECUTE FUNCTION users.forbid_membership_change()",
    # The creator must be a live, active administrator of the SAME tenant (checked in the database,
    # independent of whatever role the caller's token claims).
    r"""
    CREATE FUNCTION users.check_invitation_creator() RETURNS trigger
    LANGUAGE plpgsql AS
    $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM users.users u
                       WHERE u.id = NEW.created_by AND u.tenant_id = NEW.tenant_id
                         AND u.role = 'TENANT_ADMIN' AND u.status = 'ACTIVE') THEN
            RAISE EXCEPTION 'only an active tenant administrator may create invitations'
                USING ERRCODE = 'HL011';
        END IF;
        RETURN NEW;
    END $$
    """,
    "CREATE TRIGGER tenant_invitations_creator_check BEFORE INSERT ON users.tenant_invitations "
    "FOR EACH ROW EXECUTE FUNCTION users.check_invitation_creator()",
    # ---- row-level security (ENABLED + FORCED; migrator-owned functions pass via explicit policy) -
    *[
        stmt
        for t in ("tenants", "users", "tenant_invitations")
        for stmt in (
            f"ALTER TABLE users.{t} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE users.{t} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY migrator_all ON users.{t} FOR ALL TO migrator "
            "USING (true) WITH CHECK (true)",
        )
    ],
    "CREATE POLICY tenant_scope_select ON users.tenants FOR SELECT TO svc_user "
    "USING (id = users.current_tenant_id())",
    "CREATE POLICY tenant_scope_select ON users.users FOR SELECT TO svc_user "
    "USING (tenant_id = users.current_tenant_id())",
    "CREATE POLICY admin_select ON users.tenant_invitations FOR SELECT TO svc_user "
    "USING (tenant_id = users.current_tenant_id() AND users.current_app_role() = 'TENANT_ADMIN')",
    "CREATE POLICY admin_insert ON users.tenant_invitations FOR INSERT TO svc_user "
    "WITH CHECK (tenant_id = users.current_tenant_id() AND created_by = users.current_user_id() "
    "AND users.current_app_role() = 'TENANT_ADMIN' "
    "AND redeemed_at IS NULL AND redeemed_by IS NULL)",
    # ---- least-privilege grants for the runtime role ---------------------------------------------
    "REVOKE ALL ON ALL TABLES IN SCHEMA users FROM svc_user",
    "REVOKE ALL ON ALL TABLES IN SCHEMA users FROM PUBLIC",
    "GRANT SELECT ON users.tenants TO svc_user",
    "GRANT SELECT (id, tenant_id, email, display_name, role, timezone, status, created_at, updated_at) "
    "ON users.users TO svc_user",
    "GRANT SELECT (id, tenant_id, created_by, created_at, expires_at, redeemed_at, redeemed_by) "
    "ON users.tenant_invitations TO svc_user",
    "GRANT INSERT (tenant_id, token_hash, created_by) ON users.tenant_invitations TO svc_user",
    *[
        f"GRANT EXECUTE ON FUNCTION users.{f} TO svc_user"
        for f in ("current_tenant_id()", "current_user_id()", "current_app_role()")
    ],
    # ---- narrowly scoped bootstrap functions (SECURITY DEFINER, owned by migrator) -----------------
    r"""
    CREATE FUNCTION users.auth_get_login(p_email text)
    RETURNS TABLE (out_user_id uuid, out_tenant_id uuid, out_password_hash text, out_role text,
                   out_status text, out_locked_until timestamptz)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, users, pg_temp AS
    $$ SELECT u.id, u.tenant_id, u.password_hash, u.role, u.status, u.locked_until
       FROM users.users u WHERE u.email_normalized = lower(btrim(p_email)) $$
    """,
    r"""
    CREATE FUNCTION users.auth_record_login(p_user_id uuid, p_success boolean) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, users, pg_temp AS
    $$
    DECLARE v_count integer;
    BEGIN
        IF p_success THEN
            UPDATE users.users SET failed_login_count = 0, locked_until = NULL
             WHERE id = p_user_id AND (failed_login_count <> 0 OR locked_until IS NOT NULL);
        ELSE
            -- 5 consecutive failures lock the account for 15 minutes; an expired lock restarts the count.
            UPDATE users.users
               SET failed_login_count = CASE WHEN locked_until IS NOT NULL
                                                  AND locked_until <= clock_timestamp()
                                             THEN 1 ELSE failed_login_count + 1 END
             WHERE id = p_user_id
            RETURNING failed_login_count INTO v_count;
            IF v_count >= 5 THEN
                UPDATE users.users SET locked_until = clock_timestamp() + interval '15 minutes'
                 WHERE id = p_user_id;
            END IF;
        END IF;
    END $$
    """,
    r"""
    CREATE FUNCTION users.register_new_tenant(p_tenant_name text, p_slug text, p_email text,
        p_display_name text, p_password_hash text, p_timezone text)
    RETURNS TABLE (out_tenant_id uuid, out_user_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, users, pg_temp AS
    $$
    DECLARE v_tenant uuid; v_user uuid;
    BEGIN
        INSERT INTO users.tenants (name, slug) VALUES (p_tenant_name, p_slug) RETURNING id INTO v_tenant;
        INSERT INTO users.users (tenant_id, email, display_name, password_hash, role, timezone)
        VALUES (v_tenant, p_email, p_display_name, p_password_hash, 'TENANT_ADMIN', p_timezone)
        RETURNING id INTO v_user;
        RETURN QUERY SELECT v_tenant, v_user;
    END $$
    """,
    r"""
    CREATE FUNCTION users.register_with_invitation(p_token_hash text, p_email text,
        p_display_name text, p_password_hash text, p_timezone text)
    RETURNS TABLE (out_tenant_id uuid, out_user_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, users, pg_temp AS
    $$
    DECLARE v_inv record; v_user uuid;
    BEGIN
        -- Row lock: concurrent redemptions of the same token serialise here.
        SELECT i.id, i.tenant_id, i.expires_at, i.redeemed_at INTO v_inv
          FROM users.tenant_invitations i WHERE i.token_hash = p_token_hash FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'invalid invitation' USING ERRCODE = 'HL001';
        END IF;
        IF v_inv.redeemed_at IS NOT NULL THEN
            RAISE EXCEPTION 'invitation already redeemed' USING ERRCODE = 'HL003';
        END IF;
        IF v_inv.expires_at <= clock_timestamp() THEN
            RAISE EXCEPTION 'invitation expired' USING ERRCODE = 'HL002';
        END IF;
        INSERT INTO users.users (tenant_id, email, display_name, password_hash, role, timezone)
        VALUES (v_inv.tenant_id, p_email, p_display_name, p_password_hash, 'MEMBER', p_timezone)
        RETURNING id INTO v_user;
        UPDATE users.tenant_invitations
           SET redeemed_at = clock_timestamp(), redeemed_by = v_user WHERE id = v_inv.id;
        RETURN QUERY SELECT v_inv.tenant_id, v_user;
    END $$
    """,
    *[
        stmt
        for f in (
            "auth_get_login(text)",
            "auth_record_login(uuid, boolean)",
            "register_new_tenant(text, text, text, text, text, text)",
            "register_with_invitation(text, text, text, text, text)",
        )
        for stmt in (
            f"REVOKE ALL ON FUNCTION users.{f} FROM PUBLIC",
            f"GRANT EXECUTE ON FUNCTION users.{f} TO svc_user",
        )
    ],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    for obj in (
        "FUNCTION users.register_with_invitation(text, text, text, text, text)",
        "FUNCTION users.register_new_tenant(text, text, text, text, text, text)",
        "FUNCTION users.auth_record_login(uuid, boolean)",
        "FUNCTION users.auth_get_login(text)",
        "TABLE users.tenant_invitations",
        "TABLE users.users",
        "TABLE users.tenants",
        "FUNCTION users.check_invitation_creator()",
        "FUNCTION users.forbid_membership_change()",
        "FUNCTION users.touch_updated_at()",
        "FUNCTION users.current_app_role()",
        "FUNCTION users.current_user_id()",
        "FUNCTION users.current_tenant_id()",
    ):
        op.execute(sa.text(f"DROP {obj}"))
