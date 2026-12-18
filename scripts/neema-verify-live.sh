#!/usr/bin/env bash
# Both checks must pass on the same attempt against the public origin.
set -euo pipefail
sha=${1:?expected release SHA required}
[[ $sha =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid release SHA' >&2; exit 1; }

for attempt in {1..7}; do
  if curl -fsS --max-time 8 https://neema.bethanyhouse.co.ke/api/health |
    jq -e --arg sha "$sha" '.status == "ok" and .version == $sha' > /dev/null &&
    login_status=$(curl -fsS --max-time 8 -o /dev/null -w '%{http_code}' https://neema.bethanyhouse.co.ke/login) &&
    [[ $login_status == 200 ]]; then
    echo "Production is healthy at $sha."
    exit 0
  fi
  if (( attempt < 7 )); then sleep 15; fi
done
echo '::error::Could not verify the expected revision and login on this runner.' >&2
exit 1
