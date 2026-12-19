"""Run bounded Pounce verification from an agent Stop hook or manually."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = ".pounce-verify.json"
CONFIG_LIMIT = 16_384
STEP_TIMEOUT = 15
OUTPUT_LIMIT = 3_000
PROBE = Path(__file__).resolve().with_name("probe.py")


class VerificationError(Exception):
    pass


def find_config(cwd):
    parents = (cwd, *cwd.parents)
    root = next((path for path in parents if (path / ".git").exists()), cwd)
    for directory in parents:
        path = directory / CONFIG
        if path.is_symlink() or path.exists():
            return path
        if directory == root:
            break
    return None


def config_for(cwd):
    path = find_config(cwd)
    if path is None:
        return None
    if path.is_symlink() or not path.is_file():
        msg = f"{CONFIG} must be a regular file, not a symlink."
        raise VerificationError(msg)
    with path.open("rb") as handle:
        raw = handle.read(CONFIG_LIMIT + 1)
    if len(raw) > CONFIG_LIMIT:
        msg = f"{CONFIG} exceeds {CONFIG_LIMIT} bytes."
        raise VerificationError(msg)
    try:
        config = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        msg = f"Invalid {CONFIG}: {exc}"
        raise VerificationError(msg) from exc
    if (
        not isinstance(config, dict)
        or config.keys() - {"profile", "http_smoke"}
        or config.get("profile") != "free-threaded"
        or not isinstance(config.get("http_smoke", False), bool)
    ):
        msg = f'{CONFIG} needs "profile": "free-threaded" and optional boolean "http_smoke".'
        raise VerificationError(msg)
    return config.get("http_smoke", False)


def verify(smoke):
    search = os.pathsep.join(path for path in os.get_exec_path() if Path(path).is_absolute())
    binary = shutil.which("python3.14t", path=search) or shutil.which("python3", path=search)
    if binary is None:
        msg = "No Python found. Put the trusted Python 3.14t environment on the client's PATH."
        raise VerificationError(msg)
    command = [binary, "-I", "-B", str(PROBE)]
    if smoke:
        command.append("--http-smoke")
    # Probe the installed package without importing modules from the workspace.
    with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(  # noqa: S603 - fixed arguments, trusted interpreter from PATH
                command,
                cwd=scratch,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=STEP_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            msg = f"Pounce verification timed out after {STEP_TIMEOUT}s."
            raise VerificationError(msg) from exc
        if result.returncode:
            output.seek(max(0, output.tell() - OUTPUT_LIMIT))
            detail = output.read(OUTPUT_LIMIT).decode(errors="replace").strip()
            msg = f"Pounce probe failed (exit {result.returncode}). {detail}"
            raise VerificationError(msg)
    return (
        "Pounce import kept the GIL off; loopback HTTP/ASGI smoke passed."
        if smoke
        else "Pounce import kept the GIL off; HTTP/ASGI smoke not requested."
    )


def hook():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop":
            return 0
        retry = payload.get("stop_hook_active")
        if not isinstance(retry, bool):
            return 0
        cwd = Path(payload["cwd"])
        if not cwd.is_absolute() or not cwd.is_dir():
            return 0
        cwd = cwd.resolve()
    except KeyError, TypeError, ValueError, OSError, RuntimeError:
        return 0
    try:
        config = config_for(cwd)
        if config is not None:
            verify(config)
    except (VerificationError, OSError, ValueError, RuntimeError) as exc:
        note = str(exc)[:OUTPUT_LIMIT]
        if retry:
            sys.stdout.write(
                json.dumps({"systemMessage": f"Pounce still did not pass after one retry. {note}"})
                + "\n"
            )
            return 0
        sys.stderr.write(f"Pounce verification did not pass. Fix or report this check.\n{note}\n")
        return 2
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hook", action="store_true", help="Read Stop event from stdin")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Find project opt-in")
    args = parser.parse_args()
    if args.hook:
        return hook()
    try:
        if not args.root.is_dir():
            msg = "--root must name an existing directory."
            raise VerificationError(msg)
        config = config_for(args.root.resolve())
        if config is None:
            msg = f"No {CONFIG} found. Opt into the free-threaded profile first."
            raise VerificationError(msg)
        sys.stdout.write(verify(config) + "\n")
    except (VerificationError, OSError, ValueError, RuntimeError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
