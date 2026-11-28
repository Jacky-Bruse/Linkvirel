#!/usr/bin/env python3
"""Real Redis password and shared-domain tests, using local Host headers only."""
import argparse
import http.client
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time

from smoke import create, request, require, success, free_port
from test_support import resolve_executable


def redis_call(port, db, *parts, password=None):
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        stream = sock.makefile("rb")

        def read():
            line = stream.readline()
            if not line:
                raise RuntimeError("Redis closed connection")
            marker, value = line[:1], line[1:-2]
            if marker == b"+": return value.decode()
            if marker == b"-": raise RuntimeError(value.decode())
            if marker == b":": return int(value)
            if marker == b"$":
                size = int(value)
                if size < 0: return None
                data = stream.read(size)
                require(stream.read(2) == b"\r\n", "invalid RESP terminator")
                return data.decode()
            if marker == b"*": return [read() for _ in range(int(value))]
            raise RuntimeError("invalid Redis response")

        def send(values):
            chunks = [str(v).encode() for v in values]
            sock.sendall(b"*%d\r\n" % len(chunks) + b"".join(
                b"$%d\r\n" % len(v) + v + b"\r\n" for v in chunks))
            return read()

        if password is not None:
            send(("AUTH", password))
        send(("SELECT", db))
        return send(parts)


