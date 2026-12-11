"""One async worker beside a main-thread GUI loop.

Issue #333. The server starts through ``_start_embedded``. When the public
embedded API from issue #332 exists, that one assignment becomes
``pounce.embedded`` and the call sites stay as they are.

The streaming POST and the early 303 keep-alive follow-up are the desktop
shapes from issues #331 and #330. Those repairs are in open PR #335 and are
not on main. Each sub-check is marked expected-fail only when it still fails,
so a tree that already contains the repair passes the same check.

The per-PR proof is the ``test`` job in ``.github/workflows/ci.yml`` (Python
3.14t on Linux and macOS). ``POUNCE_GUI_SOAK_SECONDS`` is the total traffic
duration and lengthens each iteration. The nightly workflow runs it for 600
seconds and requires macOS arm64.
"""

from __future__ import annotations

import asyncio
import gc
import http.client
import os
import socket
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from pounce._runtime import is_free_threaded_build
from pounce._types import ASGIApp, Receive, Scope, Send
from pounce.testing import TestServer
from tests.conftest import with_lifespan

# Ceilings recorded in docs/design/free-threaded-gui.md and the embedding guide.
MAX_THREAD_GROWTH = 0
MAX_FD_GROWTH = 8
SOAK_WARMUP_ITERATIONS = 3
SOAK_MEASURED_ITERATIONS = 10
# Median of successive per-iteration RSS deltas after the discarded warm-up.
MAX_RSS_SLOPE_BYTES_PER_ITERATION = 1 * 1024 * 1024
# tracemalloc current-size growth from the end of warm-up to the last sample.
MAX_TRACEMALLOC_GROWTH_BYTES = 4 * 1024 * 1024
DEFAULT_ITERATION_SECONDS = 1.0
NIGHTLY_SOAK_SECONDS = 600
CONCURRENT_REQUESTS = 32
SOAK_IN_FLIGHT = 8

_ROOT = Path(__file__).resolve().parents[2]
_SMALL = b"ok"
_FRAGMENT = b'<div hx-swap-oob="true">ok</div>'
_LARGE = b"x" * (64 * 1024)
_EVENT = b"data: token\n\n"
_HOME = b"home"
_CHAT_BODY = b'{"message":"hello"}'
_LAUNCH_BODY = b"body"


pytestmark = pytest.mark.issue(333)


class GilEnabledError(AssertionError):
    """Raised when a free-threaded build reports the GIL as enabled."""


# Issue #332: set this to pounce.embedded. Call sites stay unchanged.
_start_embedded = TestServer


def open_embedded(app: ASGIApp) -> TestServer:
    """One async worker on a background thread, as a context manager.

    ``TestServer`` waits until the worker accepts, then ``stop`` joins the
    thread. ``shutdown_timeout`` bounds drain while a stream is still open.
    """
    return _start_embedded(
        app,
        host="127.0.0.1",
        port=0,
        workers=1,
        worker_mode="async",
        access_log=False,
        log_level="warning",
        shutdown_timeout=2.0,
    )


def _assert_gil_off() -> None:
    if not is_free_threaded_build():
        return
    if sys._is_gil_enabled() is not False:
        raise GilEnabledError("sys._is_gil_enabled() is not False")


def _iteration_seconds() -> float:
    """Seconds of traffic in one warm-up or measured iteration.

    ``POUNCE_GUI_SOAK_SECONDS``, when set, is the total traffic duration split
    evenly across warm-up and measured iterations. Unset, each iteration runs
    for ``DEFAULT_ITERATION_SECONDS``.
    """
    raw = os.environ.get("POUNCE_GUI_SOAK_SECONDS")
    if raw is None:
        return DEFAULT_ITERATION_SECONDS
    try:
        total = float(raw)
    except ValueError:
        pytest.fail(f"POUNCE_GUI_SOAK_SECONDS must be a number, got {raw!r}")
    if total <= 0:
        pytest.fail(f"POUNCE_GUI_SOAK_SECONDS must be positive, got {raw!r}")
    iterations = SOAK_WARMUP_ITERATIONS + SOAK_MEASURED_ITERATIONS
    return total / iterations


