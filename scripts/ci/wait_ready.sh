#!/usr/bin/env bash
# Bounded readiness poll of the published loopback ports (never longer than $1 seconds, default 300).
# Exits non-zero naming every endpoint that is still not ready.
set -uo pipefail
deadline=$(( $(date +%s) + ${1:-300} ))
endpoints=(
  "http://127.0.0.1:8001/api/user/health/ready"
  "http://127.0.0.1:8002/api/activity/health/ready"
  "http://127.0.0.1:8003/api/challenge/health/ready"
  "http://127.0.0.1:8004/api/integration/health/ready"
  "http://127.0.0.1:8005/api/analytics/health/ready"
  "http://127.0.0.1:8006/api/recommendation/health/ready"
  "http://127.0.0.1:8080/healthz"
  "http://127.0.0.1:3000/"
)
pending=("${endpoints[@]}")
while :; do
  next=()
  for url in "${pending[@]}"; do
    curl -fsS -o /dev/null --max-time 3 "$url" || next+=("$url")
  done
  pending=("${next[@]}")
  [ "${#pending[@]}" -eq 0 ] && { echo "all ${#endpoints[@]} endpoints ready"; exit 0; }
  [ "$(date +%s)" -ge "$deadline" ] && { printf 'NOT READY: %s\n' "${pending[@]}"; exit 1; }
  sleep 3
done
