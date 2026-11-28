-- HabitLoop PostgreSQL bootstrap (idempotent). Foundation only: roles, schemas, privileges.
-- No domain tables and no row-level-security policies yet (they follow ADR-016 approval).
-- Run as a superuser against database "habitloop" with psql variables, e.g.:
--   psql -v ON_ERROR_STOP=1 -v migrator_pw=... -v svc_user_pw=... -f bootstrap.sql
-- (scripts/dev/pg.ps1 does this with generated, locally stored credentials.)
\set ON_ERROR_STOP on

DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['migrator','svc_user','svc_activity','svc_challenge',
                           'svc_integration','svc_recommendation',
                           'svc_relay','svc_scheduler','svc_challenge_worker',
                           'svc_integration_worker','svc_analytics_operator'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', r);
    END IF;
  END LOOP;
END $$;

ALTER ROLE migrator            PASSWORD :'migrator_pw';
ALTER ROLE svc_user            PASSWORD :'svc_user_pw';
ALTER ROLE svc_activity        PASSWORD :'svc_activity_pw';
ALTER ROLE svc_challenge       PASSWORD :'svc_challenge_pw';
ALTER ROLE svc_integration     PASSWORD :'svc_integration_pw';
ALTER ROLE svc_recommendation  PASSWORD :'svc_recommendation_pw';
-- Narrow background-job roles (no API use): outbox relay, Activity maintenance, Challenge event worker.
ALTER ROLE svc_relay           PASSWORD :'svc_relay_pw';
ALTER ROLE svc_scheduler       PASSWORD :'svc_scheduler_pw';
ALTER ROLE svc_challenge_worker PASSWORD :'svc_challenge_worker_pw';
-- Integration worker (the local stand-in for the Lambda database identity): raw-event and Activity-logging functions.
ALTER ROLE svc_integration_worker PASSWORD :'svc_integration_worker_pw';
-- Analytics operator (rebuild CLI): read-only export functions of Activity and Challenge, no table privileges.
ALTER ROLE svc_analytics_operator PASSWORD :'svc_analytics_operator_pw';

-- Nobody gets implicit access.
DO $$
BEGIN
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO migrator, svc_user, svc_activity, svc_challenge, '
                 'svc_integration, svc_recommendation, svc_relay, svc_scheduler, svc_challenge_worker, svc_integration_worker, svc_analytics_operator', current_database());
END $$;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- One schema per service, owned by the migrator. The service role gets USAGE on its own schema
-- only; it receives NO default privileges on objects: every table/function grant is explicit in
-- that service's migrations (least privilege). No cross-schema grants anywhere.
DO $$
DECLARE
  pair text[];
BEGIN
  FOREACH pair SLICE 1 IN ARRAY ARRAY[
    ARRAY['users','svc_user'], ARRAY['activity','svc_activity'],
    ARRAY['challenge','svc_challenge'], ARRAY['integration','svc_integration'],
    ARRAY['recommendation','svc_recommendation']] LOOP
    EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION migrator', pair[1]);
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', pair[1], pair[2]);
    -- Remove any default grants an earlier bootstrap version created (idempotent clean-up).
    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA %I '
                   'REVOKE ALL ON TABLES FROM %I', pair[1], pair[2]);
    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA %I '
                   'REVOKE ALL ON SEQUENCES FROM %I', pair[1], pair[2]);
    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE migrator IN SCHEMA %I '
                   'REVOKE ALL ON FUNCTIONS FROM %I', pair[1], pair[2]);
  END LOOP;
END $$;

-- Background-job roles get USAGE on only the schemas whose narrow functions they execute; every
-- EXECUTE grant is explicit in the owning service's migration.
GRANT USAGE ON SCHEMA activity  TO svc_relay, svc_scheduler, svc_integration_worker, svc_analytics_operator;
GRANT USAGE ON SCHEMA challenge TO svc_relay, svc_challenge_worker, svc_analytics_operator;
GRANT USAGE ON SCHEMA integration TO svc_relay, svc_integration_worker;
