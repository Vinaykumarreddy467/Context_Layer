"""File-path matching shared by the core and the edit-time hook.

Standard library only: the PreToolUse hook loads this file directly so each
edit doesn't pay for importing the whole package.
"""

import re

LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")


def file_matches(stored: str, query: str) -> bool:
    """Whether a stored file reference is query itself or ends with it as whole path segments.

    Ignores :line suffixes and treats / and \\ alike, so 'auth.py' matches
    'src/auth.py:42' and 'src\\auth.py' but not 'oauth.py'.
    """
    stored = LINE_SUFFIX_RE.sub("", stored).replace("\\", "/")
    query = LINE_SUFFIX_RE.sub("", query.strip()).replace("\\", "/").strip("/")
    return bool(query) and (stored == query or stored.endswith("/" + query))


def file_basename(path: str) -> str:
    """The last path segment, without a :line suffix ('src/a.py:3' -> 'a.py')."""
    return re.split(r"[\\/]", LINE_SUFFIX_RE.sub("", path.strip()))[-1]
