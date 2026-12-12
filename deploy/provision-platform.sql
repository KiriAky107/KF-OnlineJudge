-- Bootstrap separate login roles. Alembic grants per-table and per-column access.
\getenv outbox_password KF_OUTBOX_DB_PASSWORD
\getenv platform_password KF_PLATFORM_DB_PASSWORD
\getenv coordinator_password KF_COORDINATOR_DB_PASSWORD
\getenv learning_password KF_LEARNING_DB_PASSWORD
\getenv identity_password KF_IDENTITY_DB_PASSWORD
\getenv migrator_password KF_MIGRATOR_DB_PASSWORD

BEGIN;
SELECT format('CREATE ROLE %I NOLOGIN', name)
FROM unnest(ARRAY['kf_oj_platform', 'kf_oj_outbox', 'kf_oj_coordinator', 'kf_oj_learning_worker',
                  'kf_oj_identity_operator', 'kf_oj_identity_authority_owner',
                  'kf_oj_problem_import']) AS role_groups(name)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = name)
\gexec

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', name, password)
FROM (VALUES ('kf_outbox', :'outbox_password'),
             ('kf_platform', :'platform_password'),
             ('kf_coordinator', :'coordinator_password'),
             ('kf_learning', :'learning_password'),
             ('kf_identity', :'identity_password'),
             ('kf_migrator', :'migrator_password')) AS logins(name, password)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = name)
\gexec

GRANT kf_oj_outbox TO kf_outbox WITH SET FALSE;
GRANT kf_oj_platform TO kf_platform WITH SET FALSE;
GRANT kf_oj_coordinator TO kf_coordinator WITH SET FALSE;
GRANT kf_oj_learning_worker TO kf_learning WITH SET FALSE;
GRANT kf_oj_identity_operator TO kf_identity WITH SET FALSE;
GRANT kf_oj_identity_authority_owner TO kf_migrator;
ALTER DATABASE kf_onlinejudge OWNER TO kf_migrator;
COMMIT;
