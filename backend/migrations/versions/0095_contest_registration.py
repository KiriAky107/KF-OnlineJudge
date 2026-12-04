"""Add contest registration modes, roster timestamps and temporary accounts."""

import sqlalchemy as sa
from alembic import op

revision = "0095_contest_registration"
down_revision = "0094_contest_system"

OWNER = "kf_oj_identity_authority_owner"
DISABLE = "public.kf_disable_contest_accounts(text,text)"


def _session_check(expiration: str):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.kf_lock_agent_session(
            owner uuid, epoch bigint, proof text)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
            PERFORM 1 FROM public.accounts AS a
            WHERE a.id=owner AND a.enabled AND a.authorization_version=epoch {expiration}
            FOR SHARE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM public.sessions AS s
            WHERE s.account_id=owner AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp()
                AND encode(sha256(convert_to(s.token_hash, 'UTF8')), 'hex')=proof
            FOR SHARE;
            RETURN FOUND;
        END
        $$
    """)


def upgrade():
    op.add_column(
        "scheduled_contests",
        sa.Column("registration_mode", sa.String(21), server_default="open", nullable=False),
    )
    op.add_column("scheduled_contests", sa.Column("password_ciphertext", sa.Text))
    op.create_check_constraint(
        "registration_mode",
        "scheduled_contests",
        "registration_mode IN ('open', 'password', 'contest_accounts_only')",
    )
    op.create_check_constraint(
        "registration_password",
        "scheduled_contests",
        "(registration_mode = 'password') = (password_ciphertext IS NOT NULL)",
    )
    op.execute(
        "GRANT UPDATE (registration_mode, password_ciphertext) ON scheduled_contests "
        "TO kf_oj_platform"
    )
    op.add_column(
        "accounts",
        sa.Column(
            "contest_temp_key",
            sa.String(80),
            sa.ForeignKey("scheduled_contests.key"),
        ),
    )
    op.add_column("accounts", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "contest_expiration", "accounts", "(contest_temp_key IS NULL) = (expires_at IS NULL)"
    )
    op.create_index(
        "ix_accounts_contest_temp_key",
        "accounts",
        ["contest_temp_key"],
        postgresql_where=sa.text("contest_temp_key IS NOT NULL"),
    )
    op.execute("GRANT INSERT (contest_temp_key, expires_at) ON accounts TO kf_oj_platform")
    op.add_column("contest_entrants", sa.Column("registered_at", sa.DateTime(timezone=True)))
    op.alter_column("contest_entrants", "registered_at", server_default=sa.func.clock_timestamp())

    _session_check("AND (a.expires_at IS NULL OR a.expires_at>clock_timestamp())")
    op.execute(f"GRANT SELECT(contest_temp_key, expires_at) ON accounts TO {OWNER}")
    op.execute("""
        CREATE FUNCTION public.kf_disable_contest_accounts(proof text, contest text)
        RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        DECLARE disabled integer;
        BEGIN
            UPDATE public.identity_authority_guard SET generation=generation+1 WHERE id=1;
            IF NOT EXISTS (
                SELECT 1 FROM public.accounts a JOIN public.sessions s ON s.account_id=a.id
                WHERE a.is_administrator AND a.enabled AND s.token_hash=proof
                    AND (a.expires_at IS NULL OR a.expires_at>clock_timestamp())
                    AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp()
                FOR SHARE OF a,s
            ) THEN RAISE insufficient_privilege; END IF;
            UPDATE public.accounts SET enabled=false WHERE contest_temp_key=contest AND enabled;
            GET DIAGNOSTICS disabled=ROW_COUNT;
            RETURN disabled;
        END
        $$
    """)
    op.execute(f"GRANT CREATE ON SCHEMA public TO {OWNER}")
    op.execute(f"ALTER FUNCTION {DISABLE} OWNER TO {OWNER}")
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {OWNER}")
    op.execute(f"REVOKE ALL ON FUNCTION {DISABLE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {DISABLE} TO kf_oj_platform")


def downgrade():
    op.execute(f"DROP FUNCTION {DISABLE}")
    _session_check("")
    op.drop_column("contest_entrants", "registered_at")
    op.drop_index("ix_accounts_contest_temp_key", table_name="accounts")
    op.drop_constraint("contest_expiration", "accounts", type_="check")
    op.drop_column("accounts", "expires_at")
    op.drop_column("accounts", "contest_temp_key")
    op.drop_constraint("registration_password", "scheduled_contests", type_="check")
    op.drop_constraint("registration_mode", "scheduled_contests", type_="check")
    op.drop_column("scheduled_contests", "password_ciphertext")
    op.drop_column("scheduled_contests", "registration_mode")
