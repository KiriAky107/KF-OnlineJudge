"""Expose scoped read projections for the learning Worker."""

from alembic import op

revision = "0103_learning_mcp_reads"
down_revision = "0102_site_branding"

_WORKER = "kf_oj_learning_worker"
_COLUMNS = (
    ("submissions", "contest_key, upsolving"),
    ("evaluations", "is_current"),
    ("scheduled_contests", "format, freeze_minutes, unfrozen_at"),
)
_FUNCTIONS = {
    "kf_learning_mcp_problem(uuid,boolean)": """
        CREATE FUNCTION public.kf_learning_mcp_problem(version_id uuid, samples boolean)
        RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
            SELECT CASE WHEN samples THEN jsonb_build_object(
                'problem_version_id', v.id, 'title', v.title, 'samples', v.public_samples
            ) ELSE jsonb_build_object(
                'problem_version_id', v.id, 'title', v.title, 'statement', v.statement,
                'io_mode', v.io_mode, 'input_file', v.input_file, 'output_file', v.output_file,
                'run_limits', v.run_limits,
                'language_limits', (
                    SELECT jsonb_object_agg(c->>'language', c->'run_limits')
                    FROM jsonb_array_elements(v.language_configurations) AS c
                )
            ) END
            FROM public.problem_versions AS v
            JOIN public.problems AS p ON p.id = v.problem_id
            WHERE v.id = version_id AND v.published_at IS NOT NULL
                AND p.enabled AND p.visibility = 'public'
        $$
    """,
    "kf_learning_mcp_submission(uuid,uuid,boolean)": """
        CREATE FUNCTION public.kf_learning_mcp_submission(
            actor uuid, evaluation uuid, source boolean
        )
        RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
            SELECT jsonb_build_object(
                'cpu_time_us', e.final_report->'run_cpu_time_us',
                'memory_peak_bytes', e.final_report->'run_memory_peak_bytes',
                'compilation_status',
                    CASE WHEN source THEN e.final_report->'compilation'->'status' END,
                'compiler_diagnostics',
                    CASE WHEN source THEN e.final_report->'compilation'->'diagnostics' END,
                'diagnostics_truncated',
                    CASE WHEN source
                        THEN e.final_report->'compilation'->'diagnostics_truncated' END,
                'source_ref', CASE WHEN source AND a.state = 'ready'
                    THEN jsonb_build_object('digest', a.digest, 'bytes', a.bytes) END
            )
            FROM public.evaluations AS e
            JOIN public.submissions AS s ON s.id = e.submission_id
            LEFT JOIN public.artifacts AS a ON source AND a.digest = s.source_digest
            WHERE s.account_id = actor AND e.id = evaluation AND e.is_current
        $$
    """,
    "kf_learning_mcp_note(uuid,uuid)": """
        CREATE FUNCTION public.kf_learning_mcp_note(actor uuid, version uuid)
        RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
            SELECT jsonb_build_object('problem_version_id', n.version_id,
                'note', n.note, 'updated_at', n.updated_at)
            FROM public.learning_problem_notes AS n
            WHERE n.owner_id = actor AND n.version_id = version AND btrim(n.note) <> ''
        $$
    """,
    "kf_learning_mcp_training(uuid,uuid)": """
        CREATE FUNCTION public.kf_learning_mcp_training(actor uuid, training uuid)
        RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
            SELECT jsonb_build_object(
                'training_id', t.id, 'title', t.title, 'started_at', t.created_at,
                'problems', COALESCE((
                    SELECT jsonb_agg(jsonb_build_object('problem_version_id', i.version_id,
                        'title', i.snapshot->'title') ORDER BY i.position)
                    FROM public.learning_plan_items AS i
                    WHERE i.plan_id = t.id
                ), '[]'::jsonb)
            )
            FROM public.learning_plans AS t
            WHERE t.owner_id = actor AND (training IS NULL OR t.id = training)
            ORDER BY t.created_at DESC, t.id DESC LIMIT 1
        $$
    """,
}


def upgrade():
    op.drop_constraint(
        op.f("ck_learning_agent_model_attempts_provider_requests"),
        "learning_agent_model_attempts",
        type_="check",
    )
    op.create_check_constraint(
        "provider_requests", "learning_agent_model_attempts", "provider_requests BETWEEN 1 AND 3"
    )
    for table, columns in _COLUMNS:
        op.execute(f"GRANT SELECT ({columns}) ON {table} TO {_WORKER}")
    for signature, definition in _FUNCTIONS.items():
        op.execute(definition)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO {_WORKER}")


def downgrade():
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION public.{signature}")
    for table, columns in _COLUMNS:
        op.execute(f"REVOKE SELECT ({columns}) ON {table} FROM {_WORKER}")
    op.drop_constraint(
        op.f("ck_learning_agent_model_attempts_provider_requests"),
        "learning_agent_model_attempts",
        type_="check",
    )
    op.execute(
        "UPDATE learning_agent_model_attempts SET provider_requests=2 WHERE provider_requests=3"
    )
    op.create_check_constraint(
        "provider_requests", "learning_agent_model_attempts", "provider_requests BETWEEN 1 AND 2"
    )
