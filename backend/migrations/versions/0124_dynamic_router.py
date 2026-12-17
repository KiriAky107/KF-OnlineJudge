"""Shared capacity projection and session-bound, immutable reservations."""

from alembic import op

revision = "0124_dynamic_router"
down_revision = "0123_worker_registration"
branch_labels = depends_on = None


def upgrade():
    op.execute("""CREATE TABLE judge_router (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        mode text NOT NULL CHECK(mode IN ('compat','shadow','dynamic')),
        revision bigint NOT NULL DEFAULT 1)""")
    op.execute("INSERT INTO judge_router(mode) VALUES ('compat')")
    op.execute("""CREATE FUNCTION switch_judge_router() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          PERFORM pg_advisory_xact_lock(1262907471,0);
          IF (NEW.mode='dynamic') <> (OLD.mode='dynamic') AND EXISTS (
              SELECT FROM judge_attempts WHERE cleanup_complete IS DISTINCT FROM true
          ) THEN RAISE EXCEPTION 'Drain all reservations before changing dispatch mode';
          END IF;
          NEW.revision := OLD.revision + 1;
          RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER judge_router_switch BEFORE UPDATE ON judge_router
        FOR EACH ROW EXECUTE FUNCTION switch_judge_router()""")
    op.execute("""ALTER TABLE judge_nodes
        ADD workload varchar(16) NOT NULL DEFAULT 'any'
            CHECK(workload IN ('any','contest_only','daily_only')),
        ADD allowed_languages jsonb NOT NULL DEFAULT '[]'""")
    op.execute("ALTER TABLE judge_node_audit ADD request_id uuid, ADD details jsonb")
    op.execute("""CREATE UNIQUE INDEX uq_judge_policy_request ON judge_node_audit(request_id)
        WHERE action='policy'""")
    op.execute("""ALTER TABLE judge_attempts
        ADD session_epoch bigint, ADD slot_index integer, ADD claim_request_id uuid,
        ADD capability_digest varchar(64), ADD policy_revision bigint,
        ADD reserved_helpers integer, ADD reserved_cpu_millicores bigint,
        ADD reserved_memory_bytes bigint, ADD ack_at timestamptz,
        ADD last_renew_at timestamptz, ADD first_stage_at timestamptz,
        ADD CONSTRAINT ck_router_reservation CHECK (
            num_nonnulls(session_epoch, slot_index, claim_request_id, capability_digest,
              policy_revision,reserved_helpers,reserved_cpu_millicores,reserved_memory_bytes)=0
            OR (num_nonnulls(session_epoch,slot_index,claim_request_id,capability_digest,
              policy_revision,reserved_helpers,reserved_cpu_millicores,reserved_memory_bytes)=8
              AND node_id IS NOT NULL AND session_epoch>0 AND slot_index BETWEEN 0 AND 63
              AND policy_revision>0 AND capability_digest ~ '^[0-9a-f]{64}$'
              AND reserved_helpers IN (1,2) AND reserved_cpu_millicores>0
              AND reserved_memory_bytes>0))""")
    op.execute("""CREATE UNIQUE INDEX uq_router_request ON judge_attempts
        (worker_id,session_epoch,claim_request_id) WHERE claim_request_id IS NOT NULL""")
    op.execute("""CREATE UNIQUE INDEX uq_router_slot ON judge_attempts(worker_id,slot_index)
        WHERE slot_index IS NOT NULL AND cleanup_complete IS DISTINCT FROM true""")
    # capacity_slots is already validated against both admission generations on registration.
    op.execute("""
        CREATE VIEW judge_router_capacity AS
        WITH capacity AS (
          SELECT n.node_id,n.session_epoch,n.policy_revision,n.max_concurrency,
            CASE WHEN n.resource_template IS NULL THEN 0 ELSE least(
              s.capacity_slots,(n.resource_template#>>'{capabilities,capacity_slots}')::integer,
              (s.snapshot->>'factory_max_runs')::integer,
              (s.snapshot#>>'{resource_budget,cpu_millicores}')::bigint /
                (s.snapshot->>'task_cpu_millicores')::bigint) END AS safe_slots,
            (s.snapshot->>'task_cpu_millicores')::bigint AS quota,
            r.reservations,r.inflight,r.pair_busy,r.occupied_slots,
            CASE WHEN NOT r.unknown_budget THEN greatest(0,
                (s.snapshot->>'factory_max_runs')::integer-r.helpers) END AS free_helpers,
            CASE WHEN NOT r.unknown_budget THEN greatest(0,
                (s.snapshot#>>'{resource_budget,cpu_millicores}')::bigint-r.cpu) END AS free_cpu,
            CASE WHEN NOT r.unknown_budget THEN greatest(0,
                (s.snapshot#>>'{resource_budget,memory_bytes}')::bigint-r.memory)
                END AS free_memory,
            CASE WHEN s.invalidated_at IS NOT NULL THEN 'invalidated'
              WHEN s.heartbeat_at IS NULL OR s.telemetry IS NULL THEN 'unconfirmed'
              WHEN s.heartbeat_at<=statement_timestamp()-interval '15 seconds'
                OR s.heartbeat_at>statement_timestamp() THEN 'stale'
              WHEN n.desired_mode<>'online' THEN n.desired_mode
              WHEN n.drain_requested OR s.telemetry->>'local_draining' IS DISTINCT FROM 'false'
                THEN 'drain'
              WHEN (SELECT mode='dynamic' FROM judge_router)
                AND s.telemetry->>'pull_enabled' IS DISTINCT FROM 'true' THEN 'shadow'
              WHEN n.resource_template IS NULL THEN 'unconfigured'
              WHEN (s.telemetry->>'applied_policy_revision')::bigint IS DISTINCT FROM
                n.policy_revision THEN 'unconfirmed'
              WHEN s.telemetry->>'ready' IS DISTINCT FROM 'true' THEN 'not_ready'
              WHEN r.pending THEN 'cleanup_pending' END AS blocked_by
          FROM judge_nodes n JOIN judge_node_sessions s
            ON s.node_id=n.node_id AND s.epoch=n.session_epoch
          CROSS JOIN LATERAL (
            SELECT count(*) AS reservations,
              count(*) FILTER(WHERE e.current_attempt_id=a.id AND
                e.state IN ('claimed','compiling','running','cancelling')) AS inflight,
              coalesce(bool_or(a.session_epoch IS NULL),false) AS unknown_budget,
              bool_or(a.session_epoch IS DISTINCT FROM n.session_epoch OR
                e.current_attempt_id IS DISTINCT FROM a.id OR e.state='cancelling'
                OR a.revoked_at IS NOT NULL OR a.expires_at<=statement_timestamp()) AS pending,
              coalesce(bool_or(a.reserved_helpers=2),false) AS pair_busy,
              coalesce(array_agg(a.slot_index) FILTER(WHERE a.slot_index IS NOT NULL),
                '{}'::integer[]) AS occupied_slots,
              coalesce(sum(a.reserved_helpers),0) AS helpers,
              coalesce(sum(a.reserved_cpu_millicores),0)::bigint AS cpu,
              coalesce(sum(a.reserved_memory_bytes),0)::bigint AS memory
            FROM judge_attempts a JOIN evaluations e ON e.id=a.evaluation_id
            WHERE a.worker_id=n.node_id AND a.cleanup_complete IS DISTINCT FROM TRUE
          ) r
          WHERE n.control_version=2 AND n.deleted_at IS NULL
        ), eligible AS (
          SELECT *,CASE WHEN blocked_by IS NULL THEN least(safe_slots,max_concurrency)
              ELSE 0 END AS ready_slots FROM capacity
        )
        SELECT *,greatest(0,least(ready_slots-reservations,free_helpers,free_cpu/quota))
            AS free_slots FROM eligible
    """)
    op.execute("""GRANT SELECT ON judge_router,judge_router_capacity
        TO kf_oj_platform,kf_oj_coordinator""")
    op.execute("""GRANT SELECT(node_id,epoch,instance_id,capability_digest,snapshot,
        heartbeat_at,invalidated_at) ON judge_node_sessions TO kf_oj_coordinator""")
    op.execute("""GRANT UPDATE(ack_at,last_renew_at,first_stage_at) ON judge_attempts
        TO kf_oj_coordinator""")


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM judge_attempts WHERE session_epoch IS NOT NULL)
          OR EXISTS (SELECT FROM judge_node_audit WHERE request_id IS NOT NULL)
          OR EXISTS (SELECT FROM judge_router WHERE mode='dynamic') THEN
          RAISE EXCEPTION 'Return to compat and archive dynamic attempts and policy history';
        END IF;
    END $$""")
    op.execute("DROP VIEW judge_router_capacity")
    op.execute("""REVOKE SELECT(node_id,epoch,instance_id,capability_digest,snapshot,
        heartbeat_at,invalidated_at) ON judge_node_sessions FROM kf_oj_coordinator""")
    op.execute("DROP TABLE judge_router")
    op.execute("DROP FUNCTION switch_judge_router()")
    op.execute("ALTER TABLE judge_nodes DROP workload,DROP allowed_languages")
    op.execute("ALTER TABLE judge_node_audit DROP request_id,DROP details")
    op.execute("""ALTER TABLE judge_attempts DROP session_epoch,DROP slot_index,
        DROP claim_request_id,DROP capability_digest,DROP policy_revision,DROP reserved_helpers,
        DROP reserved_cpu_millicores,DROP reserved_memory_bytes,DROP ack_at,
        DROP last_renew_at,DROP first_stage_at""")
