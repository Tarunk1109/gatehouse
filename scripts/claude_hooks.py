"""Claude Code native-edit protection and Docker-free Stop smoke checks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR", Path(__file__).resolve().parents[1])).resolve()
FAST_TESTS = [
    "tests/contract/test_runtime.py::test_health_ready",
    "tests/contract/test_auth.py::test_register",
    "tests/contract/test_auth.py::test_login_success_shape",
    "tests/contract/test_auth.py::test_logout_revokes",
    "tests/contract/test_auth.py::test_me",
]


def paths_in(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"file_path", "notebook_path"} and isinstance(child, str):
                yield child
            else:
                yield from paths_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from paths_in(child)


def protect(payload):
    spec = ROOT / "docs/SPEC.md"
    addenda = ROOT / "docs/addenda"
    for raw in paths_in(payload.get("tool_input", {})):
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = ROOT / path
        # Check both lexical and resolved paths, including symlink aliases.
        for candidate in (Path(os.path.abspath(path)), path.resolve()):
            if candidate == spec or candidate == addenda or addenda in candidate.parents:
                print("Spec and addenda are immutable; edit the plan or decisions instead.", file=sys.stderr)
                return 2
    return 0


def stop(payload):
    # Claude calls Stop again after handling a blocking Stop hook.
    if payload.get("stop_hook_active"):
        return 0
    env = {**os.environ, "BASE_URL": os.environ.get("BASE_URL", "http://localhost:8080"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    python = ROOT / ".venv/bin/python"
    command = [str(python) if python.exists() else sys.executable,
               "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *FAST_TESTS]
    try:
        result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                                text=True, timeout=100)
    except (OSError, subprocess.TimeoutExpired):
        print("Fast tests could not finish. Check Python dependencies and the existing API server; "
              "this hook does not start Docker.", file=sys.stderr)
        return 2
    if result.returncode:
        print("Fast tests failed; fix the failure before stopping:\n"
              + result.stdout + result.stderr, file=sys.stderr)
        return 2
    print(result.stdout)
    return 0


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("hook input must be an object")
        return {"protect": protect, "stop": stop}[sys.argv[1]](payload)
    except (ValueError, KeyError, IndexError):
        print("Invalid Claude hook input or command.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
