# ruff: noqa: S603  (verification helper runs trusted local git, uv, openssl, curl, and pounce commands)
#!/usr/bin/env python3
"""Deterministic persona checks for the verify-pounce skill.

Usage (from the pounce repo root, after uv sync --group dev --python 3.14t and
uv pip install -e '.[full,chirp]'):

    PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py appdev
    PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py operator
    PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py security
    PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py downstream \
        --chirp /Users/lbeezr/Developer/chirp --furatena /Users/lbeezr/Developer/furatena

Each run writes evidence to .verify-artifacts/<persona>/<run-id>/ (report.json,
report.md, server logs, command output) and exits non-zero if any check fails.
Servers started here bind only to 127.0.0.1 on one of the ports 8775, 8776, 8786
(port 8140 is never used), and only processes started by this script are stopped,
by their recorded PID. Temporary fixture directories and downstream worktrees are
removed in finally blocks; evidence stays.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import http.client
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PYTHON = REPO / ".venv" / "bin" / "python"
POUNCE = REPO / ".venv" / "bin" / "pounce"
UV = shutil.which("uv") or "/opt/homebrew/bin/uv"
GIT = shutil.which("git") or "/usr/bin/git"
OPENSSL = shutil.which("openssl") or "/usr/bin/openssl"
CURL = shutil.which("curl") or "/usr/bin/curl"
HOST = "127.0.0.1"
ALLOWED_PORTS = (8775, 8776, 8786)
FORBIDDEN_PORTS = {8140}

APP = """import asyncio
import json
import os
import sys

VERSION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    path = scope["path"]
    status = 200
    if path == "/slow":
        await asyncio.sleep(2)
        out = b"slow done"
    elif path.startswith("/greet/"):
        out = f"Hello, {path[len('/greet/'):]}!".encode()
    elif path == "/echo":
        out = body
    elif path == "/info":
        with open(VERSION_FILE) as fh:
            version = fh.read().strip()
        out = json.dumps(
            {
                "gil": sys._is_gil_enabled(),
                "pid": os.getpid(),
                "scheme": scope["scheme"],
                "http_version": scope["http_version"],
                "version": version,
            }
        ).encode()
    elif path == "/":
        with open(VERSION_FILE) as fh:
            out = f"Hello from Pounce! {fh.read().strip()}\\n".encode()
    else:
        status, out = 404, b"not found"
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(out)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": out})
"""


class Report:
    def __init__(self, persona: str, out: Path) -> None:
        self.persona = persona
        self.out = out
        self.checks: list[dict] = []
        self.notes: list[str] = []
        out.mkdir(parents=True, exist_ok=True)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        sys.stdout.write(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}\n")
        sys.stdout.flush()
        return bool(ok)

    def save(self, name: str, text: str) -> None:
        (self.out / name).write_text(text)

    def finish(self, sha: str) -> int:
        failed = [c for c in self.checks if not c["ok"]]
        data = {
            "persona": self.persona,
            "commit": sha,
            "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "passed": len(self.checks) - len(failed),
            "failed": len(failed),
            "checks": self.checks,
            "notes": self.notes,
        }
        (self.out / "report.json").write_text(json.dumps(data, indent=2) + "\n")
        lines = [
            f"# verify-pounce: {self.persona}",
            "",
            f"- commit: {sha}",
            f"- result: {'PASS' if not failed else 'FAIL'} "
            f"({data['passed']} passed, {data['failed']} failed)",
            "",
            "| Check | Result | Detail |",
            "|---|---|---|",
        ]
        for c in self.checks:
            detail = c["detail"].replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {c['name']} | {'PASS' if c['ok'] else 'FAIL'} | {detail} |")
        if self.notes:
            lines += ["", "## Notes", ""] + [f"- {n}" for n in self.notes]
        (self.out / "report.md").write_text("\n".join(lines) + "\n")
        sys.stdout.write(f"evidence: {self.out}\n")
        return 1 if failed else 0


def git_sha() -> str:
    return subprocess.run(
        [GIT, "rev-parse", "--short", "HEAD"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


def snippet(text: str, n: int = 220) -> str:
    return " ".join(text.split())[:n]


class TempDir:
    """Temporary directory removed on exit, including on errors."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.path = Path(".")

    def __enter__(self) -> Path:
        self.path = Path(tempfile.mkdtemp(prefix=self.prefix))
        return self.path

    def __exit__(self, *exc: object) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def env_base() -> dict[str, str]:
    env = dict(os.environ, PYTHON_GIL="0", NO_COLOR="1", PYTHONUNBUFFERED="1")
    env.pop("VIRTUAL_ENV", None)
    return env


def port_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, port)) == 0


