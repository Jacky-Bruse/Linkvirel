#!/usr/bin/env bash
set -euo pipefail
target="${1:-}"
if [[ -n "$target" ]]; then
  cargo build --release --locked --target "$target"
else
  cargo build --release --locked
fi
