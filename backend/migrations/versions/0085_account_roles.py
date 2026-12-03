"""Tiered account authority with serialized, authenticated and audited changes."""

import sqlalchemy as sa
from alembic import op

revision = "0085_account_roles"
down_revision = "0084_batch_accounts"
owner = "kf_oj_identity_authority_owner"
edit = "public.kf_edit_account(text,uuid,text,boolean,boolean)"


def upgrade():
    op.add_column(
        "accounts", sa.Column("role", sa.String(16), nullable=False, server_default="user")
    )
    op.add_column(
        "accounts", sa.Column("muted", sa.Boolean, nullable=False, server_default="false")
    )
    op.execute("UPDATE accounts SET role='super_admin' WHERE is_administrator")
    op.create_check_constraint(
        "role",
        "accounts",
        "role IN ('user','problem_admin','admin','super_admin') "
        "AND is_administrator = (role IN ('admin','super_admin'))",
    )
    op.execute("REVOKE UPDATE(enabled) ON accounts FROM kf_oj_platform")
    op.execute(f"GRANT SELECT(role,muted), UPDATE(role,muted) ON accounts TO {owner}")
    op.execute(f"GRANT SELECT(token_hash,expires_at) ON sessions TO {owner}")
    op.execute("""
        CREATE TABLE identity_account_changes (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(), created_at timestamptz NOT NULL
                DEFAULT clock_timestamp(), actor_id uuid NOT NULL REFERENCES accounts,
            account_id uuid NOT NULL REFERENCES accounts,
            previous jsonb NOT NULL, current jsonb NOT NULL
        )
    """)
    op.execute(f"GRANT INSERT ON identity_account_changes TO {owner}")
    op.execute("""
        CREATE FUNCTION public.kf_sync_account_role() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
            IF TG_OP='UPDATE' AND NEW.role IS DISTINCT FROM OLD.role THEN
                NEW.is_administrator := NEW.role IN ('admin','super_admin');
            ELSIF TG_OP='UPDATE' AND NEW.is_administrator IS DISTINCT FROM OLD.is_administrator THEN
                NEW.role := CASE WHEN NEW.is_administrator THEN 'super_admin' ELSE 'user' END;
            ELSIF TG_OP='INSERT' AND NEW.is_administrator AND NEW.role='user' THEN
                NEW.role := 'super_admin';
            ELSE NEW.is_administrator := NEW.role IN ('admin','super_admin');
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER kf_account_00_role BEFORE INSERT OR UPDATE ON accounts FOR EACH ROW
        EXECUTE FUNCTION public.kf_sync_account_role()
    """)
    op.execute("""
        CREATE FUNCTION public.kf_protect_super_admin() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
            IF OLD.role='super_admin' AND OLD.enabled AND
               (TG_OP='DELETE' OR NEW.role<>'super_admin' OR NOT NEW.enabled) AND
               (SELECT count(*) FROM public.accounts WHERE role='super_admin' AND enabled)<=1 THEN
                RAISE EXCEPTION 'last active super administrator' USING ERRCODE='23514';
            END IF;
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            IF NEW.authorization_version=OLD.authorization_version AND
               NEW.role<>OLD.role THEN
                NEW.authorization_version := OLD.authorization_version+1;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER kf_protect_super_admin BEFORE UPDATE OR DELETE ON accounts FOR EACH ROW
        EXECUTE FUNCTION public.kf_protect_super_admin()
    """)
    op.execute("DROP TRIGGER kf_revoke_authority_sessions ON accounts")
    op.execute("""
        CREATE TRIGGER kf_revoke_authority_sessions AFTER UPDATE ON accounts FOR EACH ROW
        WHEN (OLD.enabled<>NEW.enabled)
        EXECUTE FUNCTION public.kf_revoke_authority_sessions()
    """)
    # Operator CLI grants retain their historical forced logout. A web role change
    # advances the authorization epoch and the next live request reads the new role.
    op.execute("""
        CREATE TRIGGER kf_revoke_operator_sessions AFTER UPDATE OF is_administrator ON accounts
        FOR EACH ROW WHEN (OLD.is_administrator<>NEW.is_administrator AND OLD.enabled=NEW.enabled)
        EXECUTE FUNCTION public.kf_revoke_authority_sessions()
    """)
    op.execute("""
        CREATE FUNCTION public.kf_edit_account(proof text,target uuid,new_role text,
            disabled boolean,new_muted boolean) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$
        DECLARE actor uuid; old_row record; new_row record;
        BEGIN
            UPDATE public.identity_authority_guard SET generation=generation+1 WHERE id=1;
            SELECT a.id INTO actor FROM public.accounts a
                JOIN public.sessions s ON s.account_id=a.id
                WHERE a.role='super_admin' AND a.enabled AND s.token_hash=proof
                AND s.expires_at>clock_timestamp() AND s.revoked_at IS NULL FOR SHARE OF a,s;
            IF actor IS NULL THEN RAISE insufficient_privilege; END IF;
            SELECT a.role,NOT a.enabled AS disabled,a.muted INTO STRICT old_row
                FROM public.accounts a WHERE a.id=target FOR UPDATE;
            IF actor=target AND (new_role<>'super_admin' OR disabled) THEN
                RAISE EXCEPTION 'cannot demote or disable self' USING ERRCODE='23514';
            END IF;
            UPDATE public.accounts a SET role=coalesce(new_role,a.role),
                enabled=coalesce(NOT disabled,a.enabled),muted=coalesce(new_muted,a.muted)
                WHERE a.id=target RETURNING a.role,NOT a.enabled AS disabled,a.muted INTO new_row;
            IF old_row IS DISTINCT FROM new_row THEN
                INSERT INTO public.identity_account_changes(actor_id,account_id,previous,current)
                    VALUES(actor,target,to_jsonb(old_row),to_jsonb(new_row));
            END IF;
        END $$
    """)
    op.execute(f"GRANT CREATE ON SCHEMA public TO {owner}")
    for signature in (edit, "public.kf_protect_super_admin()"):
        op.execute(f"ALTER FUNCTION {signature} OWNER TO {owner}")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {owner}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {edit} TO kf_oj_platform")
    _reserved("role IN ('problem_admin','admin','super_admin')")


