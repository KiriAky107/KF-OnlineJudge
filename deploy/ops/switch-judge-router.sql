-- Run in a fresh psql session as the database operator. Never retry a stale revision.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SELECT pg_advisory_xact_lock(1262907471, 0);
UPDATE judge_router SET mode = :'target'
 WHERE singleton AND revision = :'expected_revision'::bigint
   AND mode = :'source' AND mode <> :'target'
   AND NOT EXISTS (SELECT FROM judge_node_commands
                   WHERE started_at IS NOT NULL AND stopped_at IS NULL)
RETURNING mode, strategy, revision
\gset switched_
COMMIT;
\echo :switched_mode :switched_strategy :switched_revision
