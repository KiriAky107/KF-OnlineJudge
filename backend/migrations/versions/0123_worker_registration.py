"""Keep shadow telemetry and immutable registrations out of legacy readiness."""

from alembic import op

revision = "0123_worker_registration"
down_revision = "0122_rate_windows"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE judge_nodes
            ADD control_version integer NOT NULL DEFAULT 1,
            ADD session_epoch bigint NOT NULL DEFAULT 0,
            ADD desired_mode varchar(16) NOT NULL DEFAULT 'online',
            ADD policy_revision bigint NOT NULL DEFAULT 1,
            ADD weight integer NOT NULL DEFAULT 100,
            ADD trusted_tags jsonb NOT NULL DEFAULT '[]',
            ADD resource_template jsonb,
            ADD CONSTRAINT ck_judge_nodes_control CHECK (
                control_version IN (1,2) AND session_epoch >= 0 AND policy_revision > 0
                AND weight BETWEEN 10 AND 200
                AND desired_mode IN ('online','drain','maintenance','disabled'))
    """)
    op.execute("""UPDATE judge_nodes SET desired_mode =
        CASE WHEN status='disabled' THEN 'disabled' ELSE 'drain' END
        WHERE status='disabled' OR drain_requested""")
    op.execute("""
        CREATE TABLE judge_node_enrollments (
            id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
            ticket_hash varchar(64) NOT NULL
                CONSTRAINT uq_judge_node_enrollments_ticket_hash UNIQUE,
            actor_id uuid NOT NULL REFERENCES accounts(id),
            template jsonb NOT NULL, expires_at timestamptz NOT NULL,
            consumed_at timestamptz, revoked_at timestamptz,
            worker_id uuid REFERENCES judge_nodes(node_id), registration_id uuid,
            CONSTRAINT ck_judge_node_enrollments_binding CHECK (
                ticket_hash ~ '^[0-9a-f]{64}$' AND
                ((consumed_at IS NULL AND worker_id IS NULL AND registration_id IS NULL)
                OR (consumed_at IS NOT NULL AND worker_id IS NOT NULL
                    AND registration_id IS NOT NULL AND revoked_at IS NULL))))
    """)
    op.execute("""
        CREATE TABLE judge_node_sessions (
            node_id uuid REFERENCES judge_nodes(node_id), epoch bigint,
            PRIMARY KEY(node_id, epoch), created_at timestamptz NOT NULL DEFAULT now(),
            instance_id uuid NOT NULL,
            CONSTRAINT uq_judge_node_sessions_node_id UNIQUE(node_id,instance_id),
            registration_id uuid NOT NULL CONSTRAINT uq_judge_node_sessions_registration_id UNIQUE,
            request_digest varchar(64) NOT NULL,
            hostname varchar(253) NOT NULL, region varchar(32) NOT NULL,
            worker_version varchar(64) NOT NULL, capacity_slots integer NOT NULL,
            capability_digest varchar(64) NOT NULL, snapshot jsonb NOT NULL,
            registered_policy_revision bigint NOT NULL, heartbeat_seq bigint NOT NULL DEFAULT 0,
            heartbeat_at timestamptz, telemetry jsonb, invalidated_at timestamptz,
            CONSTRAINT ck_judge_node_sessions_identity CHECK (epoch>0
                AND capacity_slots BETWEEN 1 AND 64 AND heartbeat_seq>=0
                AND capability_digest ~ '^[0-9a-f]{64}$' AND request_digest ~ '^[0-9a-f]{64}$'))
    """)
    op.execute("""
        CREATE TABLE judge_node_audit (
            id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
            actor_id uuid REFERENCES accounts(id),
            enrollment_id uuid REFERENCES judge_node_enrollments(id),
            node_id uuid REFERENCES judge_nodes(node_id), epoch bigint,
            action varchar(24) NOT NULL)
    """)
    op.execute("""REVOKE ALL ON judge_node_enrollments,judge_node_sessions,judge_node_audit
        FROM PUBLIC,kf_oj_coordinator,kf_oj_learning_worker""")
    op.execute("""GRANT SELECT,INSERT ON judge_node_enrollments,judge_node_sessions,
        judge_node_audit TO kf_oj_platform""")
    op.execute("""GRANT UPDATE(consumed_at,revoked_at,worker_id,registration_id)
        ON judge_node_enrollments TO kf_oj_platform""")
    op.execute("""GRANT UPDATE(heartbeat_seq,heartbeat_at,telemetry,invalidated_at)
        ON judge_node_sessions TO kf_oj_platform""")


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM judge_node_audit) OR EXISTS (SELECT FROM judge_node_sessions)
          OR EXISTS (SELECT FROM judge_node_enrollments) THEN
            RAISE EXCEPTION 'Archive registration and audit records before downgrade';
        END IF;
    END $$""")
    for table in ("judge_node_audit", "judge_node_sessions", "judge_node_enrollments"):
        op.drop_table(table)
    op.execute("""ALTER TABLE judge_nodes DROP CONSTRAINT ck_judge_nodes_control,
        DROP control_version, DROP session_epoch, DROP desired_mode, DROP policy_revision,
        DROP weight, DROP trusted_tags, DROP resource_template""")
