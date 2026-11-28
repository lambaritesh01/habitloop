"""Restricted read-only export of Challenge state for rebuilding the Analytics projection (Phase 3E).

Revision ID: 0004
Revises: 0003

Executable only by ``svc_analytics_operator`` (no table privileges). Rows carry the same fields as the lifecycle events and
the row's ``entity_version``, so a rebuild applies through the same versioned, idempotent projector as live events. No alias,
e-mail or free text is exported. Progress is the Challenge Service's own authoritative value; Analytics never recomputes it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

D = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, challenge, pg_temp"
EXPORTS = (
    "export_challenges(uuid, integer)",
    "export_participations(uuid)",
    "export_user_participations(uuid, uuid)",
)
PART = """jsonb_build_object('participation_id', p.id, 'challenge_id', p.challenge_id,
        'owner_tenant_id', c.owner_tenant_id, 'tenant_id', p.tenant_id, 'user_id', p.user_id,
        'habit_id', p.habit_id, 'visibility', c.visibility, 'target_value', c.target_value,
        'status', p.status, 'progress', p.progress, 'joined_at', p.joined_at,
        'completed_at', p.completed_at, 'finalized_at', p.finalized_at,
        'reconciled', p.reconciled_at IS NOT NULL, 'entity_version', p.entity_version)"""

STATEMENTS = [
    f"""CREATE FUNCTION challenge.export_challenges(p_after uuid, p_limit integer)
        RETURNS TABLE (out_challenge jsonb, out_status text) {D} AS
        $$
        BEGIN
            IF p_limit < 1 OR p_limit > 500 THEN
                RAISE EXCEPTION 'limit must be 1..500' USING ERRCODE = 'HL334';
            END IF;
            RETURN QUERY
            SELECT jsonb_build_object('challenge_id', c.id, 'owner_tenant_id', c.owner_tenant_id,
                       'visibility', c.visibility, 'target_value', c.target_value, 'starts_on', c.starts_on,
                       'ends_on', c.ends_on, 'community_id', c.community_id, 'cancelled_at', c.cancelled_at,
                       'entity_version', c.entity_version), c.status
              FROM challenge.challenges c WHERE p_after IS NULL OR c.id > p_after ORDER BY c.id LIMIT p_limit;
        END $$""",
    f"""CREATE FUNCTION challenge.export_participations(p_challenge uuid)
        RETURNS TABLE (out_participation jsonb) {D} AS
        $$
        BEGIN
            RETURN QUERY SELECT {PART} FROM challenge.participations p
                          JOIN challenge.challenges c ON c.id = p.challenge_id
                         WHERE p.challenge_id = p_challenge ORDER BY p.id;
        END $$""",
    f"""CREATE FUNCTION challenge.export_user_participations(p_tenant uuid, p_user uuid)
        RETURNS TABLE (out_participation jsonb) {D} AS
        $$
        BEGIN
            RETURN QUERY SELECT {PART} FROM challenge.participations p
                          JOIN challenge.challenges c ON c.id = p.challenge_id
                         WHERE p.tenant_id = p_tenant AND p.user_id = p_user ORDER BY p.id;
        END $$""",
    *[f"REVOKE ALL ON FUNCTION challenge.{f} FROM PUBLIC" for f in EXPORTS],
    *[f"GRANT EXECUTE ON FUNCTION challenge.{f} TO svc_analytics_operator" for f in EXPORTS],
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(sa.text(statement))


def downgrade() -> None:
    for f in EXPORTS:
        op.execute(sa.text(f"DROP FUNCTION challenge.{f}"))
