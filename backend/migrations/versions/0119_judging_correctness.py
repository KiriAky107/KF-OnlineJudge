"""Bind performance to evaluations and retain round-trip checker scores."""

import sqlalchemy as sa
from alembic import op

revision = "0119_judging_correctness"
down_revision = "0118_outbox_role"
branch_labels = depends_on = None

_TABLE = "evaluation_performance"
_FK = "fk_evaluation_performance_submission_id_submissions"
_UNIQUE = "uq_evaluation_performance_submission_id"


def _performance_trigger(owner):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.kf_trusted_performance() RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, public AS $$
        BEGIN
            IF TG_OP != 'INSERT' THEN
                RAISE EXCEPTION 'final performance is immutable' USING ERRCODE = '23514';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM public.evaluations e
                JOIN public.judge_attempts a ON a.id=e.current_attempt_id AND a.evaluation_id=e.id
                JOIN public.submissions s ON s.id=e.submission_id
                WHERE e.id=NEW.evaluation_id AND e.state='finished' AND e.verdict='accepted'
                  AND e.failure_code IS NULL AND a.cleanup_complete IS TRUE
                  AND e.current_attempt_id=NEW.attempt_id AND s.id=NEW.submission_id
                  AND {owner}.problem_version_id=NEW.problem_version_id AND s.language=NEW.language
                  AND a.measurement_epoch=NEW.measurement_epoch
                  AND e.final_report_digest=NEW.report_digest AND a.report_digest=NEW.report_digest
                  AND e.updated_at=NEW.finished_at
                  AND e.final_report->>'cleanup_complete'='true'
                  AND (e.final_report->>'run_cpu_time_us')::bigint
                      IS NOT DISTINCT FROM NEW.cpu_time_us
                  AND (e.final_report->>'run_memory_peak_bytes')::bigint
                      IS NOT DISTINCT FROM NEW.memory_peak_bytes
            ) THEN
                RAISE EXCEPTION 'performance requires a bound trusted final AC'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)


def upgrade():
    op.execute("GRANT SELECT(failure_code) ON evaluations TO kf_oj_outbox")
    op.drop_constraint(_UNIQUE, _TABLE, type_="unique")
    op.drop_constraint(_FK, _TABLE, type_="foreignkey")
    op.create_foreign_key(_FK, _TABLE, "submissions", ["submission_id"], ["id"])
    _performance_trigger("e")

    # Use the wire number's round-trip decimal, with no fixed-scale rounding.
    op.alter_column("case_results", "partial_score_ratio", type_=sa.Numeric())
    op.execute("""
        UPDATE case_results c
        SET partial_score_ratio = (a.report->'cases'->c.position->>'score_ratio')::numeric
        FROM judge_attempts a
        WHERE a.id=c.attempt_id AND c.partial_score_ratio IS NOT NULL
          AND a.report->'cases'->c.position->>'score_ratio' IS NOT NULL
          AND c.partial_score_ratio <> (a.report->'cases'->c.position->>'score_ratio')::numeric
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM case_results
                       WHERE partial_score_ratio <> round(partial_score_ratio, 4)) THEN
                RAISE EXCEPTION 'cannot discard checker score precision';
            END IF;
        END $$
    """)
    op.alter_column("case_results", "partial_score_ratio", type_=sa.Numeric(5, 4))
    op.create_unique_constraint(_UNIQUE, _TABLE, ["submission_id"])
    op.drop_constraint(_FK, _TABLE, type_="foreignkey")
    op.create_foreign_key(
        _FK,
        _TABLE,
        "submissions",
        ["submission_id", "problem_version_id"],
        ["id", "problem_version_id"],
    )
    _performance_trigger("s")
    op.execute("REVOKE SELECT(failure_code) ON evaluations FROM kf_oj_outbox")
