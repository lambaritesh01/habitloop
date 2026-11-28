#!/usr/bin/env bash
# Generates THROWAWAY secrets for one CI run and exports them to later steps through $GITHUB_ENV.
# Nothing is written to the repository or to an artifact; every value is masked in the job log first.
# Never run this on a developer machine for anything but a disposable stack.
set -euo pipefail
: "${GITHUB_ENV:?this script is meant for GitHub Actions}"

export_secret() { # name value
  printf '::add-mask::%s\n' "$2"
  printf '%s=%s\n' "$1" "$2" >> "$GITHUB_ENV"
}
rand() { openssl rand -base64 36 | tr -d '/+=\n' | cut -c1-40; }

export_secret POSTGRES_PASSWORD "$(rand)"
for role in MIGRATOR SVC_USER SVC_ACTIVITY SVC_CHALLENGE SVC_INTEGRATION SVC_RECOMMENDATION \
            SVC_RELAY SVC_SCHEDULER SVC_CHALLENGE_WORKER SVC_INTEGRATION_WORKER SVC_ANALYTICS_OPERATOR; do
  export_secret "HL_PW_${role}" "$(rand)"
done
export_secret HL_PARTNER_MASTER_KEY "$(rand)$(rand)"

umask 077
dir="$(mktemp -d)"
openssl ecparam -name prime256v1 -genkey -noout -out "$dir/ec.pem"
openssl pkcs8 -topk8 -nocrypt -in "$dir/ec.pem" -out "$dir/private.pem"
openssl ec -in "$dir/ec.pem" -pubout -out "$dir/public.pem" 2>/dev/null
for kind in private public; do
  while IFS= read -r line; do printf '::add-mask::%s\n' "$line"; done < "$dir/$kind.pem"
  name="HL_JWT_${kind^^}_KEY_PEM"
  { printf '%s<<HL_PEM_EOF\n' "$name"; cat "$dir/$kind.pem"; printf 'HL_PEM_EOF\n'; } >> "$GITHUB_ENV"
done
rm -rf "$dir"