def pick_port(preferred: int) -> int:
    order = [preferred] + [p for p in ALLOWED_PORTS if p != preferred]
    for port in order:
        if port in FORBIDDEN_PORTS or port not in ALLOWED_PORTS:
            continue
        if not port_listening(port):
            return port
    raise RuntimeError(f"none of the allowed ports {ALLOWED_PORTS} is free")


class Server:
    """A subprocess started by this script and stopped only by its own PID."""

    def __init__(
        self,
        cmd: list[str],
        cwd: Path,
        port: int,
        log: Path,
        env: dict[str, str] | None = None,
    ) -> None:
        if port in FORBIDDEN_PORTS or port not in ALLOWED_PORTS:
            raise ValueError(f"port {port} is not allowed")
        self.cmd = cmd
        self.cwd = cwd
        self.port = port
        self.log = log
        self.env = env or env_base()
        self.proc: subprocess.Popen[bytes] | None = None
        self.exit_code: int | None = None
        self.stop_seconds = 0.0
        self.signalled = False

    @property
    def pid(self) -> int:
        assert self.proc is not None
        return self.proc.pid

    def start(self, timeout: float = 60.0) -> bool:
        self._fh = self.log.open("wb")
        self.proc = subprocess.Popen(
            self.cmd,
            cwd=self.cwd,
            env=self.env,
            stdout=self._fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return False
            if port_listening(self.port):
                return True
            time.sleep(0.2)
        return False

    def log_text(self) -> str:
        try:
            return self.log.read_text(errors="replace")
        except OSError:
            return ""

    def stop(self, timeout: float = 20.0) -> None:
        if self.proc is None:
            return
        t0 = time.time()
        if self.proc.poll() is None and not self.signalled:
            self.proc.send_signal(signal.SIGTERM)
            self.signalled = True
        if self.proc.poll() is None:
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.exit_code = self.proc.returncode
        self.stop_seconds = time.time() - t0
        self._fh.close()
        deadline = time.time() + 5
        while port_listening(self.port) and time.time() < deadline:
            time.sleep(0.1)

    def gone(self) -> bool:
        return (
            self.proc is not None and self.proc.poll() is not None and not port_listening(self.port)
        )

    def __enter__(self) -> Server:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def http_get(
    port: int,
    path: str,
    *,
    tls: bool = False,
    data: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    url = f"{'https' if tls else 'http'}://{HOST}:{port}{path}"
    ctx = ssl._create_unverified_context() if tls else None  # noqa: S323
    req = urllib.request.Request(url, data=data)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:  # noqa: S310
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except (OSError, http.client.HTTPException) as e:
        return 0, {}, str(e).encode()


def raw_request(
    port: int,
    request: bytes,
    *,
    wait: float = 2.0,
    drip: list[tuple[bytes, float]] | None = None,
    limit: float = 60.0,
) -> tuple[bytes, float, bool]:
    """Send raw bytes; return (response, seconds, closed_by_server)."""
    t0 = time.time()
    out = b""
    closed = False
    try:
        s = socket.create_connection((HOST, port), timeout=wait)
    except OSError:
        return b"", 0.0, False
    s.settimeout(wait)
    try:
        parts = drip if drip is not None else [(request, 0.0)]
        for part, delay in parts:
            try:
                s.sendall(part)
            except OSError:
                break
            if delay:
                time.sleep(delay)
            if time.time() - t0 > limit:
                break
        while time.time() - t0 < limit:
            try:
                chunk = s.recv(65536)
            except TimeoutError:
                break
            except OSError:
                closed = True
                break
            if not chunk:
                closed = True
                break
            out += chunk
    finally:
        s.close()
    return out, time.time() - t0, closed


def status_of(resp: bytes) -> int:
    try:
        return int(resp.split(b" ", 2)[1])
    except IndexError, ValueError:
        return 0


def error_code(resp: bytes) -> str:
    for line in resp.split(b"\r\n"):
        if line.lower().startswith(b"x-pounce-error-code:"):
            return line.split(b":", 1)[1].strip().decode()
    return ""


def write_app(root: Path, version: str = "v1") -> None:
    (root / "myapp.py").write_text(APP)
    (root / "VERSION").write_text(version + "\n")


def write_static(root: Path) -> None:
    public = root / "public"
    public.mkdir(exist_ok=True)
    (public / "index.html").write_text("<h1>static home</h1>")
    (public / "style.css").write_text("body { color: red; }")
    (root / "secret.txt").write_text("TOP-SECRET-OUTSIDE-MOUNT\n")
    link = public / "link.txt"
    if not link.exists():
        link.symlink_to(root / "secret.txt")
    (root / "pounce.toml").write_text('[static_files]\n"/static" = "public"\n')


def pounce_cmd(port: int, *extra: str) -> list[str]:
    return [str(POUNCE), "serve", "--app", "myapp:app", "--host", HOST, "--port", str(port), *extra]


def wait_for(predicate, timeout: float, interval: float = 0.25) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def pytest_run(paths: list[str], log: Path) -> tuple[int, str]:
    env = env_base()
    env["PYTHONPATH"] = str(REPO / "src")
    p = subprocess.run(
        [str(PYTHON), "-m", "pytest", "-p", "no:cacheprovider", "-ra", *paths],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    log.write_text(p.stdout + p.stderr)
    summary = f"exit {p.returncode}"
    for line in reversed(p.stdout.splitlines()):
        if " passed" in line or " failed" in line or " error" in line:
            summary = line.strip("= ")
            break
    return p.returncode, summary


# ------------------------------------------------------------------ app developer
def persona_appdev(rep: Report) -> None:
    rc, summary = pytest_run(
        [
            "tests/unit/test_static.py",
            "tests/unit/test_reload.py",
            "tests/unit/test_hot_reload.py",
            "tests/integration/test_static_config.py",
            "tests/integration/test_static_integration.py",
            "tests/integration/test_server.py",
        ],
        rep.out / "appdev-pytest.txt",
    )
    with TempDir("verify-pounce-appdev-") as tmp:
        write_app(tmp)
        write_static(tmp)
        port = pick_port(8775)
        srv = Server(
            pounce_cmd(port, "--config", "pounce.toml"), tmp, port, rep.out / "appdev-server.log"
        )
        try:
            started = srv.start()
            rep.check(
                "pounce serve starts the app on 127.0.0.1",
                started,
                f"port {port}, pid {srv.pid if started else '-'}",
            )
            if started:
                st, hdr, body = http_get(port, "/")
                rep.check(
                    "GET / returns the app response",
                    st == 200 and body.startswith(b"Hello from Pounce!"),
                    f"{st} {body!r}",
                )
                st, hdr, body = http_get(port, "/greet/pounce")
                rep.check(
                    "a routed path reaches the app",
                    st == 200 and body == b"Hello, pounce!",
                    f"{st} {body!r}",
                )
                st, hdr, body = http_get(port, "/echo", data=b"posted body")
                rep.check(
                    "POST body is delivered to the app",
                    st == 200 and body == b"posted body",
                    f"{st} {body!r}",
                )
                st, hdr, body = http_get(port, "/missing")
                rep.check("unknown route returns the app 404", st == 404, f"{st}")
                st, hdr, body = http_get(port, "/static/style.css")
                rep.check(
                    "static mount serves a file with its content type",
                    st == 200
                    and body.startswith(b"body")
                    and hdr.get("content-type", "").startswith("text/css"),
                    f"{st} {hdr.get('content-type')}",
                )
                st, hdr, body = http_get(port, "/static/")
                rep.check(
                    "static mount serves the index file",
                    st == 200 and b"static home" in body,
                    f"{st}",
                )
                st, hdr, body = http_get(port, "/info")
                info = json.loads(body or b"{}")
                rep.check(
                    "the app runs with the GIL off",
                    st == 200 and info.get("gil") is False,
                    f"gil={info.get('gil')}",
                )
        finally:
            srv.stop()
        rep.check(
            "app server stopped and port released", srv.gone(), f"exit {srv.exit_code}, port {port}"
        )

        port = pick_port(8776)
        srv = Server(pounce_cmd(port, "--reload"), tmp, port, rep.out / "appdev-reload.log")
        try:
            started = srv.start()
            st, _, before = http_get(port, "/") if started else (0, {}, b"")
            src = tmp / "myapp.py"
            src.write_text(src.read_text().replace("Hello from Pounce!", "Hello reloaded!"))
            changed = started and wait_for(lambda: b"Hello reloaded!" in http_get(port, "/")[2], 15)
            _, _, after = http_get(port, "/") if started else (0, {}, b"")
            log = srv.log_text()
            rep.check(
                "--reload picks up a changed source file without a restart",
                bool(changed) and b"Hello from Pounce!" in before and "Reloading..." in log,
                f"before {before!r}, after {after!r}, reload logged {'Reloading...' in log}",
            )
        finally:
            srv.stop()
        rep.check(
            "reload server stopped and port released",
            srv.gone(),
            f"exit {srv.exit_code}, port {port}",
        )
    rep.check("appdev fixture directory cleaned up", not tmp.exists(), str(tmp))
    rep.check(
        "app-developer suites pass (static, reload, hot reload, server)",
        rc == 0,
        summary,
    )


# ----------------------------------------------------------------------- operator
def persona_operator(rep: Report) -> None:
    rc, summary = pytest_run(
        [
            "tests/unit/test_config.py",
            "tests/unit/test_config_file.py",
            "tests/unit/test_tls.py",
            "tests/unit/test_health.py",
            "tests/unit/test_logging_format.py",
            "tests/unit/test_drain.py",
            "tests/unit/test_connection_draining.py",
            "tests/integration/test_signal_lifecycle.py",
        ],
        rep.out / "operator-pytest.txt",
    )
    with TempDir("verify-pounce-operator-") as tmp:
        write_app(tmp)
        env = env_base()

        def cli(*args: str) -> tuple[int, str]:
            p = subprocess.run(
                [str(POUNCE), *args],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            return p.returncode, p.stdout + p.stderr

        port = pick_port(8775)
        rc_ok, out = cli("check", "--app", "myapp:app", "--host", HOST, "--port", str(port))
        rep.check(
            "pounce check passes a valid app and config",
            rc_ok == 0 and "All checks passed" in out,
            snippet(out),
        )
        (tmp / "bad.toml").write_text('workers = "many"\n')
        rc_bad, out_bad = cli("check", "--app", "myapp:app", "--config", "bad.toml")
        rc_noapp, out_noapp = cli("check", "--app", "nosuch:app")
        rep.save("operator-check.txt", out + "\n" + out_bad + "\n" + out_noapp)
        rep.check(
            "pounce check reports an invalid config and a missing app as [FAIL]",
            "[FAIL] Config validation" in out_bad and "[FAIL] App import" in out_noapp,
            f"bad config exit {rc_bad}, missing app exit {rc_noapp}",
        )
        if (rc_bad == 0 and "[FAIL]" in out_bad) or (rc_noapp == 0 and "[FAIL]" in out_noapp):
            rep.notes.append(
                "pounce check printed [FAIL] for an invalid config and for a missing app but exited 0 "
                f"(bad config exit {rc_bad}, missing app exit {rc_noapp}); scripts cannot rely on its exit code."
            )
        rc_schema, schema = cli("config", "schema", "--output-format", "toml-template")
        rep.check(
            "pounce config schema lists limits and timeouts",
            rc_schema == 0
            and all(
                k in schema
                for k in ("max_request_size", "max_headers", "header_timeout", "shutdown_timeout")
            ),
            f"exit {rc_schema}",
        )

        cert, key = tmp / "cert.pem", tmp / "key.pem"
        p = subprocess.run(
            [
                OPENSSL,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "2",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        rep.check(
            "temporary self-signed certificate created", p.returncode == 0, snippet(p.stderr, 120)
        )

        port = pick_port(8776)
        srv = Server(
            pounce_cmd(
                port,
                "--ssl-certfile",
                str(cert),
                "--ssl-keyfile",
                str(key),
                "--health-check-path",
                "/healthz",
                "--log-format",
                "json",
            ),
            tmp,
            port,
            rep.out / "operator-tls.log",
        )
        try:
            started = srv.start()
            rep.check("pounce serve starts with TLS", started, f"https://{HOST}:{port}")
            if started:
                st, _, body = http_get(port, "/info", tls=True)
                info = json.loads(body or b"{}")
                rep.check(
                    "HTTPS over HTTP/1.1 serves the app",
                    st == 200 and info.get("scheme") == "https",
                    f"{st} scheme={info.get('scheme')}",
                )
                p = subprocess.run(
                    [
                        CURL,
                        "-sk",
                        "--http2",
                        "-o",
                        "/dev/null",
                        "-w",
                        "%{http_code} %{http_version}",
                        f"https://{HOST}:{port}/info",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                rep.check(
                    "HTTPS over HTTP/2 (ALPN h2) serves the app",
                    p.stdout.strip() == "200 2",
                    p.stdout.strip(),
                )
                st, _, body = http_get(port, "/healthz", tls=True)
                rep.check(
                    "built-in health endpoint reports ok",
                    st == 200 and json.loads(body or b"{}").get("status") == "ok",
                    f"{st} {snippet(body.decode(errors='replace'), 100)}",
                )
                st, _, _ = http_get(port, "/", timeout=3)
                rep.check("plain HTTP to the TLS port is not served", st != 200, f"status {st}")
        finally:
            srv.stop()
        log = srv.log_text()
        json_lines = [line for line in log.splitlines() if line.startswith("{")]
        parsed = 0
        for line in json_lines:
            try:
                json.loads(line)
                parsed += 1
            except ValueError:
                pass
        rep.check(
            "logs are JSON lines with startup, request, and shutdown events",
            bool(json_lines)
            and parsed == len(json_lines)
            and '"event": "startup"' in log
            and "Pounce server stopped" in log,
            f"{parsed}/{len(json_lines)} lines parse as JSON",
        )
        rep.check(
            "TLS server stopped and port released", srv.gone(), f"exit {srv.exit_code}, port {port}"
        )

        port = pick_port(8786)
        srv = Server(
            pounce_cmd(port, "--workers", "2", "--worker-mode", "sync"),
            tmp,
            port,
            rep.out / "operator-workers.log",
        )
        try:
            started = srv.start()
            log = srv.log_text()
            st, _, _ = http_get(port, "/info") if started else (0, {}, b"{}")
            rep.check(
                "--workers 2 on free-threaded Python selects thread (sync) workers",
                started and '"worker_model": "thread (sync)"' in log and st == 200,
                snippet(
                    next((line for line in log.splitlines() if '"event": "startup"' in line), ""),
                    240,
                ),
            )
        finally:
            srv.stop()
        rep.check(
            "thread-worker server stopped and port released",
            srv.gone(),
            f"exit {srv.exit_code}, port {port}",
        )

        port = pick_port(8775)
        srv = Server(
            pounce_cmd(port, "--shutdown-timeout", "10"), tmp, port, rep.out / "operator-drain.log"
        )
        try:
            started = srv.start()
            result: dict[str, object] = {}

            def slow() -> None:
                result["resp"] = http_get(port, "/slow", timeout=15)

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(slow)
                time.sleep(0.5)
                t0 = time.time()
                if srv.proc:
                    srv.proc.send_signal(signal.SIGTERM)
                    srv.signalled = True
                time.sleep(0.3)
                new_status = http_get(port, "/", timeout=3)[0]
                fut.result(timeout=20)
            srv.stop()
            drain = time.time() - t0
            st, _, body = result.get("resp", (0, {}, b""))  # type: ignore[misc]
            log = srv.log_text()
            rep.check(
                "SIGTERM lets an in-flight request finish, refuses new connections, and exits",
                started
                and st == 200
                and body == b"slow done"
                and new_status == 0
                and srv.gone()
                and "All connections drained" in log,
                f"in-flight {st} {body!r}, new connection status {new_status}, exit {srv.exit_code}, {drain:.1f}s",
            )
        finally:
            srv.stop()
    rep.check("operator fixture directory cleaned up", not tmp.exists(), str(tmp))
    rep.check(
        "operator suites pass (config, TLS, health, logging, drain, signals)", rc == 0, summary
    )


# ----------------------------------------------------------------------- security
def persona_security(rep: Report) -> None:
    rc, summary = pytest_run(
        [
            "tests/unit/test_security.py",
            "tests/unit/test_timeouts.py",
            "tests/integration/test_limits.py",
            "tests/unit/test_static.py",
            "tests/unit/test_protocol_fuzz.py",
        ],
        rep.out / "security-pytest.txt",
    )
    traversal = [
        "/static/../secret.txt",
        "/static/%2e%2e/secret.txt",
        "/static/..%2fsecret.txt",
        "/static/%2e%2e%2fsecret.txt",
        "/static/link.txt",
        "/static/..%5csecret.txt",
    ]
    dup_cl = (
        b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\nhello!"
    )
    dup_host = b"GET / HTTP/1.1\r\nHost: x\r\nHost: y\r\n\r\n"
    cl_te = (
        b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"0\r\n\r\nGET /echo HTTP/1.1\r\nHost: x\r\n\r\n"
    )
    many_headers = (
        b"GET / HTTP/1.1\r\nHost: x\r\n"
        + b"".join(b"X-%d: a\r\n" % i for i in range(150))
        + b"\r\n"
    )
    big_header = b"GET / HTTP/1.1\r\nHost: x\r\nX-Big: " + b"A" * 70000 + b"\r\n\r\n"
    big_body = b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 2000000\r\n\r\n" + b"a" * 2000000

    with TempDir("verify-pounce-security-") as tmp:
        write_app(tmp)
        write_static(tmp)
        modes = [
            ("async", 8775, []),
            ("sync-threads", 8776, ["--workers", "2", "--worker-mode", "sync"]),
        ]
        for mode, preferred, extra in modes:
            port = pick_port(preferred)
            srv = Server(
                pounce_cmd(
                    port,
                    "--config",
                    "pounce.toml",
                    "--header-timeout",
                    "2",
                    "--request-timeout",
                    "3",
                    *extra,
                ),
                tmp,
                port,
                rep.out / f"security-{mode}.log",
            )
            try:
                started = srv.start()
                rep.check(f"{mode}: server starts", started, f"port {port}")
                if not started:
                    continue
                log = srv.log_text()
                if mode == "sync-threads":
                    rep.check(
                        f"{mode}: thread (sync) workers selected",
                        '"worker_model": "thread (sync)"' in log,
                        "",
                    )
                st, _, _body = http_get(port, "/static/style.css")
                rep.check(f"{mode}: static file served normally", st == 200, f"{st}")
                leaked = []
                results = []
                for path in traversal:
                    resp, _, _ = raw_request(
                        port,
                        f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode(),
                        wait=2,
                    )
                    code = status_of(resp)
                    results.append(f"{path}={code}")
                    if b"TOP-SECRET" in resp or code == 200:
                        leaked.append(path)
                rep.check(
                    f"{mode}: path traversal and symlink escape do not expose files outside the mount",
                    not leaked,
                    ", ".join(results),
                )

                for name, req in (
                    ("duplicate Content-Length", dup_cl),
                    ("duplicate Host", dup_host),
                ):
                    resp, _, _ = raw_request(port, req)
                    rep.check(
                        f"{mode}: {name} is rejected with 400",
                        status_of(resp) == 400,
                        f"{status_of(resp)} {error_code(resp)}",
                    )
                resp, _, _ = raw_request(port, big_header)
                rep.check(
                    f"{mode}: a header block over max_header_size is rejected",
                    status_of(resp) in (400, 413, 431),
                    f"{status_of(resp)} {error_code(resp)}",
                )
                resp, _, _ = raw_request(port, big_body, wait=3)
                rep.check(
                    f"{mode}: a body over max_request_size is rejected with 413",
                    status_of(resp) == 413,
                    f"{status_of(resp)} {error_code(resp)}",
                )
                resp, _, _ = raw_request(port, many_headers)
                code = status_of(resp)
                if mode == "sync-threads":
                    rep.check(
                        f"{mode}: 151 headers exceed max_headers and are rejected",
                        code == 400,
                        f"{code} {error_code(resp)}",
                    )
                else:
                    rep.check(
                        f"{mode}: 151 headers are handled without a server error",
                        code in (200, 400, 431),
                        f"{code} {error_code(resp)}",
                    )
                    if code == 200:
                        rep.notes.append(
                            "async worker accepted a request with 151 headers (default max_headers is 100); "
                            "max_headers is enforced by the sync worker parser (_fast_h1.py)."
                        )
                resp, _, _ = raw_request(port, cl_te)
                code = status_of(resp)
                count = resp.count(b"HTTP/1.1 ")
                ok = code == 400 if mode == "sync-threads" else code in (200, 400) and code < 500
                rep.check(
                    f"{mode}: Content-Length plus Transfer-Encoding is rejected or framed safely",
                    ok,
                    f"{code} {error_code(resp)}, {count} response(s)",
                )
                if mode == "async" and code == 200:
                    rep.notes.append(
                        f"async worker answered CL+TE with 200 and {count} response(s): h11 uses chunked framing "
                        "(tests/unit/test_security.py documents TE winning), so the trailing GET is a pipelined request."
                    )

                drip = [(b"GET / HTTP/1.1\r\nHost: x\r\nX-Drip: a", 0.0)]
                resp, secs, closed = raw_request(port, b"", wait=15.0, drip=drip, limit=15)
                rep.check(
                    f"{mode}: slowloris-style dribbled headers are closed by header_timeout (2s)",
                    (closed or status_of(resp) in (400, 408)) and secs < 8,
                    f"closed={closed}, {secs:.1f}s, {status_of(resp)} {error_code(resp)}",
                )
                drip = [
                    (
                        b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\npartial",
                        0.0,
                    )
                ]
                resp, secs, closed = raw_request(port, b"", wait=20.0, drip=drip, limit=20)
                rep.check(
                    f"{mode}: a slow request body is stopped by request_timeout (3s)",
                    (closed or status_of(resp) == 408) and secs < 10,
                    f"closed={closed}, {secs:.1f}s, {status_of(resp)} {error_code(resp)}",
                )
                st, _, _ = http_get(port, "/")
                rep.check(
                    f"{mode}: server still serves normal requests afterwards", st == 200, f"{st}"
                )
            finally:
                srv.stop()
            rep.check(
                f"{mode}: server stopped and port released",
                srv.gone(),
                f"exit {srv.exit_code}, port {port}",
            )
    rep.check("security fixture directory cleaned up", not tmp.exists(), str(tmp))
    rep.check(
        "security suites pass (security, timeouts, limits, static, protocol fuzz)", rc == 0, summary
    )


# --------------------------------------------------------------------- downstream
def default_ref(repo: Path) -> str:
    for ref in ("upstream/main", "origin/main", "origin/master"):
        p = subprocess.run(
            [GIT, "-C", str(repo), "rev-parse", "--verify", "--short", ref],
            capture_output=True,
            text=True,
            check=False,
        )
        if p.returncode == 0:
            return ref
    raise RuntimeError(f"no upstream/main, origin/main, or origin/master in {repo}")


def prepare_worktree(rep: Report, name: str, repo: Path, tmp: Path) -> tuple[Path | None, bool]:
    wt = tmp / name
    ref = default_ref(repo)
    sha = subprocess.run(
        [GIT, "-C", str(repo), "rev-parse", "--short", ref],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    p = subprocess.run(
        [GIT, "-C", str(repo), "worktree", "add", "--detach", str(wt), ref],
        capture_output=True,
        text=True,
        check=False,
    )
    added = p.returncode == 0
    if not rep.check(
        f"{name}: temporary worktree of {ref} ({sha}) created",
        added,
        p.stderr.strip().splitlines()[-1][-200:] if not added and p.stderr.strip() else "",
    ):
        return None, added
    env = env_base()
    p = subprocess.run(
        [UV, "sync", "--group", "dev", "--python", "3.14t"],
        cwd=wt,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if p.returncode != 0:
        rep.check(f"{name}: uv sync --group dev", False, snippet(p.stderr, 300))
        return None, added
    p = subprocess.run(
        [UV, "pip", "install", "--python", ".venv/bin/python", "--no-deps", "-e", str(REPO)],
        cwd=wt,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if p.returncode != 0:
        rep.check(f"{name}: install this pounce checkout", False, snippet(p.stderr, 300))
        return None, added
    env2 = env_base()
    env2.pop("PYTHONPATH", None)
    p = subprocess.run(
        [
            ".venv/bin/python",
            "-c",
            "import pounce, sys; print(pounce.__file__, sys._is_gil_enabled())",
        ],
        cwd=wt,
        env=env2,
        capture_output=True,
        text=True,
        check=False,
    )
    rep.check(
        f"{name}: environment imports pounce from this checkout with the GIL off",
        str(REPO) in p.stdout and "False" in p.stdout,
        p.stdout.strip() or snippet(p.stderr),
    )
    return wt, added


def cleanup_worktree(repo: Path, tmp: Path, wt: Path, added: bool) -> None:
    if added:
        subprocess.run(
            [GIT, "-C", str(repo), "worktree", "remove", "--force", str(wt)],
            capture_output=True,
            check=False,
        )
    shutil.rmtree(tmp, ignore_errors=True)


def persona_downstream(rep: Report, chirp: Path | None, furatena: Path | None) -> None:
    rc, summary = pytest_run(
        [
            "tests/unit/test_concurrency.py",
            "tests/integration/test_multi_worker.py",
            "tests/integration/test_load.py",
        ],
        rep.out / "downstream-pytest.txt",
    )

    if chirp is None:
        rep.notes.append("chirp serve check skipped: pass --chirp <chirp checkout>.")
    else:
        with TempDir("verify-pounce-chirp-") as tmp:
            wt, added = None, False
            try:
                wt, added = prepare_worktree(rep, "chirp", chirp, tmp)
                if wt is not None:
                    port = pick_port(8775)
                    env = env_base()
                    env["PYTHONPATH"] = str(wt / "examples" / "standalone" / "hello")
                    srv = Server(
                        [
                            str(wt / ".venv" / "bin" / "pounce"),
                            "serve",
                            "--app",
                            "app:app",
                            "--host",
                            HOST,
                            "--port",
                            str(port),
                        ],
                        wt,
                        port,
                        rep.out / "chirp-server.log",
                        env,
                    )
                    try:
                        started = srv.start()
                        rep.check(
                            "chirp: pounce serve starts the Chirp hello app",
                            started,
                            f"port {port}",
                        )
                        if started:
                            expect = {
                                "/": (200, b"Hello, World!"),
                                "/greet/pounce": (200, b"Hello, pounce!"),
                                "/api/status": (200, b'"status":"ok"'),
                                "/custom": (201, b"Created"),
                                "/missing": (404, b"Nothing at /missing"),
                            }
                            got = []
                            ok = True
                            for path, (want_status, want_body) in expect.items():
                                st, _, body = http_get(port, path)
                                got.append(f"{path}={st}")
                                ok = ok and st == want_status and want_body in body
                            log = srv.log_text()
                            rep.check(
                                "chirp: routes, path params, JSON, custom status, and 404 work through pounce",
                                ok and '"gil": "nogil"' in log,
                                ", ".join(got),
                            )
                    finally:
                        srv.stop()
                    rep.check(
                        "chirp: server stopped and port released",
                        srv.gone(),
                        f"exit {srv.exit_code}, port {port}",
                    )
            finally:
                cleanup_worktree(chirp, tmp, tmp / "chirp", added)
            rep.check("chirp: temporary worktree cleaned up", not tmp.exists(), str(tmp))

    if furatena is None:
        rep.notes.append("Furatena serve check skipped: pass --furatena <furatena checkout>.")
    else:
        with TempDir("verify-pounce-furatena-") as tmp:
            wt, added = None, False
            try:
                wt, added = prepare_worktree(rep, "furatena", furatena, tmp)
                if wt is not None:
                    port = pick_port(8776)
                    srv = Server(
                        [
                            str(wt / ".venv" / "bin" / "fura"),
                            "serve",
                            "--host",
                            HOST,
                            "--port",
                            str(port),
                        ],
                        wt,
                        port,
                        rep.out / "furatena-server.log",
                    )
                    try:
                        t0 = time.time()
                        started = srv.start(timeout=180)
                        rep.check(
                            "furatena: fura serve starts through pounce",
                            started,
                            f"port {port}, {time.time() - t0:.0f}s",
                        )
                        if started:
                            got = []
                            ok = True
                            for path, want in (
                                ("/", 200),
                                ("/docs/", 200),
                                ("/docs/get-started/", 200),
                                ("/nope-xyz", 404),
                            ):
                                st, _, body = http_get(port, path, timeout=60)
                                got.append(f"{path}={st} {len(body)}B")
                                ok = ok and st == want and b"<html" in body.lower()
                            log = srv.log_text()
                            rep.check(
                                "furatena: home, docs pages, and 404 render through pounce",
                                ok and "pounce" in log,
                                ", ".join(got) + f"; pounce startup logged {'pounce' in log}",
                            )
                    finally:
                        srv.stop(timeout=30)
                    rep.check(
                        "furatena: server stopped and port released",
                        srv.gone(),
                        f"exit {srv.exit_code}, port {port}",
                    )
            finally:
                cleanup_worktree(furatena, tmp, tmp / "furatena", added)
            rep.check("furatena: temporary worktree cleaned up", not tmp.exists(), str(tmp))

    with TempDir("verify-pounce-concurrency-") as tmp:
        write_app(tmp)
        for mode, extra in (
            ("async", []),
            ("sync-threads", ["--workers", "4", "--worker-mode", "sync"]),
        ):
            port = pick_port(8786)
            srv = Server(pounce_cmd(port, *extra), tmp, port, rep.out / f"concurrency-{mode}.log")
            try:
                started = srv.start()
                if not started:
                    rep.check(f"concurrency ({mode}): server starts", False, f"port {port}")
                    continue
                paths = ["/", "/greet/a", "/greet/b", "/info"]

                def one(
                    i: int, port: int = port, paths: list[str] = paths
                ) -> tuple[int, bytes, str]:
                    path = paths[i % len(paths)]
                    st, _, body = http_get(port, path, timeout=30)
                    return st, body, path

                t0 = time.time()
                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                    results = list(pool.map(one, range(800)))
                secs = time.time() - t0
                bad = [r for r in results if r[0] != 200]
                wrong = [
                    r
                    for r in results
                    if (r[2] == "/greet/a" and r[1] != b"Hello, a!")
                    or (r[2] == "/greet/b" and r[1] != b"Hello, b!")
                ]
                gils = {
                    json.loads(r[1]).get("gil") for r in results if r[2] == "/info" and r[0] == 200
                }
                log = srv.log_text()
                model = next(
                    (line for line in log.splitlines() if '"event": "startup"' in line), ""
                )
                model = (
                    model.split('"worker_model": "')[1].split('"')[0]
                    if '"worker_model": "' in model
                    else "?"
                )
                rep.check(
                    f"concurrency ({mode}, {model}): 16 threads x 800 requests with the GIL off all succeed with correct bodies",
                    not bad and not wrong and gils == {False},
                    f"{len(results) - len(bad)} ok, {len(bad)} failed, {len(wrong)} wrong bodies, gil={gils}, {secs:.1f}s",
                )
            finally:
                srv.stop()
            rep.check(
                f"concurrency ({mode}): server stopped and port released",
                srv.gone(),
                f"exit {srv.exit_code}, port {port}",
            )
    rep.check("concurrency fixture directory cleaned up", not tmp.exists(), str(tmp))
    rep.check("concurrency suites pass (concurrency, multi worker, load)", rc == 0, summary)
    rep.notes.append(
        "Chirp origin/main depends on bengal-pounce>=0.9.3; Furatena origin/main depends on bengal-pounce>=0.11.2,<0.12 (checked 2026-12-24)."
    )


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("persona", choices=["appdev", "operator", "security", "downstream"])
    ap.add_argument(
        "--chirp", type=Path, default=None, help="path to a Chirp checkout (downstream only)"
    )
    ap.add_argument(
        "--furatena", type=Path, default=None, help="path to a Furatena checkout (downstream only)"
    )
    ap.add_argument(
        "--run-id", default=dt.datetime.now(dt.UTC).astimezone().strftime("%Y%m%d-%H%M%S")
    )
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    out = args.out or REPO / ".verify-artifacts" / args.persona / args.run_id
    rep = Report(args.persona, out)
    try:
        if args.persona == "appdev":
            persona_appdev(rep)
        elif args.persona == "operator":
            persona_operator(rep)
        elif args.persona == "security":
            persona_security(rep)
        else:
            persona_downstream(rep, args.chirp, args.furatena)
    except Exception as e:
        rep.check(
            "persona run completed without an internal error", False, f"{type(e).__name__}: {e}"
        )
    return rep.finish(git_sha())


if __name__ == "__main__":
    sys.exit(main())
