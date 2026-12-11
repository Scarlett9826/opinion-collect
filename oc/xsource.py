"""X / Twitter adapter.

Collection is delegated to the existing browser collector in crawler-playbook
(it captures GraphQL SearchTimeline / TweetDetail with the logged-in session).
What this module fixes is the *structure*: the raw files already carry
`in_reply_to` and `quoted_id`, but the upstream normalizer dropped them, which
made every reply look like a level-1 comment and lost quote posts entirely.

Mapping:
    in_reply_to -> parent_id   (so a reply-to-reply becomes depth >= 2)
    quoted_id   -> relation=quote, kind=post, extra.quote_of
    neither     -> kind=post
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

from .core import make_record


def _int(v):
    try:
        n = int(float(v))
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def load(raw_root: Path) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for path in sorted(glob.glob(str(raw_root / "x" / "*.jsonl"))):
        try:
            fh = Path(path).open(encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                tid = str(d.get("id") or "")
                if not tid or tid in seen:
                    continue
                seen.add(tid)

                reply_to = str(d.get("in_reply_to") or d.get("reply_to") or "").strip()
                quoted = str(d.get("quoted_id") or "").strip()
                conv = str(d.get("conversation_id") or "").strip()

                if reply_to:
                    kind, parent, relation = "comment", reply_to, "reply"
                elif quoted:
                    kind, parent, relation = "post", "", "quote"
                else:
                    kind, parent, relation = "post", "", "root"

                extra = {
                    "conversation_id": conv,
                    "reply_count": d.get("reply_count"),
                    "retweet_count": d.get("retweet_count"),
                    "quote_count": d.get("quote_count"),
                    "comment_count": d.get("reply_count") or 0,
                }
                if quoted:
                    extra["quote_of"] = quoted
                if d.get("anchor_id"):
                    extra["anchor_id"] = str(d["anchor_id"])

                rows.append(make_record(
                    "x", kind, tid,
                    root_id=conv or (tid if kind == "post" else ""),
                    parent_id=parent,
                    relation=relation,
                    text=d.get("text") or "",
                    author=d.get("author") or "",
                    time=_int(d.get("time")),
                    like=_int(d.get("like")),
                    url=d.get("url") or f"https://x.com/i/status/{tid}",
                    source="x:browser-graphql",
                    extra=extra,
                ))
    return rows
