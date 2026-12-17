"""Central matching, bounded routing samples and coordinator-owned circuit state."""

from alembic import op

revision = "0125_router_health"
down_revision = "0124_dynamic_router"
branch_labels = depends_on = None


def upgrade():
    op.execute("""ALTER TABLE judge_router ADD strategy text NOT NULL DEFAULT 'observe'
        CHECK(strategy IN ('observe','score','fair','immediate'))""")
    op.execute("GRANT UPDATE(strategy) ON judge_router TO kf_oj_platform")
    op.execute("""ALTER TABLE judge_attempts ADD health_event text,
        ADD health_at timestamptz, ADD route_class text, ADD granted_at timestamptz,
        ADD CONSTRAINT ck_health_event CHECK ((health_at IS NULL)=(health_event IS NULL)
           AND health_event IN ('clean','neutral','sandbox_unavailable','cleanup_failed',
             'grant_unacked','acked_no_stage','renew_lost','shared'))""")
    op.execute("""GRANT UPDATE(health_event,health_at) ON judge_attempts TO kf_oj_coordinator""")
    op.execute("""CREATE INDEX ix_route_samples ON judge_attempts(worker_id,route_class,health_at)
        WHERE health_event='clean' AND ack_at IS NOT NULL""")
    op.execute("""CREATE INDEX ix_route_failures ON judge_attempts(health_at,worker_id)
        WHERE health_event IN ('grant_unacked','acked_no_stage','renew_lost','shared')""")
    op.execute("""CREATE TABLE judge_node_health (
        node_id uuid PRIMARY KEY REFERENCES judge_nodes(node_id),
        revision bigint NOT NULL DEFAULT 1 CHECK(revision>0),
        failures integer NOT NULL DEFAULT 0 CHECK(failures>=0),
        open_until timestamptz,
        cooldown integer NOT NULL DEFAULT 30 CHECK(cooldown BETWEEN 30 AND 300),
        probe_id uuid REFERENCES judge_attempts(id),
        recovery integer NOT NULL DEFAULT 0 CHECK(recovery BETWEEN 0 AND 2),
        last_grant timestamptz,
        last_reset uuid,
        CHECK(probe_id IS NULL OR open_until IS NOT NULL))""")
    op.execute("""REVOKE ALL ON judge_node_health FROM PUBLIC,kf_oj_platform,
        kf_oj_learning_worker,kf_oj_coordinator""")
    op.execute("GRANT SELECT,INSERT,UPDATE ON judge_node_health TO kf_oj_coordinator")
    # Existing dynamic grants can finish after a rolling upgrade.
    op.execute("""INSERT INTO judge_node_health(node_id)
        SELECT DISTINCT worker_id FROM judge_attempts WHERE session_epoch IS NOT NULL
          AND cleanup_complete IS DISTINCT FROM true""")
    op.execute("""CREATE UNIQUE INDEX uq_router_action ON judge_node_audit(request_id)
        WHERE action IN ('reset_circuit','strategy')""")
    op.execute("""CREATE VIEW judge_reset_requests AS
        SELECT request_id,node_id,epoch,details->'command' AS command FROM judge_node_audit
        WHERE action='reset_circuit' AND actor_id IS NOT NULL""")
    op.execute("GRANT SELECT ON judge_reset_requests TO kf_oj_coordinator")
    op.execute("ALTER VIEW judge_router_capacity RENAME TO judge_router_resources")
    op.execute("""CREATE VIEW judge_router_capacity AS
        WITH health AS (
          SELECT b.*,h.last_grant,h.open_until,h.probe_id,h.last_reset,
            coalesce(h.revision,1) AS health_revision,
            coalesce(h.failures,0) AS failures,coalesce(h.recovery,0) AS recovery,
            CASE WHEN h.open_until>statement_timestamp() THEN 'open'
                 WHEN h.open_until IS NOT NULL THEN 'half_open'
                 ELSE 'closed' END AS circuit,
            coalesce((SELECT sum(
                CASE WHEN a.health_event='grant_unacked' THEN 0.1 ELSE 0.2 END *
                power(0.5::float8,extract(epoch FROM statement_timestamp()-a.health_at)/120))
              FROM judge_attempts a WHERE a.worker_id=b.node_id
              AND a.health_event IN ('grant_unacked','acked_no_stage','renew_lost')
              AND a.health_at>statement_timestamp()-interval '5 minutes'),0) AS lease_penalty
          FROM judge_router_resources b LEFT JOIN judge_node_health h USING(node_id)
        ), limits AS (
          SELECT *,CASE WHEN circuit='open' THEN 0
                WHEN circuit='half_open' THEN
                  CASE WHEN probe_id IS NULL AND reservations=0 THEN least(1,ready_slots)
                       ELSE 0 END
                ELSE ready_slots END AS available
          FROM health
        )
        SELECT node_id,session_epoch,policy_revision,max_concurrency,safe_slots,quota,
          reservations,inflight,pair_busy,occupied_slots,free_helpers,free_cpu,free_memory,
          coalesce(blocked_by,CASE WHEN circuit='open' THEN 'circuit_open'
            WHEN circuit='half_open' AND available=0 THEN 'probe_busy' END) AS blocked_by,
          available AS ready_slots,least(available,free_slots) AS free_slots,
          health_revision,circuit,open_until,probe_id,last_reset,failures,last_grant,recovery,
          (100*(1-least(0.8,lease_penalty+0.1*failures))*
            CASE WHEN recovery=1 THEN 0.5 WHEN recovery=2 THEN 0.75 ELSE 1 END)::float8
            AS health_score FROM limits""")
    op.execute("GRANT SELECT ON judge_router_capacity TO kf_oj_platform,kf_oj_coordinator")


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM judge_node_health WHERE open_until IS NOT NULL)
          OR EXISTS (SELECT FROM judge_attempts WHERE session_epoch IS NOT NULL
             AND cleanup_complete IS DISTINCT FROM true)
          OR EXISTS (SELECT FROM judge_node_audit WHERE action IN ('reset_circuit','strategy'))
          THEN RAISE EXCEPTION 'Drain reservations and archive routing controls first';
        END IF;
    END $$""")
    op.execute("DROP VIEW judge_router_capacity,judge_reset_requests")
    op.execute("ALTER VIEW judge_router_resources RENAME TO judge_router_capacity")
    op.execute("DROP INDEX uq_router_action")
    op.execute("DROP TABLE judge_node_health")
    op.execute("""ALTER TABLE judge_attempts DROP health_event,DROP health_at,
        DROP route_class,DROP granted_at""")
    op.execute("ALTER TABLE judge_router DROP strategy")
