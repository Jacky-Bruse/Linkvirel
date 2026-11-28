#!/usr/bin/env python3
"""Verify that a native Linkvirel binary plus its JSON is a complete deployment.

Uses only Python's standard library and an explicitly supplied redis-server.
Copies no frontend assets, scripts, Redis files, or logs into the deployment
folder. The application starts from a third, unrelated working directory and
is exercised over real HTTP against an isolated, temporary Redis using DB 3.
No existing Redis instance is contacted or changed.

Example:
    python3 scripts/embedded_smoke.py --binary target/release/Linkvirel \
        --redis-server /path/to/redis-server
"""

import argparse
import hashlib
from html.parser import HTMLParser
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from test_support import resolve_executable


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def redis_command(port, db, *parts):
    """Tiny RESP2 client; it only ever connects to the Redis started by this test."""
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        stream = sock.makefile("rb")

        def read():
            line = stream.readline()
            require(line.endswith(b"\r\n"), "Redis returned an incomplete RESP line")
            marker, value = line[:1], line[1:-2]
            if marker == b"+":
                return value.decode()
            if marker == b"-":
                raise RuntimeError("Temporary Redis error: " + value.decode())
            if marker == b":":
                return int(value)
            if marker == b"$":
                size = int(value)
                if size == -1:
                    return None
                require(size >= 0, "Invalid Redis bulk length")
                data = stream.read(size)
                require(len(data) == size and stream.read(2) == b"\r\n", "Incomplete Redis bulk value")
                return data.decode()
            raise RuntimeError("Unsupported Redis response: " + repr(line))

        def send(args):
            fields = [str(part).encode() for part in args]
            packet = b"*%d\r\n" % len(fields)
            for field in fields:
                packet += b"$%d\r\n" % len(field) + field + b"\r\n"
            sock.sendall(packet)
            return read()

        require(send(("SELECT", db)) == "OK", "Could not select temporary Redis DB")
        return send(parts)


