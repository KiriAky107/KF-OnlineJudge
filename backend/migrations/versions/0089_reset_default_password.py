"""Apply and audit an administrator password reset with session revocation."""

from alembic import op

revision = "0089_reset_default_password"
down_revision = "0088_carousel_images"

OWNER = "kf_oj_identity_authority_owner"
RESET = "public.kf_reset_account_password(text,uuid,text,bytea)"


def upgrade():
    op.execute(f"GRANT UPDATE(password_hash) ON accounts TO {OWNER}")
    op.execute(f"GRANT SELECT, UPDATE(password_ciphertext) ON identity_batch_settings TO {OWNER}")
    op.execute("""
        CREATE FUNCTION public.kf_reset_account_password(
            proof text,target uuid,hashed text,expected_ciphertext bytea
        ) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$
        DECLARE actor uuid; ciphertext bytea;
        BEGIN
            UPDATE public.identity_authority_guard SET generation=generation+1 WHERE id=1;
            SELECT a.id INTO actor FROM public.accounts a
                JOIN public.sessions s ON s.account_id=a.id
                WHERE a.role='super_admin' AND a.enabled AND s.token_hash=proof
                AND s.expires_at>clock_timestamp() AND s.revoked_at IS NULL FOR SHARE OF a,s;
            IF actor IS NULL THEN RAISE insufficient_privilege; END IF;
            IF actor=target THEN
                RAISE EXCEPTION 'cannot reset own password' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.accounts WHERE id=target FOR UPDATE;
            IF NOT FOUND THEN RAISE no_data_found; END IF;
            SELECT password_ciphertext INTO ciphertext FROM public.identity_batch_settings
                WHERE id=1 FOR SHARE;
            IF ciphertext IS DISTINCT FROM expected_ciphertext THEN RETURN false; END IF;
            UPDATE public.accounts SET password_hash=hashed WHERE id=target;
            UPDATE public.sessions SET revoked_at=clock_timestamp()
                WHERE account_id=target AND revoked_at IS NULL;
            INSERT INTO public.identity_account_changes(actor_id,account_id,previous,current)
                VALUES(actor,target,'{}','{"action":"reset_default_password"}');
            RETURN true;
        END $$
    """)
    op.execute(f"GRANT CREATE ON SCHEMA public TO {OWNER}")
    op.execute(f"ALTER FUNCTION {RESET} OWNER TO {OWNER}")
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {OWNER}")
    op.execute(f"REVOKE ALL ON FUNCTION {RESET} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {RESET} TO kf_oj_platform")


def downgrade():
    op.execute(f"DROP FUNCTION {RESET}")
    op.execute(
        f"REVOKE SELECT, UPDATE(password_ciphertext) ON identity_batch_settings FROM {OWNER}"
    )
    op.execute(f"REVOKE UPDATE(password_hash) ON accounts FROM {OWNER}")
