#!/usr/bin/env bash
# Installed by the operator in /usr/local/libexec/neema-release with the
# verifier. The timer never runs code from a moving repository checkout.
set -euo pipefail
exec 9>/run/lock/neema-deploy.lock
flock -n 9 || exit 0
exec python3 "$(dirname "$0")/neema-release.py" apply
