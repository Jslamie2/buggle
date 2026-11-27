"""Blog post persistence operations."""
import json
import time
from database import db
from models import BlogPost
from .base import _commit


def list_blog_posts():
    return [
        _blog_dict(row)
        for row in BlogPost.query.order_by(
            BlogPost.created_at.desc(), BlogPost.slug
        ).all()
    ]


def _blog_dict(row):
    return {
        "slug": row.slug,
        "title": row.title,
        "tag": row.tag,
        "date": row.date,
        "readMinutes": row.read_minutes,
        "excerpt": row.excerpt,
        "body": json.loads(row.body_json),
    }


def get_blog_post(slug):
    row = db.session.get(BlogPost, slug)
    return _blog_dict(row) if row else None


def create_blog_post(post):
    row = BlogPost(
        slug=post["slug"],
        title=post["title"],
        tag=post["tag"],
        date=post["date"],
        read_minutes=post["readMinutes"],
        excerpt=post["excerpt"],
        body_json=json.dumps(post["body"], ensure_ascii=False),
        created_at=time.time(),
    )
    db.session.add(row)
    _commit()
