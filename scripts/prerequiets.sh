#!/bin/bash
# Alias for prerequisites.sh (legacy filename).
exec "$(cd "$(dirname "$0")" && pwd)/prerequisites.sh" "$@"