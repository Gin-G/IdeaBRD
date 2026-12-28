#!/usr/bin/env bash
set -euo pipefail

# Passthrough entrypoint, kept as a hook for future startup steps.
exec "$@"
