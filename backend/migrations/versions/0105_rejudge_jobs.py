"""Persist rejudge jobs, their evaluation receipts and the compensation policy."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0105_rejudge_jobs"
down_revision = "0104_agent_mcp_settings"

ORIGINAL_BINDING = (
    "(rejudge_operation_id IS NULL) = (rejudge_actor_id IS NULL) "
    "AND (rejudge_operation_id IS NULL OR submission_id IS NOT NULL) "
    "AND (submission_id IS NOT NULL OR is_current)"
)


def upgrade():
    op.create_table(
        "rejudge_jobs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("trigger", sa.String(24), nullable=False),
        sa.Column("filters", JSONB, nullable=False),
        sa.Column("target_version_id", sa.Uuid, sa.ForeignKey("problem_versions.id")),
        sa.Column("scope", sa.String(20)),
        sa.Column("system_submission_id", sa.Uuid, sa.ForeignKey("submissions.id"), unique=True),
        sa.Column("created_by", sa.Uuid, sa.ForeignKey("accounts.id")),
        sa.Column("reason", sa.String(400), nullable=False),
        sa.Column("total_count", sa.Integer, nullable=False),
        sa.Column("enqueued_count", sa.Integer, nullable=False),
        sa.Column("completed_count", sa.Integer, nullable=False),
        sa.Column("skipped_count", sa.Integer, nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatch_after", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "trigger IN ('manual_single','manual_batch',"
            "'auto_problem_version','auto_system_error')",
            name="trigger",
        ),
        sa.CheckConstraint("status IN ('queued','running','completed','cancelled')", name="status"),
        sa.CheckConstraint(
            "completed_count BETWEEN 0 AND enqueued_count AND skipped_count >= 0 "
            "AND enqueued_count + skipped_count <= total_count",
            name="progress",
        ),
        sa.CheckConstraint(
            "(trigger = 'auto_system_error') = (system_submission_id IS NOT NULL) "
            "AND (trigger = 'auto_system_error') = (created_by IS NULL) "
            "AND (trigger = 'auto_problem_version') = (target_version_id IS NOT NULL) "
            "AND (target_version_id IS NULL AND scope IS NULL OR "
            "target_version_id IS NOT NULL AND scope IS NOT NULL "
            "AND scope IN ('all','accepted_only','non_accepted_only'))",
            name="trigger_binding",
        ),
    )
    op.create_index("ix_rejudge_jobs_created", "rejudge_jobs", ["created_at", "id"])
    op.create_index(
        "ix_rejudge_jobs_dispatch",
        "rejudge_jobs",
        ["dispatch_after", "id"],
        postgresql_where=sa.text(
            "status IN ('queued','running') AND enqueued_count + skipped_count < total_count"
        ),
    )
    op.create_table(
        "rejudge_targets",
        sa.Column("job_id", sa.Uuid, sa.ForeignKey("rejudge_jobs.id"), primary_key=True),
        sa.Column("submission_id", sa.Uuid, sa.ForeignKey("submissions.id"), primary_key=True),
        sa.Column(
            "original_evaluation_id", sa.Uuid, sa.ForeignKey("evaluations.id"), nullable=False
        ),
        sa.Column("evaluation_id", sa.Uuid, sa.ForeignKey("evaluations.id"), unique=True),
        sa.Column("finished", sa.Boolean, server_default=sa.false(), nullable=False),
        sa.Column("skipped", sa.Boolean, server_default=sa.false(), nullable=False),
        sa.CheckConstraint(
            "(NOT finished OR evaluation_id IS NOT NULL) "
            "AND (NOT skipped OR evaluation_id IS NULL)",
            name="progress",
        ),
    )
    op.create_index(
        "ix_rejudge_targets_waiting",
        "rejudge_targets",
        ["job_id", "submission_id"],
        postgresql_where=sa.text("evaluation_id IS NULL AND NOT skipped"),
    )
    op.create_index(
        "ix_rejudge_targets_inflight",
        "rejudge_targets",
        ["evaluation_id"],
        postgresql_where=sa.text("evaluation_id IS NOT NULL AND NOT finished"),
    )
    op.create_table(
        "rejudge_settings",
        sa.Column("id", sa.SmallInteger, primary_key=True, autoincrement=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("updated_by", sa.Uuid, sa.ForeignKey("accounts.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute("INSERT INTO rejudge_settings (id, enabled) VALUES (1, false)")
    op.execute("GRANT SELECT, INSERT, UPDATE ON rejudge_jobs, rejudge_targets TO kf_oj_platform")
    op.execute("GRANT SELECT, UPDATE ON rejudge_settings TO kf_oj_platform")
    op.execute("GRANT INSERT(max_attempts) ON evaluations TO kf_oj_platform")

    op.drop_constraint(
        "fk_evaluations_submission_id_submissions", "evaluations", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_evaluations_submission_id_submissions",
        "evaluations",
        "submissions",
        ["submission_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_evaluations_problem_version_id_problem_versions",
        "evaluations",
        "problem_versions",
        ["problem_version_id"],
        ["id"],
    )
    op.drop_constraint(op.f("ck_evaluations_rejudge_binding"), "evaluations", type_="check")
    op.create_check_constraint(
        op.f("ck_evaluations_rejudge_binding"),
        "evaluations",
        "(rejudge_operation_id IS NOT NULL OR rejudge_actor_id IS NULL) "
        "AND (rejudge_operation_id IS NULL OR submission_id IS NOT NULL) "
        "AND (submission_id IS NOT NULL OR is_current)",
    )
    op.execute("""
        CREATE FUNCTION check_evaluation_problem_version() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NEW.submission_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.submissions AS s
                JOIN public.problem_versions AS p ON p.problem_id = s.problem_id
                WHERE s.id = NEW.submission_id AND p.id = NEW.problem_version_id
                  AND p.published_at IS NOT NULL
                  AND (NEW.rejudge_operation_id IS NOT NULL OR s.problem_version_id = p.id)
            ) THEN
                RAISE EXCEPTION 'invalid evaluation problem version' USING ERRCODE = '23503';
            END IF;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER evaluation_problem_version
        BEFORE INSERT OR UPDATE OF submission_id, problem_version_id, rejudge_operation_id
        ON evaluations FOR EACH ROW EXECUTE FUNCTION check_evaluation_problem_version()
    """)
    op.create_index(
        "ix_evaluations_rejudge_system_errors",
        "evaluations",
        ["updated_at", "id"],
        postgresql_where=sa.text(
            "submission_id IS NOT NULL AND is_current AND verdict = 'system_error' "
            "AND state IN ('finished','failed','cancelled')"
        ),
    )


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM evaluations e JOIN submissions s ON s.id = e.submission_id
                WHERE e.problem_version_id <> s.problem_version_id
                   OR (e.rejudge_operation_id IS NOT NULL AND e.rejudge_actor_id IS NULL)
            ) THEN
                RAISE EXCEPTION 'Cannot downgrade with new-version or automatic retry history';
            END IF;
        END $$;
    """)
    op.execute("REVOKE INSERT(max_attempts) ON evaluations FROM kf_oj_platform")
    op.drop_index("ix_evaluations_rejudge_system_errors", table_name="evaluations")
    op.execute("DROP TRIGGER evaluation_problem_version ON evaluations")
    op.execute("DROP FUNCTION check_evaluation_problem_version()")
    op.drop_constraint(op.f("ck_evaluations_rejudge_binding"), "evaluations", type_="check")
    op.create_check_constraint(
        op.f("ck_evaluations_rejudge_binding"), "evaluations", ORIGINAL_BINDING
    )
    op.drop_constraint(
        "fk_evaluations_problem_version_id_problem_versions", "evaluations", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_evaluations_submission_id_submissions", "evaluations", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_evaluations_submission_id_submissions",
        "evaluations",
        "submissions",
        ["submission_id", "problem_version_id"],
        ["id", "problem_version_id"],
    )
    op.drop_table("rejudge_settings")
    op.drop_table("rejudge_targets")
    op.drop_table("rejudge_jobs")
