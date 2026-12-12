"""Separate publishing and bounded rejudge dispatch from API authority."""

from alembic import op

revision = "0118_outbox_role"
down_revision = "0117_contest_self_tests"
branch_labels = depends_on = None

# Keep column grants reversible. Rejudging reads immutable manifest metadata,
# never artifact bytes, account secrets, self-test transcripts or final reports.
PRIVILEGES = (
    "USAGE ON SCHEMA public",
    "SELECT, INSERT(id,evaluation_id), UPDATE(failures,next_attempt_at,locked_until,"
    "lock_owner,delivered_at,last_error_code) ON outbox",
    "SELECT(id,submission_id,self_test_id,problem_version_id,is_current,priority,state,"
    "verdict,dead_lettered_at,updated_at), INSERT(id,submission_id,problem_version_id,"
    "rejudge_actor_id,rejudge_operation_id,priority,max_attempts), "
    "UPDATE(is_current) ON evaluations",
    "SELECT(id,account_id,problem_id,problem_version_id,language,source_digest,contest_key) "
    "ON submissions",
    "SELECT(id,account_id) ON self_tests",
    "SELECT(key,format) ON scheduled_contests",
    "SELECT ON problems,problem_versions,problem_cases,artifacts,rejudge_settings",
    "SELECT, INSERT, UPDATE(enqueued_count,completed_count,skipped_count,status,dispatch_after) "
    "ON rejudge_jobs",
    "SELECT, INSERT, UPDATE(evaluation_id,finished,skipped) ON rejudge_targets",
)


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='kf_oj_outbox') THEN
                CREATE ROLE kf_oj_outbox NOLOGIN;
            ELSIF EXISTS (SELECT FROM pg_roles r WHERE r.rolname='kf_oj_outbox' AND
                (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication
                 OR rolbypassrls OR EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid))) THEN
                RAISE EXCEPTION 'unsafe existing outbox role';
            END IF;
        END $$
    """)
    for privilege in PRIVILEGES:
        op.execute(f"GRANT {privilege} TO kf_oj_outbox")


def downgrade() -> None:
    for privilege in PRIVILEGES:
        op.execute(f"REVOKE {privilege} FROM kf_oj_outbox")
