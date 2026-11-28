"""Budgeted, deterministic context assembly shared by chat and summaries."""
import json
import re
import time

from repositories import observability, telemetry
from database import db
from models import WorkspaceActiveFlyOrganization

SYSTEM_PROMPT = """You are Bugle, a Fly.io operations assistant. Answer only from the context below. Be concise, state uncertainty, and do not invent incidents or repository details. Never expose credentials or secrets. For fixes, suggest safe review steps; do not claim to have changed code or deployed anything."""
ERROR_LEVELS = {"error", "err", "fatal", "critical", "panic"}
_FILE_REFERENCE = re.compile(r"(?:[\w./-]+\.(?:py|js|ts|tsx|jsx|go|rs|rb|java|php))")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _token_estimate(text):
    return max(1, (len(text.encode("utf-8")) + 3) // 4)


def _is_error(line):
    return str(line.get("level", "")).lower() in ERROR_LEVELS


def _build_prompt(sections):
    ordered = [
        ("system prompt", sections["system"]),
        ("app snapshot", sections["snapshot"]),
        ("hit aggregates", sections["hits"]),
        ("log lines (errors first)", sections["logs"]),
        ("last summary", sections["summary"]),
        ("repository files", sections["repo_files"]),
        ("last 6 chat turns", sections["chat"]),
        ("open fix proposals", sections["fixes"]),
    ]
    return "\n\n".join(f"## {title}\n{_json(value)}" for title, value in ordered)


def build_context(workspace_id, app_name, question="", repo_file_provider=None, token_budget=10_000, org=None):
    now = time.time()
    if org is None:
        active_org = db.session.get(WorkspaceActiveFlyOrganization, workspace_id)
        org = active_org.org if active_org else None
    snapshots = observability.list_app_snapshots(workspace_id, app_name)
    snapshot = snapshots[0] if snapshots else {"name": app_name, "machines": []}
    hits = {
        "last_60_seconds": telemetry.hit_aggregates(workspace_id, app_name, now - 60, org=org),
        "last_hour": telemetry.hit_aggregates(workspace_id, app_name, now - 3600, org=org),
    }
    rates = telemetry.get_workspace_request_rates(
        workspace_id, now - 60, apps=[app_name], org=org
    )
    hits["requests_per_minute"] = rates["apps"].get(
        app_name, {"user": 0, "browser": 0, "total": 0}
    )
    logs = observability.latest_logs(workspace_id, app_name, limit=160, org=org)
    logs.sort(key=lambda item: (not _is_error(item), -float(item.get("timestamp", 0) or 0)))
    summary_row = observability.latest_summary(workspace_id, app_name, org=org)
    summary = None
    if summary_row and now - summary_row.created_at < 3600:
        summary = observability.summary_dict(summary_row)
    repo_files = []
    needs_repo = bool(re.search(r"\b(code|file|source|stack trace|traceback|fix|implement|function|class)\b", question, re.I))
    if needs_repo and repo_file_provider and snapshot.get("repo_full_name"):
        try:
            repo_files = repo_file_provider.fetch_files(
                snapshot["repo_full_name"],
                app_name=app_name,
                logs=logs,
                max_files=3,
                max_lines=200,
            ) or []
        except Exception:
            repo_files = []
    repo_files = [
        {"path": item.get("path", "")[:500], "content": "\n".join(str(item.get("content", "")).splitlines()[:200])}
        for item in repo_files[:3]
        if isinstance(item, dict)
    ]
    sections = {
        "system": SYSTEM_PROMPT + (f"\nUser question: {question[:2000]}" if question else "Summarize the current app state."),
        "snapshot": snapshot,
        "hits": hits,
        "logs": logs,
        "summary": summary,
        "repo_files": repo_files,
        "chat": observability.chat_history(workspace_id, app_name, limit=6),
        "fixes": observability.list_fix_proposals(workspace_id, open_only=True),
    }
    file_mentions = {match for line in logs if _is_error(line) for match in _FILE_REFERENCE.findall(line.get("message", ""))}
    prompt = _build_prompt(sections)
    while _token_estimate(prompt) > token_budget:
        if sections["chat"]:
            sections["chat"].pop(0)
        else:
            removable = next((i for i in range(len(sections["logs"]) - 1, -1, -1) if not _is_error(sections["logs"][i])), None)
            if removable is not None:
                sections["logs"].pop(removable)
            else:
                removable = next((i for i in range(len(sections["repo_files"]) - 1, -1, -1)
                                  if sections["repo_files"][i].get("path") not in file_mentions), None)
                if removable is not None:
                    sections["repo_files"].pop(removable)
                elif sections["repo_files"]:
                    sections["repo_files"].pop()
                elif sections["logs"]:
                    sections["logs"].pop()
                else:
                    raise ValueError("fixed context sections exceed the token budget")
        prompt = _build_prompt(sections)
    return prompt
