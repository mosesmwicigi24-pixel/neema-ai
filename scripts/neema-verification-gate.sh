#!/usr/bin/env bash
set -euo pipefail
if [[ ${DEPLOY_RESULT:-} != success ]] || [[ ${FIRST:-} != true && ${SECOND:-} != true && ${THIRD:-} != true ]]; then
  echo '::error::Production verification failed. Check the release and network diagnostics.' >&2
  exit 1
fi
echo 'Production health and login verified on a fresh runner.'
