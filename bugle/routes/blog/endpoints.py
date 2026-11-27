import re
import secrets
from flask import Blueprint, jsonify, request

from config import BUGGLE_KEY


from repositories import blog as blog_repo

bp = Blueprint("blog", __name__)

BLOG_SEEDS = [
    {
        "slug": "why-a-machine-restarted-at-3am",
        "title": "Why a machine restarted at 3 AM",
        "tag": "Machines",
        "date": "Nov 24, 2026",
        "readMinutes": 4,
        "excerpt": "A restart alone does not explain why a process stopped. Check the state and the logs around it.",
        "body": [
            "A machine restart is an event to investigate, not a diagnosis.",
            "Compare the machine state with recent logs and request errors before deciding what to change.",
            "If the process keeps stopping, inspect the startup and health check behavior before restarting it again.",
        ],
    },
    {
        "slug": "reading-fly-machine-states",
        "title": "Reading machine states",
        "tag": "Machines",
        "date": "Nov 23, 2026",
        "readMinutes": 3,
        "excerpt": "A machine state tells you what Fly reports now. It does not explain the cause.",
        "body": [
            "Started, stopped, and suspended describe different machine conditions.",
            "Use the state as a starting point, then check logs and recent requests for context.",
        ],
    },
    {
        "slug": "checking-a-spike-in-server-errors",
        "title": "Checking a spike in server errors",
        "tag": "Traffic",
        "date": "Nov 22, 2026",
        "readMinutes": 4,
        "excerpt": "A higher count of server errors is a signal to look for matching app logs and routes.",
        "body": [
            "Compare the time window and status codes before drawing conclusions.",
            "Review the corresponding application logs and identify which routes returned errors.",
        ],
    },
    {
        "slug": "why-request-counts-differ",
        "title": "Why request counts can differ",
        "tag": "Traffic",
        "date": "Nov 21, 2026",
        "readMinutes": 3,
        "excerpt": "Edge metrics and in-app beacons observe requests at different points.",
        "body": [
            "A beacon records requests observed by your application middleware.",
            "Fly Prometheus metrics may count requests at a different layer. Check which source your graph uses.",
        ],
    },
    {
        "slug": "keep-beacon-reporting-out-of-the-request-path",
        "title": "Keep beacon reporting out of the request path",
        "tag": "SDK",
        "date": "Nov 20, 2026",
        "readMinutes": 3,
        "excerpt": "Telemetry should not delay or fail the response your app is serving.",
        "body": [
            "Send beacon events asynchronously with a short timeout.",
            "If the Bugle endpoint is unreachable, continue serving the original request and allow the report to be dropped or retried safely.",
        ],
    },
    {
        "slug": "rotate-a-beacon-key-safely",
        "title": "Rotating a beacon key",
        "tag": "Security",
        "date": "Nov 19, 2026",
        "readMinutes": 3,
        "excerpt": "A rotated key should replace the old key and be stored as an app secret.",
        "body": [
            "Generate a new per-app key in Bugle and update the app's secret configuration.",
            "A revoked key should stop accepting events. Never put a Fly API token in the SDK.",
        ],
    },
]


def seed_blog_posts():
    for post in BLOG_SEEDS:
        if not blog_repo.get_blog_post(post["slug"]):
            blog_repo.create_blog_post(post)


@bp.get("/api/blog")
def list_blog():
    return jsonify(blog_repo.list_blog_posts())


@bp.get("/api/blog/<slug>")
def get_blog(slug):
    post = blog_repo.get_blog_post(slug)
    if not post:
        return jsonify({"error": "post not found"}), 404
    return jsonify(post)


@bp.post("/api/blog")
def create_blog():
    if not BUGGLE_KEY or not secrets.compare_digest(
        request.headers.get("X-Buggle-Key", ""), BUGGLE_KEY
    ):
        return jsonify({"error": "valid Buggle key required"}), 401
    body = request.get_json(silent=True)
    required = {"slug", "title", "tag", "date", "readMinutes", "excerpt", "body"}
    if not isinstance(body, dict) or not required.issubset(body):
        return jsonify({"error": "blog post fields are required"}), 400
    slug = str(body["slug"]).strip().lower()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        return jsonify({"error": "invalid slug"}), 400
    if blog_repo.get_blog_post(slug):
        return jsonify({"error": "post already exists"}), 409
    content = body["body"]
    if (
        not isinstance(content, list)
        or not content
        or not all(isinstance(p, str) for p in content)
    ):
        return jsonify({"error": "body must be a non-empty array of paragraphs"}), 400
    try:
        minutes = max(1, min(60, int(body["readMinutes"])))
    except (TypeError, ValueError):
        return jsonify({"error": "readMinutes must be an integer"}), 400
    post = {
        "slug": slug,
        "title": str(body["title"])[:200],
        "tag": str(body["tag"])[:80],
        "date": str(body["date"])[:40],
        "readMinutes": minutes,
        "excerpt": str(body["excerpt"])[:500],
        "body": [p[:5000] for p in content[:50]],
    }
    blog_repo.create_blog_post(post)
    return jsonify(post), 201
