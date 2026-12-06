"""Notify Redis cache listeners at commit and track public problem projections."""

from alembic import op

revision = "0112_public_cache_notifications"
down_revision = "0111_judge_priority_scheduling"
branch_labels = depends_on = None

_PROBLEM_CHANGES = (
    (
        "problems",
        "DELETE OR UPDATE OF enabled, visibility, slug",
        "",
        "'problems', 'problem-details'",
    ),
    ("problems", "UPDATE OF active_version_id", "", "'problems'"),
    (
        "problem_versions",
        "INSERT",
        "WHEN (NEW.published_at IS NOT NULL)",
        "'problems', 'problem-details'",
    ),
    (
        "problem_versions",
        "DELETE",
        "WHEN (OLD.published_at IS NOT NULL)",
        "'problems', 'problem-details'",
    ),
    (
        "problem_versions",
        "UPDATE",
        "WHEN (OLD.published_at IS NOT NULL OR NEW.published_at IS NOT NULL)",
        "'problems', 'problem-details'",
    ),
    (
        "problem_learning_metadata",
        "INSERT OR UPDATE OR DELETE",
        "",
        "'problems', 'problem-details'",
    ),
    (
        "problem_difficulty_levels",
        "INSERT OR UPDATE OR DELETE",
        "",
        "'problems', 'problem-details'",
    ),
    (
        "scheduled_contests",
        "INSERT OR DELETE OR UPDATE OF starts_at, ends_at, format, freeze_minutes, unfrozen_at",
        "",
        "'problems'",
    ),
    ("scheduled_contests", "INSERT", "WHEN (NEW.format = 'oi')", "'site:rankings'"),
)

_STATISTICS_CHANGES = (
    ("submissions", "INSERT OR DELETE", ""),
    (
        "evaluations",
        "UPDATE OF state, is_current, verdict, final_report_digest",
        """WHEN (NEW.submission_id IS NOT NULL AND
        (OLD.is_current OR NEW.is_current) AND
        (OLD.state = 'finished' OR NEW.state = 'finished') AND
        (OLD.state, OLD.is_current, OLD.verdict, OLD.final_report_digest)
        IS DISTINCT FROM (NEW.state, NEW.is_current, NEW.verdict, NEW.final_report_digest))""",
    ),
)


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.kf_notify_public_cache_revision() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            PERFORM pg_notify('kf_public_cache_changed', NEW.scope);
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER kf_notify_public_cache_revision AFTER INSERT OR UPDATE
        ON public.public_cache_revisions FOR EACH ROW
        EXECUTE FUNCTION public.kf_notify_public_cache_revision()
    """)
    for index, (table, event, condition, scopes) in enumerate(_PROBLEM_CHANGES):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER kf_cache_problem_projection_{index} "
            f"AFTER {event} ON public.{table} DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW "
            f"{condition} EXECUTE FUNCTION public.kf_touch_public_cache_global({scopes})"
        )

    op.execute("""
        CREATE FUNCTION public.kf_touch_catalog_statistics() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            problem uuid;
        BEGIN
            IF TG_TABLE_NAME = 'submissions' THEN
                problem := CASE WHEN TG_OP = 'DELETE' THEN OLD.problem_id ELSE NEW.problem_id END;
            ELSE
                SELECT problem_id INTO problem FROM public.submissions WHERE id = NEW.submission_id;
            END IF;
            -- Order the visibility check with concurrent public/contest-only changes.
            PERFORM pg_advisory_xact_lock(1262907473, 0);
            IF EXISTS (
                SELECT 1 FROM public.problems
                WHERE id = problem AND enabled AND visibility = 'public'
            ) THEN
                PERFORM public.kf_touch_public_cache_scopes(ARRAY['problems']);
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.kf_touch_catalog_statistics() FROM PUBLIC")
    for table, event, condition in _STATISTICS_CHANGES:
        op.execute(
            "CREATE CONSTRAINT TRIGGER kf_cache_catalog_statistics "
            f"AFTER {event} ON public.{table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            f"{condition} EXECUTE FUNCTION public.kf_touch_catalog_statistics()"
        )


def downgrade() -> None:
    for table, *_ in _STATISTICS_CHANGES:
        op.execute(f"DROP TRIGGER kf_cache_catalog_statistics ON public.{table}")
    op.execute("DROP FUNCTION public.kf_touch_catalog_statistics()")
    for index, (table, *_) in enumerate(_PROBLEM_CHANGES):
        op.execute(f"DROP TRIGGER kf_cache_problem_projection_{index} ON public.{table}")
    op.execute("DROP TRIGGER kf_notify_public_cache_revision ON public.public_cache_revisions")
    op.execute("DROP FUNCTION public.kf_notify_public_cache_revision()")
