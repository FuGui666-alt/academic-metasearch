"""Defensive parsers used only by HAL, OSTI, NTRS and INSPIRE.

Do not fetch metadata links: these functions only validate and normalize values.
An invalid response envelope raises; malformed individual records are isolated.
"""
from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

from ..normalize import normalize_doi


def text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def strings(value: object) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [s for v in values if (s := text(v)) is not None]


def first_text(value: object) -> str | None:
    return next(iter(strings(value)), None)


def objects(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def source_id(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    value = str(value).strip()
    return value if value and not any(c.isspace() or ord(c) < 32 for c in value) else ""


def year(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1000 <= value <= 9999 else None
    s = text(value)
    if s and re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?(?:[T ].*)?)?", s):
        return year(int(s[:4]))
    return None


def count(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            value = int(value)
        except ValueError:  # Python also rejects excessively long decimal strings.
            return None
    return value if isinstance(value, int) and value >= 0 else None


def doi(value: object) -> str | None:
    # normalize_doi expects a string; don't let a bad optional DOI drop a record.
    for s in strings(value):
        if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in s):
            continue
        if d := normalize_doi(s):
            return d
    return None


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif not self.hidden:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(self.hidden - 1, 0)
        elif not self.hidden:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def abstract(value: object) -> str | None:
    s = first_text(value)
    if not s:
        return None
    parser = _PlainText()
    # Decode entity-escaped markup before removing tags as well as literal markup.
    try:
        parser.feed(unescape(s))
        parser.close()
    except AssertionError:  # HTMLParser rejects unknown marked sections in bad XML.
        return None
    return " ".join("".join(parser.parts).split()) or None


def safe_url(value: object, *, base: str | None = None) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    # Check before stripping/urlsplit, which otherwise silently discard controls.
    try:
        decoded = unquote(value, errors="strict")
    except UnicodeDecodeError:
        return None
    if any(c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in decoded):
        return None
    if "\\" in decoded:
        return None
    if base and value.startswith("/") and not value.startswith("//"):
        value = urljoin(base, value)
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        _ = parsed.port  # Reject malformed ports too.
        return value
    except ValueError:
        return None


def hosted_url(value: object, hosts: tuple[str, ...], *, base: str | None = None) -> str | None:
    url = safe_url(value, base=base)
    if not url:
        return None
    host = urlsplit(url).hostname.lower()
    return url if any(host == h or host.endswith("." + h) for h in hosts) else None


def search_size(query: str, limit: int, maximum: int = 100) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be an integer")  # noqa: TRY004 - deliberate input validation error.
    if not isinstance(query, str):
        raise ValueError("query must be a string")  # noqa: TRY004 - deliberate input validation error.
    return min(limit, maximum) if query.strip() and limit > 0 else 0


def envelope_items(
    data: object, path: tuple[str, ...], source: str,
    total_path: tuple[str, ...] | None = None,
) -> list:
    value = data
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"{source}: invalid response envelope ({'.'.join(path)})")
        value = value[key]
    if not isinstance(value, list):
        raise ValueError(f"{source}: expected a record array ({'.'.join(path)})")  # noqa: TRY004 - invalid upstream payload.
    if isinstance(data, dict) and any(k in data for k in ("error", "errors", "errorDescription")):
        raise ValueError(f"{source}: upstream error response")
    if total_path:
        total = data
        for key in total_path:
            if not isinstance(total, dict) or key not in total:
                raise ValueError(f"{source}: missing response total")
            total = total[key]
        # Elasticsearch-compatible totals may be objects rather than integers.
        if isinstance(total, dict):
            total = total.get("value")
        if count(total) is None:
            raise ValueError(f"{source}: invalid response total")
    return value