def request(port, path, method="GET", body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        connection.close()


def raw_head(port, path):
    """Read actual HEAD wire bytes; HTTPResponse.read would hide an illegal body."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall((f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                      "User-Agent: Stash/5.0.0\r\nConnection: close\r\n\r\n").encode())
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            require(sum(map(len, chunks)) <= 65536, "HEAD response is unexpectedly large")
    header_block, separator, body = b"".join(chunks).partition(b"\r\n\r\n")
    require(separator, "HEAD response has no complete header block")
    lines = header_block.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        name, value = line.split(":", 1)
        headers[name.lower()] = value.strip()
    return status, headers, body


class ResourceReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []
        self.inline_styles = []
        self.in_style = False

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "link" and attrs.get("href"):
            self.references.append(attrs["href"])
        if tag in {"script", "img", "source", "audio", "video", "iframe", "embed"}:
            if attrs.get("src"):
                self.references.append(attrs["src"])
            if attrs.get("srcset"):
                self.references.extend(item.strip().split()[0] for item in attrs["srcset"].split(",") if item.strip())
            if attrs.get("poster"):
                self.references.append(attrs["poster"])
        if tag == "image":
            self.references.extend(attrs[name] for name in ("href", "xlink:href") if attrs.get(name))
        if attrs.get("style"):
            self.inline_styles.append(attrs["style"])
        if tag == "style":
            self.in_style = True

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, value):
        if self.in_style:
            self.inline_styles.append(value)


def css_references(source):
    # A CSS import may be quoted directly or wrapped in url().
    result = [match[1] for match in re.findall(r"url\(\s*(['\"]?)(.*?)\1\s*\)", source, re.I)]
    result.extend(re.findall(r"@import\s+['\"]([^'\"]+)['\"]", source, re.I))
    return result


def local_resource(reference, page_url):
    if reference.startswith(("#", "data:")):
        return None
    target = urlsplit(urljoin(page_url, reference))
    page = urlsplit(page_url)
    require(target.scheme == page.scheme and target.netloc == page.netloc,
            "Frontend depends on an external resource: " + reference)
    require(not target.username and not target.password, "Asset URL unexpectedly contains credentials")
    return urlunsplit(("", "", target.path or "/", target.query, ""))


def wait_for(check, process, description, timeout=15):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        require(process.poll() is None, f"{description} exited early (code {process.returncode})")
        try:
            if check():
                return
        except (OSError, RuntimeError, http.client.HTTPException) as error:
            last = error
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}: {last}")


def assert_deployment_files(directory, expected):
    entries = list(directory.iterdir())
    require({entry.name for entry in entries} == expected,
            "Deployment directory must contain only binary + JSON; found: "
            + repr(sorted(entry.name for entry in entries)))
    require(all(entry.is_file() and not entry.is_symlink() for entry in entries),
            "Deployment contains a directory or symbolic link")


def verify_assets(port):
    origin = f"http://127.0.0.1:{port}"
    status, headers, body = request(port, "/")
    require(status == 200 and body, "Embedded homepage was not served")
    require(headers.get("content-type", "").startswith("text/html"), "Homepage Content-Type is incorrect")
    html = body.decode("utf-8")
    require("Linkvirel" in html, "Homepage has no Linkvirel branding")
    parser = ResourceReferences()
    parser.feed(html)
    references = list(parser.references)
    for style in parser.inline_styles:
        references.extend(css_references(style))
    paths = {"/app.js", "/styles.css", "/logo.svg", "/logo.png", "/favicon.ico"}
    paths.update(path for ref in references if (path := local_resource(ref, origin + "/")))
    expected_types = {
        "/app.js": {"text/javascript", "application/javascript"},
        "/styles.css": {"text/css"},
        "/logo.svg": {"image/svg+xml"},
        "/logo.png": {"image/png"},
        "/favicon.ico": {"image/x-icon", "image/vnd.microsoft.icon"},
    }
    seen = set()
    while paths:
        path = paths.pop()
        if path in seen:
            continue
        seen.add(path)
        require(len(seen) <= 64, "Unexpectedly large frontend asset dependency tree")
        status, headers, body = request(port, path)
        require(status == 200 and body, "Embedded asset is missing or empty: " + path)
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        require(content_type and content_type != "text/html", "Asset has no valid Content-Type: " + path)
        if path in expected_types:
            require(content_type in expected_types[path], f"Incorrect Content-Type for {path}: {content_type}")
        if content_type == "text/css":
            for ref in css_references(body.decode("utf-8")):
                nested = local_resource(ref, origin + path)
                if nested:
                    paths.add(nested)
        elif content_type in {"text/javascript", "application/javascript"}:
            source = body.decode("utf-8")
            # Runtime JS imports, workers and importScripts must also be local.
            for ref in re.findall(r"(?:\bimport\s*\(|\bimportScripts\s*\(|\bnew\s+Worker\s*\()\s*['\"]([^'\"]+)['\"]", source):
                nested = local_resource(ref, origin + path)
                if nested:
                    paths.add(nested)
            for ref in re.findall(r"\b(?:import|export)\b[^;\n]*?\bfrom\s*['\"]([^'\"]+)['\"]", source):
                nested = local_resource(ref, origin + path)
                if nested:
                    paths.add(nested)
        elif content_type == "image/svg+xml":
            tree = ET.fromstring(body)
            require(tree.tag.rsplit("}", 1)[-1] == "svg", "Logo is not valid SVG")
            for element in tree.iter():
                for name, value in element.attrib.items():
                    if name.rsplit("}", 1)[-1] == "href":
                        nested = local_resource(value, origin + path)
                        if nested:
                            paths.add(nested)
        elif content_type == "image/png":
            require(body.startswith(b"\x89PNG\r\n\x1a\n"), "Invalid embedded PNG")
        elif path == "/favicon.ico":
            require(body.startswith(b"\x00\x00\x01\x00"), "Invalid embedded ICO")
        print(f"PASS embedded {path}: {content_type}, {len(body)} bytes", flush=True)
    print("PASS all HTML/CSS/JS/SVG asset dependencies are local; no CDN or external fonts", flush=True)


def terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def run(args):
    source = Path(args.binary).expanduser().resolve()
    redis_binary = resolve_executable(args.redis_server, description="redis-server")
    require(source.is_file(), "Build the native binary first: " + str(source))
    with tempfile.TemporaryDirectory(prefix="linkvirel-embedded-") as temporary:
        root = Path(temporary)
        deploy, redis_data, other, logs_dir = [root / name for name in
                                               ("deploy", "redis-data", "unrelated-cwd", "external-logs")]
        for directory in (deploy, redis_data, other, logs_dir):
            directory.mkdir()
        executable = deploy / ("Linkvirel.exe" if os.name == "nt" else "Linkvirel")
        shutil.copy2(source, executable)
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
        http_port, redis_port = free_port(), free_port()
        while redis_port == http_port:
            redis_port = free_port()
        config = {
            "host": "127.0.0.1", "port": http_port,
            "public_base_urls": [],
            "redis_host": "127.0.0.1", "redis_port": redis_port,
            "redis_password": "", "redis_db": 3,
            "redis_connections": 2, "redis_timeout_ms": 1000,
            "cache_capacity": 32, "cache_ttl_secs": 30,
            "cors_enabled": True, "api_token": "", "log_filter": "warn",
        }
        config_path = deploy / "Linkvirel.json"
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        expected = {executable.name, config_path.name}
        binary_hash = hashlib.sha256(executable.read_bytes()).digest()
        config_bytes = config_path.read_bytes()
        assert_deployment_files(deploy, expected)
        processes = []
        log_handles = []
        success = False
        try:
            redis_log = (logs_dir / "redis.log").open("wb")
            log_handles.append(redis_log)
            redis_process = subprocess.Popen(
                [str(redis_binary), "--bind", "127.0.0.1", "--port", str(redis_port),
                 "--daemonize", "no", "--save", "", "--appendonly", "no", "--dir", str(redis_data)],
                cwd=redis_data, stdout=redis_log, stderr=subprocess.STDOUT,
            )
            processes.append(redis_process)
            wait_for(lambda: redis_command(redis_port, 0, "PING") == "PONG",
                     redis_process, "isolated Redis")
            app_log = (logs_dir / "application.log").open("wb")
            log_handles.append(app_log)
            # The binary must discover JSON next to itself, without --config and
            # without using cwd, repository assets, or host environment values.
            env = dict(os.environ)
            env.update(LINKVIREL_PORT="1", LINKVIREL_REDIS_DB="15",
                       LINKVIREL_REDIS_HOST="invalid.invalid", UNRELATED_PORT="1")
            app = subprocess.Popen([str(executable)], cwd=other, env=env,
                                   stdout=app_log, stderr=subprocess.STDOUT)
            processes.append(app)
            wait_for(lambda: request(http_port, "/")[0] == 200, app, "standalone Linkvirel")
            assert_deployment_files(deploy, expected)
            print("PASS copied binary + split-field JSON start from unrelated cwd", flush=True)
            verify_assets(http_port)
            key = "embedded-check"
            target = "https://example.com/subscription?source=embedded-smoke"
            payload = json.dumps({"longUrl": target, "shortKey": key}).encode()
            status, _, body = request(http_port, "/short", "POST", payload,
                                      {"Content-Type": "application/json", "User-Agent": "Stash/5.0.0"})
            result = json.loads(body)
            expected_url = f"http://127.0.0.1:{http_port}/{key}"
            require(status == 200 and result.get("Code") == 1 and result.get("ShortUrl") == expected_url,
                    "Standalone short-link creation failed: " + repr(result))
            get_status, get_headers, _ = request(http_port, "/" + key, headers={"User-Agent": "Stash/5.0.0"})
            head_status, head_headers, head_body = raw_head(http_port, "/" + key)
            require(get_status == head_status == 302, "GET and HEAD redirect statuses differ")
            require(get_headers.get("location") == head_headers.get("location") == target,
                    "GET and HEAD Location values differ")
            require(head_body == b"", "HEAD has a response body on the wire")
            require(redis_command(redis_port, 3, "GET", key) == target, "Mapping was not saved in configured DB 3")
            require(redis_command(redis_port, 0, "GET", key) is None, "Mapping leaked into default DB 0")
            print("PASS standalone API, real DB 3 isolation and GET/HEAD redirect parity with empty HEAD body", flush=True)
            assert_deployment_files(deploy, expected)
            require(not list(other.iterdir()), "Application created files in unrelated cwd")
            success = True
        finally:
            for process in reversed(processes):
                terminate(process)
            for handle in log_handles:
                handle.close()
            if not success:
                for path in sorted(logs_dir.glob("*.log")):
                    print(f"--- {path.name} ---\n{path.read_text(errors='replace')[-5000:]}", file=sys.stderr)
        assert_deployment_files(deploy, expected)
        require(hashlib.sha256(executable.read_bytes()).digest() == binary_hash, "Application modified its executable")
        require(config_path.read_bytes() == config_bytes, "Application unexpectedly modified JSON configuration")
        require(not list(other.iterdir()), "Shutdown created files in unrelated cwd")
        print("PASS deployment stays exactly two unchanged files before, during and after execution", flush=True)
    print("All standalone embedded-delivery checks passed.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="target/release/Linkvirel", help="native Linkvirel executable")
    parser.add_argument("--redis-server", default="redis-server", help="path to a redis-server executable")
    arguments = parser.parse_args()
    try:
        run(arguments)
    except (AssertionError, OSError, RuntimeError, ValueError, subprocess.SubprocessError,
            http.client.HTTPException, ET.ParseError) as error:
        print(f"FAIL embedded delivery: {error}", file=sys.stderr)
        sys.exit(1)
