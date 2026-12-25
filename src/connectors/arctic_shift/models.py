"""Arctic Shift records, and the helpers that read the archive's raw payloads."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict


class ArchivePost(BaseModel):
    """One archived post. `raw` is the post exactly as the archive returned it."""

    model_config = ConfigDict(frozen=True)

    id: str
    created_utc: float
    raw: dict[str, Any]


def count_comments(nodes: list) -> tuple[int, int]:
    """(comments, collapsed ids) in a tree response."""
    comments = collapsed = 0
    for node in nodes or []:
        if node.get("kind") == "more":
            collapsed += len((node.get("data") or {}).get("children") or [])
            continue
        comments += 1
        replies = (node.get("data") or {}).get("replies")
        if isinstance(replies, dict):
            more_comments, more_collapsed = count_comments(
                (replies.get("data") or {}).get("children")
            )
            comments, collapsed = comments + more_comments, collapsed + more_collapsed
    return comments, collapsed


def is_removed(post: Mapping) -> bool:
    """Whether the post was removed or deleted."""
    return (
        bool(post.get("removed_by_category"))
        or post.get("selftext") in ("[removed]", "[deleted]")
        or post.get("title") in ("[deleted by user]", "[removed]")
    )
