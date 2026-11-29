"""Compact, org-scoped context for diagnosis generation."""
import json
import time

from repositories import observability, telemetry
from bugle.schemas import SummarySchema


def build_context(workspace_id, app_name, org=None):
    now = time.time()
    rates = telemetry.get_workspace_request_rates(
        workspace_id, now - 60, apps=[app_name], org=org
    )
    context = {
        "app": app_name,
        "organization": org,
        "snapshot": observability.app_snapshot(workspace_id, app_name, org=org),
        "requests_per_minute": rates["apps"].get(
            app_name,
            {"organic": 0, "browser": 0, "total": 0, "unique_users": 0},
        ),
        "signals_last_60_seconds": telemetry.hit_aggregates(
            workspace_id, app_name, now - 60, org=org
        ),
        "signals_last_hour": telemetry.hit_aggregates(
            workspace_id, app_name, now - 3600, org=org
        ),
        "recent_logs": observability.latest_logs(
            workspace_id, app_name, limit=160, org=org
        ),
        "previous_summary": None,
    }
    summary = observability.latest_summary(workspace_id, app_name, org=org)
    if summary:
        context["previous_summary"] = SummarySchema().dump(summary)
    serialized = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    while len(serialized) > 42_000 and context["recent_logs"]:
        context["recent_logs"] = context["recent_logs"][: max(1, len(context["recent_logs"]) // 2)]
        serialized = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    return serialized
