"""Store and review agent-created PR proposals; merging stays with the Sprite agent."""
import secrets

from flask import Blueprint, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from config import BUGLE_AGENT_KEY
from repositories import observability
from models import App, Workspace
from bugle.services import error_json, fly_app_names, requested_org

bp = Blueprint("fixes", __name__)


def _agent_authorized():
    expected = BUGLE_AGENT_KEY
    supplied = request.headers.get("X-Buggle-Key", "")
    return bool(expected and secrets.compare_digest(supplied, expected))


def _review_allowed():
    return g.workspace_role in {"owner", "admin"}


def _agent_workspace(body=None):
    if g.workspace_id:
        return g.workspace_id
    candidate = (body or {}).get("workspaceId") or request.args.get("workspaceId")
    return candidate if candidate and Workspace.query.filter_by(id=candidate).first() else None


@bp.get("/api/fixes")
def list_fixes():
    # Scope to the active org: proposals for apps outside it belong to another org.
    org, error = requested_org(g.workspace_id)
    if error:
        return error
    status, apps, detail = fly_app_names(g.workspace_id, org)
    if status != 200:
        return error_json(detail, status)
    allowed = set(apps)
    fixes = observability.list_fix_proposals(g.workspace_id)
    return jsonify({"fixes": [f for f in fixes if f.get("app", f.get("app_name")) in allowed]})


@bp.post("/api/fixes")
def create_fix():
    if not _agent_authorized():
        return jsonify({"error": "agent key required"}), 401
    body = request.get_json(silent=True)
    required = {"app", "repo", "pullNumber", "pullUrl", "title", "description", "headBranch", "baseBranch", "labels"}
    if not isinstance(body, dict) or not required.issubset(body):
        return jsonify({"error": "all pull request proposal fields are required"}), 400
    labels = body.get("labels")
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        return jsonify({"error": "labels must be an array of strings"}), 400
    if "bugle-fix" not in labels:
        return jsonify({"error": "pull request must have the bugle-fix label"}), 400
    head = str(body.get("headBranch", ""))
    if not head.startswith("bugle-fix/"):
        return jsonify({"error": "fix branch must use the bugle-fix/ prefix"}), 400
    workspace_id = _agent_workspace(body)
    if not workspace_id:
        return jsonify({"error": "workspaceId is required for the agent"}), 400
    app = App.query.filter_by(workspace_id=workspace_id, name=str(body.get("app", ""))).first()
    if not app:
        return jsonify({"error": "app not found in this workspace"}), 404
    if head == app.default_branch or str(body.get("baseBranch", "")) != app.default_branch:
        return jsonify({"error": "proposal must target the app default branch from a separate fix branch"}), 400
    data = {
        "app": app.name,
        "repo": str(body["repo"])[:300],
        "pullNumber": body["pullNumber"],
        "pullUrl": str(body["pullUrl"])[:1000],
        "title": str(body["title"])[:300],
        "description": str(body["description"])[:8000],
        "headBranch": head[:300],
        "baseBranch": app.default_branch,
        "labels": labels[:50],
    }
    try:
        proposal = observability.create_fix_proposal(workspace_id, data)
    except (ValueError, TypeError):
        return jsonify({"error": "pullNumber must be an integer"}), 400
    except IntegrityError:
        from database import db
        db.session.rollback()
        return jsonify({"error": "proposal for this pull request already exists"}), 409
    return jsonify(proposal), 201


@bp.get("/api/fixes/agent-actions")
def agent_actions():
    if not _agent_authorized():
        return jsonify({"error": "agent key required"}), 401
    workspace_id = _agent_workspace()
    if not workspace_id:
        return jsonify({"error": "workspaceId is required"}), 400
    proposals = observability.list_fix_proposals(workspace_id)
    return jsonify({"actions": [item for item in proposals if item["state"] in {"merge_requested", "close_requested"}]})


@bp.post("/api/fixes/<proposal_id>/accept")
def accept_fix(proposal_id):
    if not _review_allowed():
        return jsonify({"error": "workspace admin permission required"}), 403
    proposal = observability.get_fix_proposal(g.workspace_id, proposal_id)
    if not proposal:
        return jsonify({"error": "fix proposal not found"}), 404
    if proposal.state in {"merge_requested", "merged"}:
        return jsonify(observability.fix_dict(proposal))
    if proposal.state not in {"open", "close_requested"}:
        return jsonify({"error": "proposal can no longer be accepted"}), 409
    if "bugle-fix" not in (proposal.labels or []) or proposal.head_branch == proposal.base_branch:
        return jsonify({"error": "proposal failed the safe-merge checks"}), 409
    result = observability.decide_fix_proposal(proposal, "merge_requested")
    return jsonify(result)


@bp.post("/api/fixes/<proposal_id>/reject")
def reject_fix(proposal_id):
    if not _review_allowed():
        return jsonify({"error": "workspace admin permission required"}), 403
    proposal = observability.get_fix_proposal(g.workspace_id, proposal_id)
    if not proposal:
        return jsonify({"error": "fix proposal not found"}), 404
    if proposal.state in {"close_requested", "closed"}:
        return jsonify(observability.fix_dict(proposal))
    if proposal.state not in {"open", "merge_requested"}:
        return jsonify({"error": "proposal can no longer be rejected"}), 409
    return jsonify(observability.decide_fix_proposal(proposal, "close_requested"))


@bp.post("/api/fixes/<proposal_id>/agent-result")
def update_fix_result(proposal_id):
    if not _agent_authorized():
        return jsonify({"error": "agent key required"}), 401
    body = request.get_json(silent=True) or {}
    workspace_id = _agent_workspace(body)
    if not workspace_id:
        return jsonify({"error": "workspaceId is required"}), 400
    state = str(body.get("state", ""))
    if state not in {"merged", "closed", "failed"}:
        return jsonify({"error": "state must be merged, closed, or failed"}), 400
    proposal = observability.get_fix_proposal(workspace_id, proposal_id)
    if not proposal:
        return jsonify({"error": "fix proposal not found"}), 404
    if proposal.state == "merged" or proposal.state == "closed":
        return jsonify(observability.fix_dict(proposal))
    if state == "merged" and proposal.state != "merge_requested":
        return jsonify({"error": "merge was not approved"}), 409
    if state == "closed" and proposal.state != "close_requested":
        return jsonify({"error": "close was not requested"}), 409
    return jsonify(observability.decide_fix_proposal(proposal, state))
