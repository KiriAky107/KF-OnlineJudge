"""Advance public cache revisions with the data, including coordinator writes."""

from alembic import op

revision = "0109_public_cache_revisions"
down_revision = "0108_problem_interactive_extras"
branch_labels = depends_on = None

# Whole-site projections and contest-specific projections share a commit-time revision table.
_GLOBAL = (
    ("identity_registration_settings", "UPDATE", "site:branding", "site:registration"),
    ("identity_site_brand_images", "INSERT OR UPDATE OR DELETE", "site:branding"),
    ("identity_mail_settings", "UPDATE OF configuration", "site:registration"),
    (
        "accounts",
        "INSERT OR DELETE OR UPDATE OF enabled, username, nickname, avatar_id, "
        "signature, profile_private",
        "site:rankings",
    ),
    (
        "accounts",
        "INSERT OR DELETE OR UPDATE OF enabled, username, nickname, avatar_id",
        "site:teams",
    ),
    ("teams", "INSERT OR DELETE OR UPDATE OF name, description, team_rating", "site:teams"),
    ("team_memberships", "INSERT OR UPDATE OR DELETE", "site:teams"),
    ("contest_rating_changes", "INSERT OR UPDATE OR DELETE", "site:rankings", "site:teams"),
    ("contest_team_rating_changes", "INSERT OR UPDATE OR DELETE", "site:teams"),
    ("problems", "DELETE OR UPDATE OF enabled, visibility", "site:rankings"),
    ("problem_versions", "INSERT OR UPDATE OF published_at", "site:rankings"),
    (
        "scheduled_contests",
        "DELETE OR UPDATE OF starts_at, ends_at, format, "
        "oi_scoring_mode, freeze_minutes, unfrozen_at",
        "site:rankings",
    ),
)
_ROWS = (
    (
        "scheduled_contests",
        "INSERT OR DELETE OR UPDATE OF starts_at, ends_at, format, "
        "participation_mode, oi_scoring_mode, freeze_minutes, unfrozen_at, public_standings",
        "schedule",
        "",
    ),
    ("contest_editor_problems", "INSERT OR UPDATE OR DELETE", "contest", ""),
    ("contest_entrants", "INSERT OR UPDATE OR DELETE", "contest", ""),
    ("contest_team_registrations", "INSERT OR UPDATE OR DELETE", "contest", ""),
    (
        "submissions",
        "INSERT",
        "contest",
        "WHEN (NEW.contest_key IS NOT NULL AND NOT NEW.upsolving)",
    ),
    ("submissions", "DELETE", "submission_delete", ""),
    (
        "evaluations",
        "UPDATE OF state, is_current, verdict, final_report_digest, failure_code",
        "evaluation",
        """WHEN (NEW.submission_id IS NOT NULL AND
        (OLD.is_current OR NEW.is_current) AND
        (OLD.state IN ('finished','cancelled','failed') OR
         NEW.state IN ('finished','cancelled','failed')) AND
        (OLD.state, OLD.is_current, OLD.verdict, OLD.final_report_digest, OLD.failure_code)
        IS DISTINCT FROM
        (NEW.state, NEW.is_current, NEW.verdict, NEW.final_report_digest, NEW.failure_code))""",
    ),
    (
        "accounts",
        "UPDATE OF enabled, username, nickname, avatar_id",
        "entrant",
        """WHEN (
        (OLD.enabled, OLD.username, OLD.nickname, OLD.avatar_id) IS DISTINCT FROM
        (NEW.enabled, NEW.username, NEW.nickname, NEW.avatar_id))""",
    ),
    ("teams", "UPDATE OF name", "team", "WHEN (OLD.name IS DISTINCT FROM NEW.name)"),
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.public_cache_revisions (
            scope text PRIMARY KEY, revision uuid NOT NULL, writer xid8 NOT NULL
        )
    """)
    op.execute("GRANT SELECT ON public.public_cache_revisions TO kf_oj_platform")
    op.execute(r"""
        INSERT INTO public.public_cache_revisions (scope, revision, writer)
        SELECT scope, gen_random_uuid(), pg_current_xact_id()
        FROM unnest(ARRAY[
            'site:branding', 'site:registration', 'site:rankings', 'site:teams'
        ]) AS scope
        UNION ALL
        SELECT 'contest:' || key || '\:standings', gen_random_uuid(), pg_current_xact_id()
        FROM public.scheduled_contests
    """)
    op.execute("""
        CREATE FUNCTION public.kf_touch_public_cache_scopes(scopes text[]) RETURNS void
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF cardinality(scopes) > 0 THEN
                -- Take this lock only at commit, after the business locks have been acquired.
                -- A multi-scope transaction may touch the same revision more than once.
                PERFORM pg_advisory_xact_lock(1262907473, 0);
                INSERT INTO public.public_cache_revisions AS current (scope, revision, writer)
                SELECT scope, gen_random_uuid(), pg_current_xact_id()
                FROM (SELECT DISTINCT scope FROM unnest(scopes) AS scope) AS keys
                WHERE scope IS NOT NULL
                ON CONFLICT (scope) DO UPDATE SET revision = excluded.revision,
                    writer = excluded.writer WHERE current.writer <> excluded.writer;
            END IF;
        END;
        $$
    """)
    op.execute("""
        CREATE FUNCTION public.kf_touch_public_cache_global() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            PERFORM public.kf_touch_public_cache_scopes(TG_ARGV);
            RETURN NULL;
        END;
        $$
    """)
    op.execute(r"""
        CREATE FUNCTION public.kf_touch_public_cache_row() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            contest text;
            scopes text[] := ARRAY[]::text[];
            practice boolean;
        BEGIN
            IF TG_ARGV[0] = 'evaluation' THEN
                -- Read visibility in the same invalidation order as a concurrent visibility edit.
                PERFORM pg_advisory_xact_lock(1262907473, 0);
                SELECT CASE WHEN NOT s.upsolving THEN s.contest_key END,
                       p.enabled AND p.visibility = 'public'
                INTO contest, practice
                FROM public.submissions s JOIN public.problems p ON p.id = s.problem_id
                WHERE s.id = NEW.submission_id;
                IF practice THEN scopes := ARRAY['site:rankings']; END IF;
            ELSIF TG_ARGV[0] = 'schedule' THEN
                contest := CASE WHEN TG_OP = 'DELETE' THEN OLD.key ELSE NEW.key END;
            ELSIF TG_ARGV[0] = 'entrant' THEN
                SELECT array_agg('contest:' || e.contest_key || '\:standings') INTO scopes
                FROM public.contest_entrants e
                JOIN public.scheduled_contests c ON c.key = e.contest_key
                WHERE e.account_id = NEW.id
                  AND (c.participation_mode = 'team' OR OLD.username <> NEW.username);
            ELSIF TG_ARGV[0] = 'team' THEN
                SELECT array_agg('contest:' || contest_key || '\:standings') INTO scopes
                FROM public.contest_team_registrations WHERE team_id = NEW.id;
            ELSE
                contest := CASE WHEN TG_OP = 'DELETE' THEN OLD.contest_key ELSE NEW.contest_key END;
                IF TG_ARGV[0] = 'submission_delete' THEN scopes := ARRAY['site:rankings']; END IF;
            END IF;
            IF contest IS NOT NULL THEN
                scopes := array_append(scopes, 'contest:' || contest || '\:standings');
            END IF;
            PERFORM public.kf_touch_public_cache_scopes(scopes);
            RETURN NULL;
        END;
        $$
    """)
    for function in (
        "kf_touch_public_cache_scopes(text[])",
        "kf_touch_public_cache_global()",
        "kf_touch_public_cache_row()",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION public.{function} FROM PUBLIC")
    for number, (table, event, *scopes) in enumerate(_GLOBAL):
        arguments = ", ".join(f"'{scope}'" for scope in scopes)
        op.execute(
            f"CREATE CONSTRAINT TRIGGER kf_cache_global_{number} AFTER {event} ON public.{table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            f"EXECUTE FUNCTION public.kf_touch_public_cache_global({arguments})"
        )
    for number, (table, event, kind, when) in enumerate(_ROWS):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER kf_cache_row_{number} AFTER {event} ON public.{table} "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW {when} "
            f"EXECUTE FUNCTION public.kf_touch_public_cache_row('{kind}')"
        )


def downgrade() -> None:
    for number, (table, *_rest) in enumerate(_ROWS):
        op.execute(f"DROP TRIGGER kf_cache_row_{number} ON public.{table}")
    for number, (table, *_rest) in enumerate(_GLOBAL):
        op.execute(f"DROP TRIGGER kf_cache_global_{number} ON public.{table}")
    op.execute("DROP FUNCTION public.kf_touch_public_cache_row()")
    op.execute("DROP FUNCTION public.kf_touch_public_cache_global()")
    op.execute("DROP FUNCTION public.kf_touch_public_cache_scopes(text[])")
    op.execute("DROP TABLE public.public_cache_revisions")