def _thread_count() -> int:
    return sum(1 for thread in threading.enumerate() if thread.is_alive())


def _live_threads() -> list[str]:
    return sorted(
        thread.name for thread in threading.enumerate() if thread.is_alive() and thread.name
    )


def _fd_count() -> int:
    """Count open file descriptors for this process."""
    if sys.platform == "linux":
        try:
            return len(os.listdir("/proc/self/fd"))
        except OSError:
            return _fd_count_scan()
    try:
        import psutil
    except ImportError:
        return _fd_count_scan()
    try:
        return int(psutil.Process().num_fds())
    except OSError, AttributeError:
        return _fd_count_scan()


def _fd_count_scan() -> int:
    import resource

    soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    limit = soft if 0 < soft < 65536 else 4096
    count = 0
    for fd in range(limit):
        try:
            os.fstat(fd)
        except OSError:
            continue
        count += 1
    return count


def _rss_bytes() -> int:
    """Current resident set size, not the process peak."""
    if sys.platform == "linux":
        resident_pages = int(Path("/proc/self/statm").read_text().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE")
    output = subprocess.check_output(
        ["ps", "-o", "rss=", "-p", str(os.getpid())],
        text=True,
    )
    return int(output.strip()) * 1024


def _median_rss_slope(samples: list[int]) -> int:
    """Median of successive resident-set deltas, in bytes per iteration.

    ``samples[0]`` is the resident set size at the end of warm-up. Each later
    sample is taken after one measured iteration, so each delta is one
    iteration. An even number of deltas uses the integer mean of the two
    central values.
    """
    if len(samples) < 2:
        raise AssertionError("RSS slope needs at least two samples")
    deltas = [samples[index + 1] - samples[index] for index in range(len(samples) - 1)]
    ordered = sorted(deltas)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) // 2


