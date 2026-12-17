"""Audited node commands and Coordinator-only diagnostic reservations."""

from alembic import op

revision = "0126_node_commands"
down_revision = "0125_router_health"
branch_labels = depends_on = None


def upgrade():
    op.execute("""ALTER TABLE judge_node_sessions ADD poll_id uuid, ADD poll_until timestamptz""")
    op.execute("""GRANT UPDATE(poll_id,poll_until) ON judge_node_sessions TO kf_oj_platform""")
    op.execute("GRANT SELECT(telemetry) ON judge_node_sessions TO kf_oj_coordinator")
    op.execute("""CREATE TABLE judge_node_commands (
        command_id uuid PRIMARY KEY, node_id uuid NOT NULL, session_epoch bigint NOT NULL,
        command_seq bigint NOT NULL CHECK(command_seq>0),
        actor_id uuid NOT NULL REFERENCES accounts(id), reason varchar(200) NOT NULL,
        command jsonb NOT NULL, status varchar(16) NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL,
        expires_at timestamptz NOT NULL, diagnostic jsonb, expected_expiry timestamptz,
        started_at timestamptz,
        stopped_at timestamptz, cleanup_requested_at timestamptz,
        FOREIGN KEY(node_id,session_epoch) REFERENCES judge_node_sessions(node_id,epoch),
        CONSTRAINT uq_judge_node_commands_node_id UNIQUE(node_id,session_epoch,command_seq),
        CHECK(stopped_at IS NULL OR started_at IS NOT NULL),
        CHECK(status IN ('accepted','delivered','running','succeeded','failed','rejected',
            'expired','unknown')))""")
    op.execute("""CREATE UNIQUE INDEX uq_exclusive_diagnostic ON judge_node_commands(node_id)
        WHERE started_at IS NOT NULL AND stopped_at IS NULL""")
    op.execute("CREATE INDEX ix_node_audit_time ON judge_node_audit(node_id,created_at)")
    op.execute("""REVOKE ALL ON judge_node_commands FROM PUBLIC,kf_oj_platform,
        kf_oj_learning_worker,kf_oj_coordinator""")
    op.execute("""GRANT SELECT, INSERT(command_id,node_id,session_epoch,command_seq,actor_id,
            reason,command,status,created_at,updated_at,expires_at,diagnostic,expected_expiry),
        UPDATE(status,updated_at,diagnostic) ON judge_node_commands TO kf_oj_platform""")
    op.execute("""GRANT SELECT(command_id,node_id,session_epoch,command_seq,command,status,
        expected_expiry,expires_at,started_at,stopped_at,cleanup_requested_at),
        UPDATE(started_at,stopped_at,cleanup_requested_at)
        ON judge_node_commands TO kf_oj_coordinator""")
    # Block every dispatch path, including a new session or policy while proof is missing.
    op.execute("ALTER VIEW judge_router_capacity RENAME TO judge_router_health")
    op.execute("""CREATE VIEW judge_router_capacity AS
        SELECT h.node_id,h.session_epoch,policy_revision,max_concurrency,safe_slots,quota,
            reservations,inflight,pair_busy,occupied_slots,free_helpers,free_cpu,free_memory,
            CASE WHEN d.command_id IS NULL THEN blocked_by ELSE 'diagnostic_busy' END AS blocked_by,
            CASE WHEN d.command_id IS NULL THEN ready_slots ELSE 0 END AS ready_slots,
            CASE WHEN d.command_id IS NULL THEN free_slots ELSE 0 END AS free_slots,
            health_revision,circuit,open_until,probe_id,last_reset,failures,last_grant,recovery,
            health_score,d.command_id AS diagnostic_id
        FROM judge_router_health h LEFT JOIN judge_node_commands d
          ON h.node_id=d.node_id AND d.started_at IS NOT NULL AND d.stopped_at IS NULL""")
    op.execute("GRANT SELECT ON judge_router_capacity TO kf_oj_platform,kf_oj_coordinator")


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM judge_node_commands)
        THEN RAISE EXCEPTION 'Drain diagnostics and archive commands first'; END IF;
    END $$""")
    op.execute("DROP VIEW judge_router_capacity")
    op.execute("ALTER VIEW judge_router_health RENAME TO judge_router_capacity")
    op.execute("DROP INDEX ix_node_audit_time")
    op.execute("DROP TABLE judge_node_commands")
    op.execute("REVOKE SELECT(telemetry) ON judge_node_sessions FROM kf_oj_coordinator")
    op.execute("ALTER TABLE judge_node_sessions DROP poll_id, DROP poll_until")
