#!/bin/bash
# Convenience wrapper — full installer bootstrap in one command.
exec "$(cd "$(dirname "$0")" && pwd)/scripts/05-setup-installer-service.sh" "$@"