def _settle(predicate: Callable[[], bool], *, timeout: float = 1.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _require_idle(idle_threads: int, idle_fds: int) -> tuple[int, int]:
    """Wait until threads and fds are back inside the recorded ceilings."""

    def _back_to_idle() -> bool:
        return (
            _thread_count() <= idle_threads + MAX_THREAD_GROWTH
            and _fd_count() <= idle_fds + MAX_FD_GROWTH
        )

    if not _settle(_back_to_idle):
        raise AssertionError(
            f"soak leaked while the worker stayed up: threads {_live_threads()} "
            f"(idle {idle_threads}), fds {_fd_count()} (idle {idle_fds})"
        )
    return _thread_count(), _fd_count()


def _format_thread_errors(errors: list[threading.ExceptHookArgs]) -> str:
    parts: list[str] = []
    for args in errors:
        name = args.thread.name if args.thread is not None else "?"
        exc_type = args.exc_type.__name__ if args.exc_type is not None else "BaseException"
        parts.append(f"{name}: {exc_type}: {args.exc_value}")
    return "; ".join(parts)


@contextmanager
def embedded_session(app: ASGIApp) -> Iterator[TestServer]:
    """Start the embedded worker and require it to release threads and fds."""
    assert threading.current_thread() is threading.main_thread()
    before_threads = _thread_count()
    before_fds = _fd_count()
    errors: list[threading.ExceptHookArgs] = []
    previous = threading.excepthook

    def _hook(args: threading.ExceptHookArgs) -> None:
        errors.append(args)

    threading.excepthook = _hook
    try:
        with open_embedded(app) as server:
            _assert_gil_off()
            yield server
        _assert_gil_off()
        assert not errors, _format_thread_errors(errors)

        def _within_bounds() -> bool:
            return (
                _thread_count() <= before_threads + MAX_THREAD_GROWTH
                and _fd_count() <= before_fds + MAX_FD_GROWTH
            )

        assert _settle(_within_bounds), (
            f"threads {_live_threads()} (before {before_threads}, growth of {MAX_THREAD_GROWTH}); "
            f"fds {_fd_count()} (before {before_fds}, at most {MAX_FD_GROWTH})"
        )
    finally:
        threading.excepthook = previous


def pump_main_thread(
    done: Callable[[], bool],
    *,
    timeout: float,
    entered: threading.Event | None = None,
) -> int:
    """Timer loop on the process main thread, standing in for a GUI toolkit."""
    assert threading.current_thread() is threading.main_thread()
    if entered is not None:
        entered.set()
    deadline = time.monotonic() + timeout
    ticks = 0
    while True:
        ticks += 1
        _assert_gil_off()
        time.sleep(0.002)
        if done():
            return ticks
        if time.monotonic() >= deadline:
            raise AssertionError(f"main-thread loop still running after {timeout:.1f}s")


def beside_gui(work: Callable[[], None], *, timeout: float) -> None:
    """Run ``work`` off the main thread while the main thread pumps events."""
    entered = threading.Event()
    finished = threading.Event()
    error: list[BaseException] = []

    def _run() -> None:
        try:
            if not entered.wait(2):
                raise AssertionError("main-thread loop did not start")
            work()
        except Exception as exc:
            error.append(exc)
        finally:
            finished.set()

    thread = threading.Thread(target=_run, name="pounce-gui-proof-client")
    thread.start()
    try:
        ticks = pump_main_thread(finished.is_set, timeout=timeout, entered=entered)
    finally:
        thread.join(timeout=1)
    if error:
        raise error[0]
    if thread.is_alive():
        raise AssertionError("client work was still running after the main-thread loop")
    assert ticks >= 1


def _desktop_app(
    *,
    redirect_sent: threading.Event | None = None,
    landed: threading.Event | None = None,
    spurious_disconnect: threading.Event | None = None,
    chat_entered: threading.Event | None = None,
    holding: threading.Event | None = None,
    released: threading.Event | None = None,
) -> ASGIApp:
    pages = {
        "/small": (_SMALL, b"text/plain"),
        "/htmx": (_FRAGMENT, b"text/html"),
        "/large": (_LARGE, b"application/octet-stream"),
        "/events": (_EVENT, b"text/event-stream"),
        "/": (_HOME, b"text/plain"),
    }

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        path = scope["path"]
        method = scope["method"]
        if method == "POST" and path == "/chat":
            if chat_entered is not None:
                chat_entered.set()
            await _chat(receive, send, spurious_disconnect)
            return
        if method == "POST" and path == "/launch":
            await _send(
                send,
                303,
                b"",
                extra=[
                    (b"location", b"/"),
                    (b"set-cookie", b"session=desktop; Path=/"),
                ],
            )
            if redirect_sent is not None:
                redirect_sent.set()
            return
        if path == "/hold":
            await receive()
            await _start(send, 200, b"text/event-stream")
            await send({"type": "http.response.body", "body": _EVENT, "more_body": True})
            if holding is not None:
                holding.set()
            await receive()
            if released is not None:
                released.set()
            return
        await receive()
        if path == "/" and landed is not None:
            landed.set()
        page = pages.get(path)
        if page is None:
            await _send(send, 404, b"missing")
            return
        body, content_type = page
        await _send(send, 200, body, content_type=content_type)

    return app


async def _chat(
    receive: Receive,
    send: Send,
    spurious_disconnect: threading.Event | None,
) -> None:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            if spurious_disconnect is not None:
                spurious_disconnect.set()
            return
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    if b"".join(chunks) != _CHAT_BODY:
        if spurious_disconnect is not None:
            spurious_disconnect.set()
        return
    try:
        follow_up = await asyncio.wait_for(receive(), 0.05)
    except TimeoutError:
        follow_up = None
    if follow_up is not None and follow_up["type"] == "http.disconnect":
        if spurious_disconnect is not None:
            spurious_disconnect.set()
        return
    await _send(send, 200, _EVENT, content_type=b"text/event-stream")


async def _start(send: Send, status: int, content_type: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", content_type)],
        }
    )