def run(args):
    binary = str(Path(args.binary).resolve())
    redis_binary = str(resolve_executable(args.redis_server, description="redis-server"))
    require(Path(binary).is_file(), "application binary missing: " + binary)
    children, logs = [], []
    with tempfile.TemporaryDirectory(prefix="linkvirel-domains-") as directory:
        temp = Path(directory)

        def wait(check, message, timeout=15):
            until = time.monotonic() + timeout
            while time.monotonic() < until:
                try:
                    if check(): return
                except (OSError, http.client.HTTPException, RuntimeError):
                    pass
                time.sleep(.04)
            raise AssertionError(message)

        def start_redis(name, password=None):
            port = free_port()
            config = temp / (name + ".redis.conf")
            text = f'bind 127.0.0.1\nport {port}\nsave ""\nappendonly no\n'
            if password is not None:
                text += "requirepass " + json.dumps(password, ensure_ascii=False) + "\n"
            config.write_text(text)
            config.chmod(0o600)
            log = (temp / (name + ".redis.log")).open("wb"); logs.append(log)
            child = subprocess.Popen([redis_binary, str(config)], stdout=log, stderr=subprocess.STDOUT)
            children.append(child)
            wait(lambda: redis_call(port, 0, "PING", password=password) == "PONG", "temporary Redis did not start")
            return port

        def app_config(port, redis_port, password):
            return {"host": "127.0.0.1", "port": port, "redis_host": "127.0.0.1",
                    "redis_port": redis_port, "redis_password": password or "", "redis_db": 3,
                    "public_base_urls": ["https://v1.mk", "https://d1.mk"], "log_filter": "warn"}

        def spawn(name, redis_port, password=None, dotenv=False, wait_ready=True):
            port = free_port(); base = f"http://127.0.0.1:{port}"
            values = app_config(port, redis_port, password)
            if dotenv:
                path = temp / (name + ".env")
                path.write_text("\n".join([
                    "LINKVIREL_CORS_ENABLED=", "LINKVIREL_PUBLIC_BASE_URLS='[\"https://v1.mk\",\"https://d1.mk\"]'",
                    "LINKVIREL_REDIS_HOST=127.0.0.1", f"LINKVIREL_REDIS_PORT={redis_port}",
                    "LINKVIREL_REDIS_PASSWORD='" + (password or "") + "'", "LINKVIREL_REDIS_DB=3",
                    f"LINKVIREL_PORT={port}", "LINKVIREL_API_TOKEN=", "LINKVIREL_HOST=127.0.0.1",
                    "LINKVIREL_LOG_FILTER=warn", ""]))
                flag = "--env-file"
            else:
                path = temp / (name + ".json"); path.write_text(json.dumps(values)); flag = "--config"
            path.chmod(0o600)
            log_path = temp / (name + ".log")
            log = log_path.open("wb"); logs.append(log)
            child = subprocess.Popen([binary, flag, str(path)], cwd=temp, stdout=log, stderr=subprocess.STDOUT)
            children.append(child)
            if wait_ready:
                wait(lambda: child.poll() is None and request(base, "/api/readyz")[0] == 200,
                     name + " could not authenticate or bind configured ports")
            return base, child, log_path

        target = "https://example.com/subscription?source=shared-domains"
        secret = " lead:p@ss/%?# $token 中文 tail "
        try:
            redis_port = start_redis("authenticated", secret)
            first, _, _ = spawn("json-auth", redis_port, secret)
            second, _, _ = spawn("dotenv-auth", redis_port, secret, dotenv=True)
            for base, host, key in [(first, "v1.mk", "from-v1"), (second, "d1.mk", "from-d1")]:
                status, _, result = create(base, key, target, headers={"Host": host})
                require(status == 200 and success(result), "multi-domain creation failed")
                require(result["ShortUrl"] == f"https://{host}/{key}", "creation did not preserve configured alias/scheme")
                for peer in [first, second]:
                    for alias in ["v1.mk", "d1.mk"]:
                        get = request(peer, "/" + key, headers={"Host": alias})
                        head = request(peer, "/" + key, "HEAD", headers={"Host": alias, "User-Agent": "Stash/5.0.0"})
                        require(get[0] == head[0] == 302, "aliases did not share mapping")
                        require(get[1].get("location") == head[1].get("location") == target, "shared Location differs")
                        require(head[2] == b"", "HEAD must remain bodyless")
                require(redis_call(redis_port, 3, "GET", key, password=secret) == target, "raw DB3 mapping changed")
                require(redis_call(redis_port, 0, "GET", key, password=secret) is None, "wrong Redis database selected")
            _, _, conflict = create(second, "from-v1", target, headers={"Host": "d1.mk"})
            require(not success(conflict), "same short code was independently allocated per domain")
            _, _, fallback = create(first, "fallback", target, headers={"Host": "admin.local:28765"})
            require(fallback.get("ShortUrl") == "https://v1.mk/fallback", "unknown Host did not select primary origin")
            _, _, uppercase = create(first, "canonical", target, headers={"Host": "D1.MK:443"})
            require(uppercase.get("ShortUrl") == "https://d1.mk/canonical", "default HTTPS port/host case matching failed")
            for target_alias in ["https://v1.mk/old", "https://d1.mk/old"]:
                _, _, rejected = create(first, "loop", target_alias, headers={"Host": "d1.mk"})
                require(rejected.get("Code") == 1001, "self-reference through another alias was accepted")
            print("PASS JSON/dotenv multi-domain selection, primary fallback, shared raw keys, cross-instance HEAD and self-reference rejection", flush=True)
            print("PASS explicit non-default Redis ports and password containing reserved URL characters, spaces and Unicode", flush=True)

            for name, password in [("missing-password", ""), ("wrong-password", "do-not-leak-this-password")]:
                _, child, log = spawn(name, redis_port, password, wait_ready=False)
                code = child.wait(timeout=15)
                require(code != 0, "secured Redis accepted an absent/wrong password")
                text = log.read_text()
                require(secret not in text and "do-not-leak-this-password" not in text, "Redis password leaked into logs")
            print("PASS absent/wrong Redis password fails startup without leaking secrets", flush=True)

            noauth_port = start_redis("no-password")
            plain, _, _ = spawn("blank-password", noauth_port, "")
            require(success(create(plain, "no-auth", target, headers={"Host": "v1.mk"})[2]), "blank Redis password failed")
            stats = redis_call(noauth_port, 0, "INFO", "commandstats")
            require("cmdstat_auth:" not in stats or "cmdstat_auth:calls=0," in stats,
                    "blank password incorrectly sent Redis AUTH")
            print("PASS blank Redis password works without sending AUTH", flush=True)
        finally:
            for child in reversed(children):
                if child.poll() is None:
                    child.terminate()
                    try: child.wait(timeout=5)
                    except subprocess.TimeoutExpired: child.kill(); child.wait(timeout=5)
            for log in logs: log.close()
    print("All Redis credentials and shared-domain checks passed.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="target/release/Linkvirel")
    parser.add_argument("--redis-server", default="redis-server")
    run(parser.parse_args())
