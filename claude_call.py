"""Safe Claude CLI adapter shared by the backend and smoke-test script."""
import json
import os
import shlex
import subprocess
from typing import Any

from config import BUGGLE_CLAUDE_TARGET, BUGGLE_SPRITE_NAME, CLAUDE_BIN


class ClaudeCallError(RuntimeError):
    pass


def command_for(target=None):
    target = target or BUGGLE_CLAUDE_TARGET
    if target == "local":
        return [CLAUDE_BIN, "-p", "--output-format", "json"]
    if target == "sprite":
        return [
            "sprite",
            "exec",
            "-s",
            BUGGLE_SPRITE_NAME,
            "--stdin",
            "--",
            CLAUDE_BIN,
            "-p",
            "--output-format",
            "json",
        ]
    raise ValueError("target must be 'local' or 'sprite'")


def _parse_json(stdout: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for position, char in enumerate(stdout):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(stdout[position:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and ("result" in value or "session_id" in value):
            return value
    raise ClaudeCallError("Claude returned no recognizable JSON result")


def call_claude(prompt: str, target=None, timeout=120, dry_run=False):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    command = command_for(target)
    if dry_run:
        print(shlex.join(command))
        return {"command": command, "dry_run": True}
    try:
        completed = subprocess.run(
            command,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ClaudeCallError(f"Claude timed out after {timeout} seconds") from exc
    except OSError as exc:
        raise ClaudeCallError(f"Could not start Claude CLI: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "Claude exited unsuccessfully")[:1000]
        raise ClaudeCallError(detail)
    return _parse_json(completed.stdout)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=("local", "sprite"), default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("prompt", nargs="?", default="Reply with a short status check.")
    args = parser.parse_args()
    result = call_claude(args.prompt, target=args.target, dry_run=args.dry_run)
    if not args.dry_run:
        print(json.dumps(result, indent=2))
