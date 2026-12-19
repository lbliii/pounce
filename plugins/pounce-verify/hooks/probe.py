"""Fixed verification probe; no project entrypoint, app config or network target."""

import sys
import sysconfig
from http.client import HTTPConnection


def require_gil_off(phase: str) -> None:
    if sys._is_gil_enabled():
        raise SystemExit(f"The GIL is enabled {phase}; this profile requires it to stay off.")


async def smoke_app(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            if message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] == "http":
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"pounce-verify"})


def http_smoke(embedded) -> None:
    # Check only the bundled app on a fresh loopback port. No supplied endpoint.
    with embedded(
        smoke_app, host="127.0.0.1", port=0, startup_timeout=3, shutdown_timeout=3
    ) as server:
        conn = HTTPConnection("127.0.0.1", server.port, timeout=3)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            if response.status != 200 or response.read(14) != b"pounce-verify":
                raise SystemExit("The bundled ASGI app did not return the expected HTTP response.")
        finally:
            conn.close()


def main() -> None:
    if sys.version_info < (3, 14) or not sysconfig.get_config_var("Py_GIL_DISABLED"):
        raise SystemExit("This probe needs a free-threaded Python 3.14 or newer build.")
    require_gil_off("before importing Pounce")
    try:
        import pounce
    except ModuleNotFoundError as exc:
        raise SystemExit(
            f"Install bengal-pounce and its dependencies in this interpreter: {exc}"
        ) from exc
    require_gil_off("after importing Pounce")
    if sys.argv[1:] == ["--http-smoke"]:
        if not hasattr(pounce, "embedded"):
            raise SystemExit("The HTTP smoke test needs a Pounce release with pounce.embedded.")
        http_smoke(pounce.embedded)
        require_gil_off("after the HTTP smoke test")


if __name__ == "__main__":
    main()
