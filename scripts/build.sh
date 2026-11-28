#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
target="${1:-}"
if [[ -z "$target" ]]; then
  host=$(rustc -vV | awk '/^host:/ {print $2}')
  case "$host" in
    x86_64-unknown-linux-*) target=x86_64-unknown-linux-musl ;;
    aarch64-unknown-linux-*) target=aarch64-unknown-linux-musl ;;
    armv7-unknown-linux-*) target=armv7-unknown-linux-musleabihf ;;
    x86_64-pc-windows-*) target=x86_64-pc-windows-msvc ;;
    x86_64-apple-darwin|aarch64-apple-darwin) target="$host" ;;
    *) echo "Unsupported build host: $host; specify a supported target" >&2; exit 1 ;;
  esac
fi
case "$target" in
  x86_64-unknown-linux-musl|aarch64-unknown-linux-musl|armv7-unknown-linux-musleabihf|x86_64-pc-windows-msvc)
    export RUSTFLAGS="${RUSTFLAGS:-} -C target-feature=+crt-static"
    ;;
  x86_64-apple-darwin|aarch64-apple-darwin) ;;
  *) echo "Unsupported release target: $target" >&2; exit 1 ;;
esac
cargo build --release --locked --target "$target"
binary="target/$target/release/Linkvirel"
[[ "$target" != x86_64-pc-windows-msvc ]] || binary="$binary.exe"
python3 scripts/verify_release_assets.py --binary "$binary" --target "$target"
printf 'Verified release binary: %s\n' "$binary"