async def _send(
    send: Send,
    status: int,
    body: bytes,
    *,
    content_type: bytes = b"text/plain",
    extra: list[tuple[bytes, bytes]] | None = None,
) -> None:
    headers = [
        (b"content-type", content_type),
        (b"content-length", str(len(body)).encode("ascii")),
        *([] if extra is None else extra),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _get(host: str, port: int, path: str, *, timeout: float = 5.0) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(
            "GET",
            path,
            headers={"HX-Request": "true", "Host": "localhost", "Connection": "close"},
        )
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _run_soak_iteration(host: str, port: int, paths: tuple[str, ...], seconds: float) -> None:
    """Keep ``SOAK_IN_FLIGHT`` connections busy for ``seconds``."""
    deadline = time.monotonic() + seconds
    with ThreadPoolExecutor(max_workers=SOAK_IN_FLIGHT) as pool:
        futures = [
            pool.submit(_keepalive_until, host, port, paths, deadline)
            for _index in range(SOAK_IN_FLIGHT)
        ]
        for future in futures:
            future.result(timeout=seconds + 10)


def _keepalive_until(host: str, port: int, paths: tuple[str, ...], deadline: float) -> None:
    """Reuse one connection until ``deadline`` so a long soak does not exhaust ports."""
    conn = http.client.HTTPConnection(host, port, timeout=5)
    index = 0
    try:
        while time.monotonic() < deadline:
            path = paths[index % len(paths)]
            index += 1
            conn.request(
                "GET",
                path,
                headers={"HX-Request": "true", "Connection": "keep-alive"},
            )
            response = conn.getresponse()
            payload = response.read()
            if response.status != 200 or not payload:
                raise AssertionError(f"{path} returned {response.status}")
    finally:
        conn.close()


def _burst(server: TestServer, count: int) -> None:
    paths = ("/small", "/htmx", "/large", "/events")
    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [
            pool.submit(_get, server.host, server.port, paths[index % len(paths)])
            for index in range(count)
        ]
        for future in futures:
            status, payload = future.result(timeout=5)
            assert status == 200
            assert payload
    _assert_gil_off()


def _open(host: str, port: int, *, timeout: float) -> socket.socket:
    client = socket.create_connection((host, port), timeout=timeout)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    client.settimeout(timeout)
    return client


def _request_bytes(
    method: str,
    path: str,
    *,
    length: int | None = None,
    close: bool = False,
) -> bytes:
    connection = "close" if close else "keep-alive"
    lines = [
        f"{method} {path} HTTP/1.1",
        "Host: localhost",
        f"Connection: {connection}",
        "HX-Request: true",
    ]
    if length is not None:
        lines.append(f"Content-Length: {length}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def _read_http(sock: socket.socket) -> tuple[int, dict[str, str], bytes]:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise AssertionError(f"connection closed before headers: {bytes(data)!r}")
        data.extend(chunk)
    head, rest = bytes(data).split(b"\r\n\r\n", 1)
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, value = line.split(":", 1)
        headers[name.lower().strip()] = value.strip()
    if "content-length" not in headers:
        raise AssertionError(f"missing content-length in {head!r}")
    length = int(headers["content-length"])
    while len(rest) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        rest += chunk
    if len(rest) < length:
        raise AssertionError(f"short body: got {len(rest)} of {length} bytes")
    return status, headers, rest[:length]


def _keepalive_gets(server: TestServer) -> None:
    with _open(server.host, server.port, timeout=3) as client:
        for path, expected in (("/small", _SMALL), ("/htmx", _FRAGMENT)):
            client.sendall(_request_bytes("GET", path))
            status, _headers, body = _read_http(client)
            assert status == 200
            assert body == expected


def _read_until(sock: socket.socket, marker: bytes) -> bytes:
    data = bytearray()
    while marker not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > 65536:
            break
    return bytes(data)


@pytest.mark.skipif(
    not is_free_threaded_build(),
    reason="GIL-off assertion applies to free-threaded builds only",
)
def test_gil_stays_off_beside_main_thread_loop() -> None:
    """Free-threaded builds keep sys._is_gil_enabled() false beside the GUI loop."""
    assert sys._is_gil_enabled() is False
    stop = threading.Event()
    saw_enabled = threading.Event()

    def burn() -> None:
        while not stop.is_set():
            if sys._is_gil_enabled() is not False:
                saw_enabled.set()
                return

    with embedded_session(_desktop_app()) as server:
        burner = threading.Thread(target=burn, name="pounce-gui-proof-burn")
        burner.start()
        try:
            beside_gui(lambda: _burst(server, 8), timeout=10)
            assert sys._is_gil_enabled() is False
            assert not saw_enabled.is_set()
        finally:
            stop.set()
            burner.join(timeout=2)
        assert not burner.is_alive()
    assert sys._is_gil_enabled() is False


def test_concurrent_requests_do_not_deadlock_beside_main_thread_loop() -> None:
    """Concurrent GETs and a keep-alive pair finish while the main thread pumps."""
    with embedded_session(_desktop_app()) as server:

        def work() -> None:
            _burst(server, CONCURRENT_REQUESTS)
            _keepalive_gets(server)

        beside_gui(work, timeout=15)


def test_stop_during_active_stream_beside_main_thread_loop() -> None:
    """shutdown() returns while an SSE handler is still waiting on the client."""
    holding = threading.Event()
    released = threading.Event()
    saw_event = threading.Event()
    closed = threading.Event()

    def client(host: str, port: int) -> None:
        try:
            with _open(host, port, timeout=5) as sock:
                sock.sendall(_request_bytes("GET", "/hold"))
                data = _read_until(sock, _EVENT)
                if _EVENT not in data:
                    raise AssertionError(f"stream ended before the first event: {data!r}")
                saw_event.set()
                while sock.recv(4096):
                    continue
        except OSError as exc:
            if not saw_event.is_set():
                raise AssertionError("stream socket closed before the first event") from exc
        finally:
            closed.set()

    with embedded_session(
        _desktop_app(holding=holding, released=released),
    ) as server:
        thread = threading.Thread(
            target=client,
            args=(server.host, server.port),
            name="pounce-gui-proof-stream",
        )
        thread.start()
        try:
            pump_main_thread(saw_event.is_set, timeout=5)
            assert holding.wait(2)
            held_until = time.monotonic() + 0.2
            pump_main_thread(lambda: time.monotonic() >= held_until, timeout=1)
            assert not released.is_set()
        finally:
            # Stop while the handler is still in receive(), then join the client
            # before the session checks for leaked threads.
            server.stop()
            thread.join(timeout=5)
        assert not thread.is_alive()
        assert closed.is_set()


def test_streaming_post_beside_main_thread_loop() -> None:
    """Headers, then the body: the app can still emit its SSE reply."""
    spurious = threading.Event()
    chat_entered = threading.Event()

    def work(server: TestServer) -> None:
        with _open(server.host, server.port, timeout=3) as client:
            client.sendall(_request_bytes("POST", "/chat", length=len(_CHAT_BODY)))
            assert chat_entered.wait(3)
            client.sendall(_CHAT_BODY)
            status, headers, body = _read_http(client)
        assert status == 200
        assert headers["content-type"].startswith("text/event-stream")
        assert body == _EVENT
        assert not spurious.is_set()

    with embedded_session(
        _desktop_app(spurious_disconnect=spurious, chat_entered=chat_entered),
    ) as server:
        _assert_gil_off()
        beside_gui(lambda: work(server), timeout=8)
    _assert_gil_off()


def test_303_keepalive_follow_up_beside_main_thread_loop() -> None:
    """An early 303 on a POST still accepts the next request on that connection."""
    redirect_sent = threading.Event()
    landed = threading.Event()

    def work(server: TestServer) -> None:
        with _open(server.host, server.port, timeout=3) as client:
            client.sendall(_request_bytes("POST", "/launch", length=len(_LAUNCH_BODY)))
            assert redirect_sent.wait(3)
            client.sendall(_LAUNCH_BODY)
            status, headers, body = _read_http(client)
            assert status == 303
            assert headers["location"] == "/"
            assert headers["set-cookie"].startswith("session=desktop")
            assert body == b""
            client.sendall(_request_bytes("GET", "/"))
            status, _headers, body = _read_http(client)
        assert status == 200
        assert body == _HOME
        assert landed.is_set()

    with embedded_session(
        _desktop_app(redirect_sent=redirect_sent, landed=landed),
    ) as server:
        _assert_gil_off()
        beside_gui(lambda: work(server), timeout=8)
    _assert_gil_off()


def test_tkinter_mainloop_beside_async_worker_when_available() -> None:
    """Use a real Tk event loop when the display exists; skip when it does not."""
    tkinter = pytest.importorskip("tkinter")
    tkinter.NoDefaultRoot()
    try:
        root = tkinter.Tk()
    except (tkinter.TclError, RuntimeError) as exc:
        pytest.skip(f"tkinter display unavailable: {exc}")
    root.withdraw()
    entered = threading.Event()
    finished = threading.Event()
    error: list[BaseException] = []

    def traffic(server: TestServer) -> None:
        try:
            if not entered.wait(2):
                raise AssertionError("tkinter loop did not start")
            status, body = _get(server.host, server.port, "/small")
            assert status == 200
            assert body == _SMALL
            _assert_gil_off()
        except Exception as exc:
            error.append(exc)
        finally:
            finished.set()

    try:
        with embedded_session(_desktop_app()) as server:
            thread = threading.Thread(
                target=traffic,
                args=(server,),
                name="pounce-gui-proof-tk",
            )
            started = time.monotonic()

            def tick() -> None:
                entered.set()
                _assert_gil_off()
                if finished.is_set() or time.monotonic() - started > 10:
                    root.quit()
                    return
                root.after(10, tick)

            thread.start()
            root.after(0, tick)
            root.mainloop()
            thread.join(timeout=2)
            assert not thread.is_alive()
        assert finished.is_set()
        if error:
            raise error[0]
    finally:
        # Destroy and drop the Tcl app on this thread. Free-threaded GC can
        # otherwise finalize it from a worker and leak the interpreter.
        root.destroy()
        root = None
        gc.collect()


def test_rss_slope_is_the_median_of_successive_deltas() -> None:
    """The soak slope is the median of per-iteration RSS deltas.

    An even number of deltas uses the integer mean of the two central values.
    """
    assert _median_rss_slope([10, 12, 12, 15]) == 2
    assert _median_rss_slope([0, 1, 101]) == 50


def test_soak_stays_within_recorded_bounds() -> None:
    """Short in CI. Set POUNCE_GUI_SOAK_SECONDS to the total traffic duration.

    The nightly workflow sets that to 600 seconds. The suite timeout is 60
    seconds, so a longer soak needs ``--timeout`` above the duration, which
    the nightly workflow sets.

    Warm-up iterations are discarded. Resident set size is sampled at the end
    of warm-up and after each measured iteration. The bound is the median of
    those successive deltas.
    """
    iteration_seconds = _iteration_seconds()
    total_iterations = SOAK_WARMUP_ITERATIONS + SOAK_MEASURED_ITERATIONS
    total_seconds = iteration_seconds * total_iterations
    observed: dict[str, int] = {}
    rss_samples: list[int] = []

    with embedded_session(_desktop_app()) as server:
        status, body = _get(server.host, server.port, "/small")
        assert status == 200
        assert body == _SMALL

        def traffic() -> None:
            host, port = server.host, server.port
            paths = ("/small", "/htmx", "/large", "/events")
            idle_threads = _thread_count()
            idle_fds = _fd_count()
            threads = idle_threads
            fds = idle_fds
            samples: list[int] = []
            traced_after_warmup = 0
            traced_end = 0
            tracing_started = False
            try:
                if not tracemalloc.is_tracing():
                    tracemalloc.start()
                    tracing_started = True
                for _index in range(SOAK_WARMUP_ITERATIONS):
                    _run_soak_iteration(host, port, paths, iteration_seconds)
                    threads, fds = _require_idle(idle_threads, idle_fds)
                traced_after_warmup = tracemalloc.get_traced_memory()[0]
                samples = [_rss_bytes()]
                for _index in range(SOAK_MEASURED_ITERATIONS):
                    _run_soak_iteration(host, port, paths, iteration_seconds)
                    threads, fds = _require_idle(idle_threads, idle_fds)
                    samples.append(_rss_bytes())
                traced_end = tracemalloc.get_traced_memory()[0]
            finally:
                if tracing_started:
                    tracemalloc.stop()
            rss_samples.extend(samples)
            observed["threads"] = threads
            observed["fds"] = fds
            observed["idle_threads"] = idle_threads
            observed["idle_fds"] = idle_fds
            observed["traced_growth"] = traced_end - traced_after_warmup

        # Pool shutdown and the idle settle sit outside the traffic deadline.
        beside_gui(traffic, timeout=total_seconds + total_iterations * 2 + 15)
        assert observed["threads"] <= observed["idle_threads"] + MAX_THREAD_GROWTH
        assert observed["fds"] <= observed["idle_fds"] + MAX_FD_GROWTH
        assert len(rss_samples) == SOAK_MEASURED_ITERATIONS + 1
        slope = _median_rss_slope(rss_samples)
        assert slope <= MAX_RSS_SLOPE_BYTES_PER_ITERATION, (
            f"median RSS slope {slope} bytes per iteration "
            f"over {iteration_seconds:.3f}s iterations; samples {rss_samples}"
        )
        assert observed["traced_growth"] <= MAX_TRACEMALLOC_GROWTH_BYTES, (
            f"tracemalloc grew by {observed['traced_growth']} bytes from the end of warm-up"
        )


def test_docs_record_gui_model_and_soak_bounds() -> None:
    """The supported model and the numeric ceilings live in the design docs."""
    design = (_ROOT / "docs/design/free-threaded-gui.md").read_text(encoding="utf-8")
    contract = (_ROOT / "docs/design/core-contract.md").read_text(encoding="utf-8")
    embedding = (_ROOT / "site/content/docs/deployment/embedding.md").read_text(encoding="utf-8")
    workers = (_ROOT / "site/content/docs/deployment/workers.md").read_text(encoding="utf-8")
    slope_mib = MAX_RSS_SLOPE_BYTES_PER_ITERATION // (1024 * 1024)
    traced_mib = MAX_TRACEMALLOC_GROWTH_BYTES // (1024 * 1024)
    for text in (design, contract, embedding, workers):
        assert "one async worker" in text
        assert "main thread" in text
    for text in (design, embedding):
        assert 'worker_mode="async"' in text
        assert "sys._is_gil_enabled()" in text
        assert "growth of 0" in text
        assert f"at most {MAX_FD_GROWTH}" in text
        assert f"{SOAK_WARMUP_ITERATIONS} warm-up" in text
        assert f"{SOAK_MEASURED_ITERATIONS} measured" in text
        assert "median" in text
        assert f"at most {slope_mib} MiB per iteration" in text
        assert f"at most {traced_mib} MiB" in text
        assert "POUNCE_GUI_SOAK_SECONDS" in text
        assert f"{int(DEFAULT_ITERATION_SECONDS)} second" in text
        assert f"{NIGHTLY_SOAK_SECONDS} seconds" in text
    assert "_start_embedded" in design
    assert "pounce.embedded" in design
    assert f"{CONCURRENT_REQUESTS} concurrent" in design
    assert f"{SOAK_IN_FLIGHT} in-flight" in design
    assert "keep-alive connection" in design
    assert MAX_THREAD_GROWTH == 0
    assert "open PR #335" in design