def _reserved(allowed):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.kf_lock_reserved_maintenance(actor uuid,epoch bigint)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM public.accounts WHERE id=actor AND enabled AND
                {allowed} AND authorization_version=epoch FOR SHARE) THEN
                RAISE EXCEPTION 'problem maintenance required' USING ERRCODE='42501';
            END IF;
        END $$
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM identity_account_changes) OR
               EXISTS (SELECT 1 FROM accounts WHERE muted OR role IN ('problem_admin','admin')) THEN
                RAISE EXCEPTION 'cannot discard account authority history';
            END IF;
        END $$
    """)
    _reserved("is_administrator")
    op.execute(f"DROP FUNCTION {edit}")
    op.execute("DROP TRIGGER kf_revoke_operator_sessions ON accounts")
    op.execute("DROP TRIGGER kf_revoke_authority_sessions ON accounts")
    op.execute("""
        CREATE TRIGGER kf_revoke_authority_sessions AFTER UPDATE ON accounts FOR EACH ROW
        EXECUTE FUNCTION public.kf_revoke_authority_sessions()
    """)
    for trigger, function in (
        ("kf_protect_super_admin", "kf_protect_super_admin"),
        ("kf_account_00_role", "kf_sync_account_role"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON accounts")
        op.execute(f"DROP FUNCTION public.{function}()")
    op.execute(f"REVOKE SELECT(token_hash,expires_at) ON sessions FROM {owner}")
    op.execute("GRANT UPDATE(enabled) ON accounts TO kf_oj_platform")
    op.drop_table("identity_account_changes")
    op.drop_constraint("role", "accounts", type_="check")
    op.drop_column("accounts", "role")
    op.drop_column("accounts", "muted")
