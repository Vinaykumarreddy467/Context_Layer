"""Turn a client's own compaction summary into handoff fields.

When Claude Code compacts a conversation, the model that lived through the
session writes a structured summary (sections such as "Errors and fixes",
"Pending Tasks", "Current Work", "Optional Next Step"). That beats anything
re-summarizing the raw transcript can produce, and it costs nothing, so the
PostCompact hook stores it as a handoff. Parsing is defensive: unknown
layouts still yield a summary, just no structured lists.
"""

import re

MAX_ITEMS = 12
MAX_ITEM_CHARS = 400

# "1. Current Work:", "## Current Work", "**Current Work:**", "Current Work:"
# -- unindented lines only.
_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s+(?P<md>.+?)|\d+\.\s+(?P<num>[^\n]+?):|\*\*(?P<bold>[^*\n]+?):?\*\*:?"
    r"|(?P<plain>[A-Z][^:\n]{2,60}):)\s*$")
_BULLET_RE = re.compile(r"^(?P<indent>\s*)(?:[-*•]|\d+[.)])\s+(?P<text>.+)$")
_BULLET_MARK_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
# Claude Code wraps the summary in a preamble and resume instructions when it
# writes it into the transcript; PostCompact's compact_summary may include them.
_PREAMBLE_END_RE = re.compile(r"^\s*Summary:\s*$", re.M)
_TRAILER_RE = re.compile(
    r"^\s*(?:If you need specific details from before compaction|"
    r"Continue the conversation from where it left off)", re.M)

# Section titles (lower case) -> field, matched by substring.
_FIELDS = (
    ("decision", "decisions"),
    ("error", "dead_ends"),
    ("dead end", "dead_ends"),
    ("pending", "next_steps"),
    ("next step", "next_steps"),
    ("current work", "current_work"),
    ("primary request", "request"),
)


def strip_wrapper(text: str) -> str:
    """The summary itself, without the client's preamble and resume instructions."""
    match = _PREAMBLE_END_RE.search(text)
    if match:
        text = text[match.end():]
    trailer = _TRAILER_RE.search(text)
    if trailer:
        text = text[:trailer.start()]
    return text.strip()


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        heading = None if line[:1].isspace() else _HEADING_RE.match(line)
        if heading:
            title = next(g for g in heading.groups() if g)
            current = re.sub(r"\s*\(.*?\)\s*$", "", title).strip(" *").lower()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return sections


def _clean(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return " ".join(text.split())[:MAX_ITEM_CHARS]


def _items(lines: list[str]) -> list[str]:
    """Top-level bullets. A lead-in bullet ending in ':' yields its children as items;
    other children are folded into their parent."""
    bullets = []  # (indent, text)
    for line in lines:
        match = _BULLET_RE.match(line)
        if match:
            bullets.append([len(match["indent"].expandtabs()), match["text"].strip()])
        elif line.strip() and bullets:
            bullets[-1][1] += " " + line.strip()  # wrapped bullet text
    if not bullets:
        paragraph = _clean(" ".join(lines))
        return [paragraph] if paragraph else []

    top = min(indent for indent, _ in bullets)
    items: list[str] = []
    parent, children = None, []

    def flush():
        if parent is None:
            return
        if children and parent.rstrip().endswith(":"):
            # A lead-in ("Optional open items:") only introduces its children.
            items.extend(_clean(child) for child in children)
        elif children:
            items.append(_clean(parent + " (" + "; ".join(children) + ")"))
        else:
            items.append(_clean(parent))

    for indent, text in bullets:
        if indent == top:
            flush()
            parent, children = text, []
        else:
            children.append(text)
    flush()
    return [item for item in items if item][:MAX_ITEMS]


def parse(text: str) -> dict:
    """Handoff fields from a compaction summary.

    Returns summary, decisions ([{"text", "rationale"}]), next_steps, dead_ends
    and structured (whether any known section was found).
    """
    body = strip_wrapper(text or "")
    found: dict[str, list[str]] = {}
    for title, lines in _sections(body).items():
        for keyword, field in _FIELDS:
            if keyword in title:
                found.setdefault(field, []).extend(lines)
                break

    def paragraph(field: str, limit: int) -> str:
        lines = (_BULLET_MARK_RE.sub("", line) for line in found.get(field, []))
        return " ".join(" ".join(lines).split())[:limit]

    parts = []
    if found.get("request"):
        parts.append("Request: " + paragraph("request", 600))
    if found.get("current_work"):
        parts.append("Current work: " + paragraph("current_work", 1200))
    summary = "\n\n".join(parts) or " ".join(body.split())[:1500]

    return {
        "summary": re.sub(r"\*\*(.+?)\*\*", r"\1", summary),
        "decisions": [{"text": item, "rationale": "recorded in the session summary"}
                      for item in _items(found.get("decisions", []))],
        "next_steps": _items(found.get("next_steps", [])),
        "dead_ends": _items(found.get("dead_ends", [])),
        "structured": bool(found),
    }
