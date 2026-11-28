#!/bin/sh
# Runs once on first start of the postgres container (docker-entrypoint-initdb.d).
# STATUS: UNVALIDATED (never executed - no container runtime so far).
# Every psql variable bootstrap.sql references must be passed here (tests/test_compose_static.py checks this).
set -eu
psql -v ON_ERROR_STOP=1 --username postgres --dbname habitloop \
  -v migrator_pw="$HL_PW_MIGRATOR" \
  -v svc_user_pw="$HL_PW_SVC_USER" \
  -v svc_activity_pw="$HL_PW_SVC_ACTIVITY" \
  -v svc_challenge_pw="$HL_PW_SVC_CHALLENGE" \
  -v svc_integration_pw="$HL_PW_SVC_INTEGRATION" \
  -v svc_recommendation_pw="$HL_PW_SVC_RECOMMENDATION" \
  -v svc_relay_pw="$HL_PW_SVC_RELAY" \
  -v svc_scheduler_pw="$HL_PW_SVC_SCHEDULER" \
  -v svc_challenge_worker_pw="$HL_PW_SVC_CHALLENGE_WORKER" \
  -v svc_integration_worker_pw="$HL_PW_SVC_INTEGRATION_WORKER" \
  -v svc_analytics_operator_pw="$HL_PW_SVC_ANALYTICS_OPERATOR" \
  -f /bootstrap/bootstrap.sql
