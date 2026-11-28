#!/usr/bin/env python3
"""Test real CLI configuration behavior without contacting any Redis instance."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


def require(value, message):
    if not value:
        raise AssertionError(message)


def run(binary):
    source = Path(binary).resolve()
    require(source.is_file(), f"Build the binary first: {source}")
    with tempfile.TemporaryDirectory(prefix="linkvirel-config-") as directory:
        root = Path(directory)
        executable_dir, other = root / "binary", root / "unrelated-working-directory"
        executable_dir.mkdir()
        other.mkdir()
        executable = executable_dir / ("Linkvirel.exe" if os.name == "nt" else "Linkvirel")
        shutil.copy2(source, executable)
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
        config = executable_dir / "Linkvirel.json"
        env = os.environ.copy()
        # Malformed environment values must not override or invalidate JSON.
        env.update(LINKVIREL_PORT="not-an-integer", LINKVIREL_REDIS_HOST="127.0.0.1",
                   LINKVIREL_REDIS_PORT="not-a-port", LINKVIREL_REDIS_PASSWORD="ignored-host-password",
                   LINKVIREL_PUBLIC_BASE_URLS="not-json", LINKVIREL_UNKNOWN_HOST_ENV="must-be-ignored",
                   LINKVIREL_REDIS_DB="-1", LINKVIREL_API_TOKEN="host-env-must-not-win",
                   UNRELATED_PORT="0", UNRELATED_REDIS_DB="-1", RUST_LOG="[invalid-filter")

        def invoke(*args):
            return subprocess.run([str(executable), *map(str, args)], cwd=other, env=env,
                                  capture_output=True, text=True, timeout=15)

        require(invoke("--help").returncode == 0, "--help must succeed")
        require(invoke("--version").returncode == 0, "--version must succeed")
        require(not config.exists(), "help/version unexpectedly created configuration")
        require(invoke("--check-config").returncode != 0 and not config.exists(),
                "check-config must not invent a missing configuration")
        result = invoke("--init-config")
        require(result.returncode == 0, "init failed: " + result.stderr)
        values = json.loads(config.read_text())
        require(values["port"] == 28765, "default port must be 28765")
        require(values["redis_db"] == 0, "default DB must be zero")
        require(values["cors_enabled"] is True, "CORS must default enabled")
        require(not values["api_token"], "default API token must be empty")
        require(values["public_base_urls"] == [], "default public URL list must be dynamic")
        require(values["redis_host"] == "127.0.0.1" and values["redis_port"] == 6379, "default Redis endpoint")
        require(values["redis_password"] == "", "default Redis password must be empty")
        require("redis_url" not in values and "public_base_url" not in values, "template emitted legacy schema")
        require(not (other / "Linkvirel.json").exists(), "config was created in cwd instead of executable directory")
        if os.name != "nt":
            require(stat.S_IMODE(config.stat().st_mode) == 0o600, "new JSON must have mode 0600")
        original = config.read_bytes()
        require(invoke("--check-config").returncode == 0, "environment overrode valid JSON")
        require(config.read_bytes() == original, "check-config modified user configuration")
        require(invoke("--init-config").returncode == 0 and config.read_bytes() == original,
                "init-config overwrote an existing valid configuration")
        require(invoke("--port", "12345").returncode != 0, "business CLI must not override JSON")
        print("PASS executable-directory template, defaults, permissions, no environment or CLI override", flush=True)

        for blank in [None, "", "   "]:
            candidate = {"port": blank, "redis_db": blank, "cors_enabled": blank,
                         "public_base_urls": [], "api_token": blank, "redis_host": blank,
                         "redis_port": blank, "redis_password": blank}
            config.write_text(json.dumps(candidate))
            require(invoke("--check-config").returncode == 0, f"blank defaults rejected: {blank!r}")
        config.write_text(json.dumps({"public_base_urls": ""}))
        require(invoke("--check-config").returncode != 0, "domain array accepted a scalar string")
        config.write_text(json.dumps({"cors_enabled": False, "redis_db": 3, "port": 28766}))
        require(invoke("--check-config").returncode == 0, "explicit false or configured DB/port rejected")
        config.write_text('{"port":0}')
        require(invoke("--check-config").returncode != 0, "zero port silently became default")
        broken = b'{"api_token":"private-do-not-replace",'
        config.write_bytes(broken)
        result = invoke("--init-config")
        require(result.returncode != 0 and config.read_bytes() == broken, "broken JSON was overwritten")
        require("private-do-not-replace" not in result.stdout + result.stderr, "parse error leaked a secret")
        print("PASS blank/null defaults, explicit false, validation and invalid-file preservation", flush=True)

        config.unlink()
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(lambda _: invoke("--init-config"), range(12)))
        require(all(r.returncode == 0 for r in results), "concurrent first launches read an incomplete file")
        require(json.loads(config.read_text())["port"] == 28765, "concurrent template publication corrupted JSON")
        require(not list(executable_dir.glob(".tmp*")), "initialization left temporary files")
        print("PASS twelve concurrent first-launch processes publish one complete JSON", flush=True)

        dotenv = root / "container.env"
        contents = ("LINKVIREL_CORS_ENABLED=\nLINKVIREL_PUBLIC_BASE_URLS=\n"
                    "LINKVIREL_REDIS_HOST=127.0.0.1\nLINKVIREL_REDIS_PORT=\nLINKVIREL_REDIS_PASSWORD=\n"
                    "LINKVIREL_REDIS_DB=\nLINKVIREL_PORT=\nLINKVIREL_API_TOKEN=\n")
        config.unlink()
        require(invoke("--env-file", dotenv, "--check-config").returncode != 0,
                "missing .env fell back to process environment")
        require(not config.exists(), "env mode created JSON")
        dotenv.write_text(contents)
        require(invoke("--env-file", dotenv, "--check-config").returncode == 0, "valid blank .env defaults rejected")
        require(not config.exists(), "env mode generated JSON")
        dotenv.write_text(contents.replace("LINKVIREL_PORT=\n", ""))
        require(invoke("--env-file", dotenv, "--check-config").returncode != 0, "missing required .env key accepted")
        dotenv.write_text(contents.replace("LINKVIREL_REDIS_HOST=127.0.0.1", "LINKVIREL_REDIS_HOST="))
        require(invoke("--env-file", dotenv, "--check-config").returncode != 0, "empty Docker Redis host accepted")
        dotenv.write_text(contents.replace("LINKVIREL_API_TOKEN=", "LINKVIREL_API_TOKEN='literal-$TOKEN'"))
        require(invoke("--env-file", dotenv, "--check-config").returncode == 0, "literal dollar token rejected")
        dotenv.write_text(contents.replace("LINKVIREL_API_TOKEN=", "LINKVIREL_API_TOKEN=${HOST_ENV}"))
        require(invoke("--env-file", dotenv, "--check-config").returncode != 0, "environment interpolation was accepted")
        dotenv.write_text(contents.replace("LINKVIREL_PUBLIC_BASE_URLS=", "LINKVIREL_PUBLIC_BASE_URLS='[\"https://v1.mk\",\"https://d1.mk\"]'"))
        require(invoke("--env-file", dotenv, "--check-config").returncode == 0, "quoted public URL array rejected")
        dotenv.write_text(contents + "LINKVIREL_UNKNOWN_FIELD=1\n")
        require(invoke("--env-file", dotenv, "--check-config").returncode != 0, "unknown dotenv business field accepted")
        for key in ["LINKVIREL_CORS_ENABLED", "LINKVIREL_PUBLIC_BASE_URLS", "LINKVIREL_REDIS_HOST",
                    "LINKVIREL_REDIS_PORT", "LINKVIREL_REDIS_PASSWORD", "LINKVIREL_REDIS_DB",
                    "LINKVIREL_PORT", "LINKVIREL_API_TOKEN"]:
            dotenv.write_text("\n".join(line for line in contents.splitlines() if not line.startswith(key + "=")) + "\n")
            require(invoke("--env-file", dotenv, "--check-config").returncode != 0, "missing required .env key: " + key)
        print("PASS strict eight-key Docker file, multi-domain array and literal dollar values", flush=True)

        legacy = root / "legacy.json"
        legacy.write_text(json.dumps({"redis_url": "redis://127.0.0.1:6379"}))
        require(invoke("--config", legacy, "--check-config").returncode == 0, "legacy Redis URL compatibility")
        legacy.write_text(json.dumps({"redis_url": "redis://127.0.0.1:6379", "redis_host": "127.0.0.1"}))
        require(invoke("--config", legacy, "--check-config").returncode != 0, "mixed legacy/new Redis settings accepted")
        aliases = {"public_base_urls": ["https://v1.mk", "https://d1.mk"], "redis_host": "127.0.0.1",
                   "redis_port": 6379, "redis_password": "", "redis_username": "", "redis_tls": False}
        legacy.write_text(json.dumps(aliases))
        require(invoke("--config", legacy, "--check-config").returncode == 0, "new multi-domain/Redis schema rejected")
        for field, bad in [("redis_port", 0), ("redis_port", 65536), ("redis_db", -1),
                           ("public_base_urls", ["ftp://v1.mk"]), ("public_base_urls", "https://v1.mk")]:
            invalid = {**aliases, field: bad}
            legacy.write_text(json.dumps(invalid))
            require(invoke("--config", legacy, "--check-config").returncode != 0, "invalid setting accepted: " + field)
        print("PASS split Redis fields, legacy URL compatibility and mixed-schema rejection", flush=True)
    print("All CLI configuration checks passed.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="target/release/Linkvirel")
    args = parser.parse_args()
    run(args.binary)
