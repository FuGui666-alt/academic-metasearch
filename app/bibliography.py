"""Bounded, offline bibliography interchange; deliberately independent of merger.

CNKI support means the explicit EndNote (%0/%A/%T) and RefWorks
(RT/A1/T1/...) tag dialects, not arbitrary CNKI download formats.
BibTeX strings/preambles are not evaluated or expanded. Only literal fields
are accepted. No function in this module performs I/O or network enrichment.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from urllib.parse import unquote, urlsplit, urlunsplit

from .models import PaperRecord

MAX_TEXT_BYTES = 1048576
MAX_RECORDS = 500
_MAX_FIELD_CHARS = 65536
_MAX_LIST_ITEMS = 200
_MAX_DEPTH = 64
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")
_ENTRY = re.compile(r"@([A-Za-z]+)\s*([({])")
_META_FIELDS = (
    "volume", "issue", "pages", "publisher", "address", "entry_type",
    "booktitle", "editor", "edition", "series", "number", "chapter",
    "note", "isbn", "issn", "language", "month", "date", "citation_key",
)
_BIB_META = {key: ("issue" if key == "number" else key) for key in _META_FIELDS}
_RIS_META = {
    "VL": "volume", "IS": "issue", "PB": "publisher", "CY": "address",
    "SN": "issn", "ET": "edition", "LA": "language", "N1": "note",
    "T3": "series", "M1": "number", "SE": "chapter", "DA": "date",
}
_END_META = {
    "V": "volume", "N": "issue", "P": "pages", "I": "publisher",
    "C": "address", "B": "booktitle", "E": "editor", "7": "edition",
    "S": "series", "@": "isbn", "G": "language", "Z": "note",
}
_REF_META = {
    "VO": "volume", "IS": "issue", "PB": "publisher", "PP": "address",
    "JF": "venue", "SN": "issn", "ED": "edition", "LA": "language",
    "NO": "note",
}
_TYPE_BIB = {
    "JOUR": "article", "Journal Article": "article", "Journal": "article",
    "BOOK": "book", "Book": "book", "CHAP": "incollection",
    "Book Section": "incollection", "CONF": "inproceedings",
    "Conference Paper": "inproceedings", "THES": "phdthesis",
    "Thesis": "phdthesis", "RPRT": "techreport", "Report": "techreport",
    "DATA": "misc", "Data": "misc", "GEN": "misc",
    "Generic": "misc", "Electronic Article": "article",
}
_BIB_RIS_TYPE = {
    "article": "JOUR", "book": "BOOK", "inbook": "CHAP",
    "incollection": "CHAP", "inproceedings": "CONF", "conference": "CONF",
    "phdthesis": "THES", "mastersthesis": "THES", "techreport": "RPRT",
}
_BIB_CSL_TYPE = {
    "article": "article-journal", "book": "book", "inbook": "chapter",
    "incollection": "chapter", "inproceedings": "paper-conference",
    "conference": "paper-conference", "phdthesis": "thesis",
    "mastersthesis": "thesis", "techreport": "report", "misc": "document",
}


class BibliographyError(ValueError):
    """Invalid/unsupported input, or an input/output resource limit."""


class _InvalidUnicodeError(BibliographyError):
    """Unicode failures are hard validation errors, not skippable records."""


def _byte_size(text: str) -> int:
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise _InvalidUnicodeError("Text must contain valid Unicode") from exc


def _format(value: str, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str) or len(value) > 32:
        raise BibliographyError("Unsupported bibliography format")
    value = value.strip().lower()
    if value not in allowed:
        raise BibliographyError("Unsupported bibliography format")
    return value


def _text(value, field: str, warnings: list[str], *, required=False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise BibliographyError(f"{field} must be a string")
    if len(value) > _MAX_FIELD_CHARS or _byte_size(value) > MAX_TEXT_BYTES:
        raise BibliographyError(f"{field} exceeds the field limit")
    if _CONTROL.search(value):
        warnings.append(f"{field}: control characters/line breaks replaced")
        value = _CONTROL.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip()
    if required and not value:
        raise BibliographyError(f"{field} is required")
    return value


def _list(value, field: str, warnings: list[str]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > _MAX_LIST_ITEMS:
        raise BibliographyError(f"{field} must be a bounded list of strings")
    return [item for item in (_text(v, field, warnings) for v in value) if item]


def _year(value, warnings: list[str]) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        warnings.append("year: invalid value ignored")
        return None
    if isinstance(value, str) and len(value) > 64:
        raise BibliographyError("year exceeds the field limit")
    match = re.fullmatch(r"\s*(\d{4})(?:[/-]\d{1,2}(?:[/-]\d{1,2})?)?\s*", str(value))
    if match and 1000 <= int(match[1]) <= 2999:
        return int(match[1])
    warnings.append("year: invalid value ignored")
    return None


def _doi(value, warnings: list[str]) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 8192:
        raise BibliographyError("doi must be a bounded string")
    _byte_size(value)  # JSON may decode a lone surrogate; reject before key hashing.
    raw = value
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", value.strip(), flags=re.IGNORECASE)
    if (_CONTROL.search(raw) or re.search(r"[\s<>\"{}\\]", value)
            or not re.fullmatch(r"10\.\d{4,9}/\S+", value, re.IGNORECASE)):
        warnings.append("doi: invalid value ignored")
        return None
    return value.lower()


def _url(value, warnings: list[str]) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 8192:
        raise BibliographyError("URL must be a bounded string")
    # Check BEFORE trimming/normalizing: urlsplit otherwise silently removes tabs.
    if (_CONTROL.search(value) or re.search(r"\s|\\|[<>\"]", value)
            or re.search(r"%(?![0-9a-fA-F]{2})", value)):
        warnings.append("URL: unsafe value ignored")
        return None
    try:
        # Test decoded Unicode, not individual UTF-8 continuation bytes. A
        # valid escaped € or Chinese path is not an encoded control character.
        if _CONTROL.search(unquote(value, encoding="utf-8", errors="strict")):
            raise ValueError("encoded control character")
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or "@" in parsed.netloc or "%" in parsed.hostname or parsed.port == 0):
            raise ValueError("unsafe URL")
        return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path,
                           parsed.query, parsed.fragment))
    except (ValueError, UnicodeError):
        warnings.append("URL: unsafe value ignored")
        return None


def _identity_text(value: str) -> str:
    # Preserve punctuation and review/survey suffixes; require full author list.
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _identity(record: dict):
    if not record["authors"] or record["year"] is None:
        return None
    return (_identity_text(record["title"]),
            tuple(_identity_text(a) for a in record["authors"]), record["year"])


def _merge_into(first: dict, other: dict, warnings: list[str]) -> None:
    left = first["extra"]["bibliography"]
    right = other["extra"]["bibliography"]
    for key in ("title", "authors", "doi", "year", "venue", "abstract", "landing_url"):
        primary, incoming = first.get(key), other.get(key)
        if not primary and incoming:
            first[key] = list(incoming) if isinstance(incoming, list) else incoming
        elif primary and incoming and primary != incoming:
            conflicts = left.setdefault("conflicts", {})
            values = conflicts.setdefault(key, [list(primary) if isinstance(primary, list) else primary])
            if incoming not in values:
                values.append(list(incoming) if isinstance(incoming, list) else incoming)
            warnings.append(f"duplicate: conflicting {key} retained in extra; first value preferred")
    for keyword in other["keywords"]:
        if keyword not in first["keywords"]:
            first["keywords"].append(keyword)
    for key, value in right.items():
        if key not in left or not left[key]:
            left[key] = value
        elif left[key] != value:
            if key == "author_literals":
                left[key] = list(dict.fromkeys(left[key] + value))
            else:
                conflicts = left.setdefault("conflicts", {})
                values = conflicts.setdefault(key, [left[key]])
                if value not in values:
                    values.append(value)
                warnings.append(f"duplicate: conflicting {key} retained in extra; first value preferred")
    for source in other["sources"]:
        if source not in first["sources"]:
            first["sources"].append(source)
    for source, ident in other["all_ids"].items():
        key = source
        counter = 2
        while key in first["all_ids"] and first["all_ids"][key] != ident:
            key = f"{source}:{counter}"
            counter += 1
        first["all_ids"][key] = ident


def _deduplicate(records: list[dict], warnings: list[str]) -> list[dict]:
    """本地题录导入的「保守去重」规则（刻意区别于检索合并层）。

    与 merger.merge 的模糊/作品级聚类不同，导入面向用户自己整理的题录，
    宁可少并也不误并：
      - DOI 不同绝不合并（即使标题相同）；DOI 归一化口径与公共 normalize_doi
        一致（去 URL 前缀、小写、10.\\d{4,9}/\\S+ 校验）；
      - 无 DOI 时按「保留标点与综述尾缀的标题 + 完整作者列表 + 年份」判同，
        比检索层的归一标题+首作者更严格；
      - 多条不同 DOI 同时匹配一条无 DOI 记录时视为歧义，保留分开并告警。
    因此导入不会套用 work 作品级聚类，避免把用户明确分开的版本强行合并。
    """
    result: list[dict] = []
    for record in records:
        matches = []
        identity = _identity(record)
        for previous in result:
            doi, previous_doi = record["doi"], previous["doi"]
            if doi and previous_doi:
                if doi == previous_doi:
                    matches.append(previous)
                continue  # Different DOIs NEVER merge, including title matches.
            if identity is not None and identity == _identity(previous):
                matches.append(previous)
        if len({r["doi"] for r in matches if r["doi"]}) > 1:
            warnings.append("duplicate: ambiguous DOI-less record kept separate")
            result.append(record)
        elif matches:
            _merge_into(matches[0], record, warnings)
        else:
            result.append(record)
    return result


def _bib_chunks(text: str, warnings: list[str]) -> list[str | None]:
    """Bound entries before pyparsing; recover a later line-start entry on damage."""
    records: list[str | None] = []
    pos = 0
    while match := _ENTRY.search(text, pos):
        start, opening = match.start(), match[2]
        end = match.end()
        depth = 1
        quoted = False
        escaped = False
        braces = 0
        excessive = False
        closing = "}" if opening == "{" else ")"
        for index in range(end, len(text)):
            char = text[index]
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if opening == "{":
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
            else:
                if char == '"' and braces == 0:
                    quoted = not quoted
                elif char == "{" and not quoted:
                    braces += 1
                elif char == "}" and not quoted:
                    braces -= 1
                elif char == closing and not quoted and braces == 0:
                    depth = 0
            if depth > _MAX_DEPTH or braces > _MAX_DEPTH:
                excessive = True
            if depth == 0:
                end = index + 1
                break
        else:
            end = len(text)
            recovery = re.search(r"(?m)^\s*@(?=[A-Za-z]+\s*[({])", text[match.end():])
            if recovery:
                end = match.end() + recovery.start()
            depth = -1
        kind = match[1].lower()
        if kind in ("string", "preamble", "comment"):
            if kind != "comment":
                warnings.append(f"BibTeX @{kind} ignored; macros are disabled")
        else:
            records.append(None if depth != 0 or excessive else text[start:end])
            if len(records) > MAX_RECORDS:
                raise BibliographyError("Too many bibliography records")
            if excessive:
                warnings.append("BibTeX: nesting limit exceeded; record ignored")
        pos = max(end, match.end())
    return records


def _bib_unicode(value: str) -> str:
    from bibtexparser.latexenc import latex_to_unicode
    # Preserve escaped literal braces/backslashes before the library removes
    # grouping braces. This is textual conversion, never TeX execution.
    escapes = {r"\textbackslash{}": "\\", r"\textasciitilde{}": "~",
               r"\textasciicircum{}": "^", r"\textbraceleft{}": "{",
               r"\textbraceright{}": "}", r"\{": "{", r"\}": "}",
               r"\%": "%", r"\&": "&", r"\#": "#", r"\_": "_", r"\$": "$"}
    prefix = "\ue000BIB"
    while prefix in value:
        prefix += "X"
    saved = []

    def save(match):
        token = prefix + str(len(saved)) + "\ue001"
        saved.append((token, escapes[match[0]]))
        return token

    pattern = "|".join(re.escape(key) for key in escapes)
    value = latex_to_unicode(re.sub(pattern, save, value))
    for token, literal in saved:
        value = value.replace(token, literal)
    return value


def _bib_authors(value: str) -> tuple[list[str], list[str]]:
    chunks = []
    depth = 0
    escaped = False
    start = 0
    index = 0
    while index < len(value):
        char = value[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif depth == 0:
            match = re.match(r"\s+and\s+", value[index:], re.IGNORECASE)
            if match:
                chunks.append(value[start:index].strip())
                index += len(match[0])
                start = index
                continue
        index += 1
    chunks.append(value[start:].strip())
    if len(chunks) > _MAX_LIST_ITEMS:
        raise BibliographyError("Too many authors")
    authors, literals = [], []
    for chunk in chunks:
        if not chunk:
            continue
        author = _bib_unicode(chunk)
        authors.append(author)
        if chunk.startswith("{") and chunk.endswith("}"):
            literals.append(author)
    return authors, literals


def _parse_bibtex(text: str, warnings: list[str]) -> list[dict | None]:
    chunks = _bib_chunks(text, warnings)
    try:
        import bibtexparser
        from bibtexparser.bparser import BibTexParser
    except ImportError as exc:
        raise BibliographyError("BibTeX support requires bibtexparser >=1.4.1,<2") from exc
    records = []
    for index, chunk in enumerate(chunks, 1):
        if chunk is None:
            records.append(None)
            continue
        parser = BibTexParser(common_strings=False)
        parser.ignore_nonstandard_types = False
        parser.homogenize_fields = False
        parser.interpolate_strings = False
        try:
            # bibtexparser 1.x's nesting grammar counts escaped braces. Protect
            # literal braces with balanced textual TeX spellings before parsing.
            protected = re.sub(r"(?<!\\)\\([{}])", lambda m: (
                r"\textbraceleft{}" if m[1] == "{" else r"\textbraceright{}"), chunk)
            database = bibtexparser.loads(protected, parser=parser)
            if len(database.entries) != 1:
                raise ValueError("broken entry")
            raw = database.entries[0]
            if any(not isinstance(value, str) for value in raw.values()):
                raise ValueError("macro/string expressions are not supported")
            # Reject extremely long fields even when the complete input is bounded.
            if any(len(value) > _MAX_FIELD_CHARS for value in raw.values()):
                raise BibliographyError("BibTeX field exceeds the field limit")
            fields = {key.lower(): value for key, value in raw.items()}
            authors, literals = _bib_authors(fields.get("author", ""))
            metadata = {dest: _bib_unicode(fields[key]) for key, dest in _BIB_META.items()
                        if key in fields and key not in ("entry_type", "citation_key")}
            metadata["entry_type"] = fields.get("entrytype", "misc").lower()
            # In a book/collection, BibTeX number is the series number, not
            # a journal issue. Preserve its meaning across export/readback.
            if "number" in fields and metadata["entry_type"] not in ("article", "misc"):
                metadata.pop("issue", None)
                metadata["number"] = _bib_unicode(fields["number"])
            metadata["citation_key"] = fields.get("id", str(index))
            if literals:
                metadata["author_literals"] = literals
            record = {
                "title": _bib_unicode(fields.get("title", "")), "authors": authors,
                "year": fields.get("year"),
                "doi": _bib_unicode(fields["doi"]) if "doi" in fields else None,
                "venue": _bib_unicode(fields.get("journal") or fields.get("booktitle", "")),
                "abstract": _bib_unicode(fields.get("abstract", "")),
                "keywords": re.split(r"\s*[;,]\s*", _bib_unicode(fields.get("keywords", ""))),
                "landing_url": _bib_unicode(fields["url"]) if "url" in fields else None,
                "id": fields.get("id", str(index)),
                "extra": {"bibliography": metadata},
            }
            known = {"entrytype", "id", "title", "author", "year", "doi", "journal",
                     "abstract", "keywords", "url"} | set(_BIB_META)
            if set(fields) - known:
                warnings.append(f"record {index}: unsupported BibTeX fields ignored")
            records.append(record)
        except BibliographyError:
            raise
        except (ValueError, TypeError, KeyError, RecursionError, IndexError) as exc:
            warnings.append(f"record {index}: invalid BibTeX entry ({type(exc).__name__})")
            records.append(None)
    return records


def _tagged_chunks(text: str, fmt: str, warnings: list[str]) -> list[dict | None]:
    if fmt == "ris":
        pattern = re.compile(r"^([A-Z0-9]{2})\s*-\s?(.*)$")
        start_tag, end_tag = "TY", "ER"
    elif fmt == "endnote":
        pattern = re.compile(r"^%([A-Za-z0-9@])\s?(.*)$")
        start_tag, end_tag = "0", None
    else:
        pattern = re.compile(r"^([A-Z][A-Z0-9])(?:\s+-\s*|\s+)(.*)$", re.IGNORECASE)
        start_tag, end_tag = "RT", None
    records = []
    current: dict[str, list[str]] = {}
    last_tag = None
    malformed = False

    def finish():
        nonlocal current, last_tag, malformed
        if current or malformed:
            records.append(None if malformed else current)
            if len(records) > MAX_RECORDS:
                raise BibliographyError("Too many bibliography records")
        current, last_tag, malformed = {}, None, False

    for line in text.splitlines():
        if not line.strip():
            # RIS permits blank lines inside a record; only ER/TY end it.
            if fmt != "ris":
                finish()
            continue
        match = pattern.match(line)
        if match:
            tag, value = match.groups()
            tag = tag.upper()
            if tag == start_tag and current:
                if fmt == "ris":
                    warnings.append("RIS: missing ER terminator; recovered at TY")
                finish()
            if tag == end_tag:
                if current:
                    finish()
                else:
                    warnings.append("RIS: stray ER ignored")
                continue
            current.setdefault(tag, []).append(value)
            last_tag = tag
            if len(current[tag]) > _MAX_LIST_ITEMS:
                raise BibliographyError("Too many repeated bibliography fields")
        elif last_tag and line[:1].isspace():
            current[last_tag][-1] += " " + line.strip()
        else:
            warnings.append(f"{fmt}: unrecognized line ignored")
            if current:
                malformed = True
    if fmt == "ris" and current:
        warnings.append("RIS: missing ER terminator; recovered at end of input")
    finish()
    return records


def _first(fields: dict, *keys: str) -> str | None:
    for key in keys:
        if values := fields.get(key):
            return values[0]
    return None


def _values(fields: dict, *keys: str) -> list[str]:
    values = []
    for key in keys:
        values.extend(fields.get(key, []))
    return values


def _parse_tagged(text: str, fmt: str, warnings: list[str]) -> list[dict | None]:
    chunks = _tagged_chunks(text, fmt, warnings)
    records = []
    for index, fields in enumerate(chunks, 1):
        if fields is None:
            records.append(None)
            continue
        if fmt == "ris":
            title = _first(fields, "TI", "T1")
            authors = _values(fields, "AU", "A1")
            year, doi, url = _first(fields, "PY", "Y1", "DA"), _first(fields, "DO"), _first(fields, "UR")
            venue, abstract = _first(fields, "JO", "JF", "T2", "JA"), _first(fields, "AB", "N2")
            keywords, meta_map, entry_type = _values(fields, "KW"), _RIS_META, _first(fields, "TY")
            pages, end_page = _first(fields, "SP"), _first(fields, "EP")
            ident = _first(fields, "ID", "AN")
            known = set(meta_map) | {"TY", "TI", "T1", "AU", "A1", "PY", "Y1", "DA", "DO", "UR", "JO", "JF", "T2", "JA", "AB", "N2", "KW", "SP", "EP", "ID", "AN", "A2", "M3"}
        elif fmt == "endnote":
            title, authors = _first(fields, "T"), _values(fields, "A")
            year, doi, url = _first(fields, "D"), _first(fields, "R"), _first(fields, "U")
            venue, abstract = _first(fields, "J", "B"), _first(fields, "X")
            keywords, meta_map, entry_type = _values(fields, "K"), _END_META, _first(fields, "0")
            pages, end_page, ident = _first(fields, "P"), None, _first(fields, "F")
            known = set(meta_map) | {"T", "A", "D", "R", "U", "J", "X", "K", "0", "F"}
        else:
            title, authors = _first(fields, "T1"), _values(fields, "A1")
            year, doi, url = _first(fields, "YR"), _first(fields, "DO"), _first(fields, "UL", "LK")
            venue, abstract = _first(fields, "JF", "JO", "T2"), _first(fields, "AB")
            keywords, meta_map, entry_type = _values(fields, "K1"), _REF_META, _first(fields, "RT")
            pages, end_page, ident = _first(fields, "SP"), _first(fields, "OP", "EP"), _first(fields, "ID")
            # CNKI OP alone is the complete original pagination, including
            # discontiguous ranges. Only combine it as EP when SP is present.
            if not pages:
                pages, end_page = end_page, None
            known = set(meta_map) | {"RT", "A1", "T1", "YR", "DO", "UL", "LK", "JO", "T2", "AB", "K1", "SP", "OP", "EP", "ID", "A2"}
        metadata = {dest: _first(fields, tag) for tag, dest in meta_map.items()
                    if dest != "venue" and _first(fields, tag)}
        metadata["entry_type"] = _TYPE_BIB.get(entry_type, "misc")
        if fmt == "ris":
            if work_type := _first(fields, "M3"):
                if work_type in _BIB_RIS_TYPE or work_type == "misc":
                    metadata["entry_type"] = work_type
                else:
                    warnings.append(f"record {index}: unsupported RIS M3 type ignored")
            if _first(fields, "T2") and _first(fields, "JO", "JF", "JA"):
                metadata["booktitle"] = _first(fields, "T2")
            for serial in _values(fields, "SN"):
                digits = re.sub(r"[\s-]", "", serial)
                if re.fullmatch(r"(?:97[89]\d{10}|\d{9}[\dXx])", digits):
                    metadata["isbn"] = serial
                    if metadata.get("issn") == serial:
                        metadata.pop("issn", None)
                else:
                    metadata["issn"] = serial
        if entry_type and entry_type not in _TYPE_BIB:
            warnings.append(f"record {index}: unknown publication type retained as note")
            metadata["note"] = "Publication type: " + entry_type
        if pages:
            metadata["pages"] = pages + ("-" + end_page if end_page and end_page != pages else "")
        if editors := _values(fields, "A2"):
            metadata["editor"] = " and ".join(editors)
        if set(fields) - known:
            warnings.append(f"record {index}: unsupported {fmt} tags ignored")
        # CNKI often puts a complete semicolon-separated author list in one A1/%A.
        if fmt != "ris":  # Each RIS AU/A1 is one name, including corporate semicolons.
            authors = [a.strip() for item in authors for a in re.split(r"[;；]", item) if a.strip()]
        keywords = [k.strip() for item in keywords for k in re.split(r"[;；]", item) if k.strip()]
        records.append({"title": title, "authors": authors, "year": year, "doi": doi,
                        "venue": venue, "abstract": abstract, "keywords": keywords,
                        "landing_url": url, "id": ident or str(index),
                        "extra": {"bibliography": metadata}})
    return records


def _metadata(extra, warnings: list[str]) -> dict:
    """Project a shallow allowlist; never serialize arbitrary caller extra."""
    if extra is None:
        return {}
    if not isinstance(extra, dict):
        raise BibliographyError("extra must be a dictionary")
    if len(extra) > 128:
        raise BibliographyError("extra exceeds the key limit")
    raw = extra.get("bibliography", {})
    if not isinstance(raw, dict):
        raise BibliographyError("extra.bibliography must be a dictionary")
    if len(raw) > 64:
        raise BibliographyError("extra.bibliography exceeds the key limit")
    result = {}
    for field in _META_FIELDS:
        if raw.get(field) is not None:
            value = _text(raw[field], "bibliography." + field, warnings)
            if value:
                result[field] = value
    if "author_literals" in raw:
        result["author_literals"] = _list(raw["author_literals"], "author_literals", warnings)
    if raw.get("conflicts"):
        warnings.append("bibliography: conflicting metadata present; primary values exported")
    if set(raw) - set(_META_FIELDS) - {"author_literals", "conflicts"}:
        warnings.append("bibliography: unsupported extra fields ignored")
    return result


def _record(raw: dict, fmt: str, index: int, warnings: list[str]) -> dict:
    if not isinstance(raw, dict):
        raise BibliographyError("Record must be a flat dictionary")
    title = _text(raw.get("title"), "title", warnings, required=True)
    authors = _list(raw.get("authors"), "authors", warnings)
    keywords = _list(raw.get("keywords"), "keywords", warnings)
    metadata = _metadata(raw.get("extra"), warnings)
    year = _year(raw.get("year"), warnings)
    doi = _doi(raw.get("doi"), warnings)
    landing = _url(raw.get("landing_url"), warnings)
    source = "bibliography:" + fmt
    record = PaperRecord(
        source=source, title=title, authors=authors,
        id=_text(raw.get("id", str(index)), "id", warnings),
        year=year, doi=None,  # Own strict DOI normalizer; avoid permissive model coercion.
        venue=_text(raw.get("venue"), "venue", warnings) or None,
        abstract=_text(raw.get("abstract"), "abstract", warnings) or None,
        keywords=keywords, fulltext_url=None, oa_status="unknown", landing_url=landing,
        rank=index, extra={"bibliography": metadata},
    ).to_dict()
    record["doi"] = doi
    record["sources"] = [source]
    record["all_ids"] = {source: record["id"]}
    return record


def import_bibliography(text: str, format: str = "auto") -> dict:
    """Parse literals and strictly deduplicate, returning flat PaperRecord dicts."""
    fmt = _format(format, ("auto", "bibtex", "ris", "endnote", "refworks"))
    if not isinstance(text, str):
        raise BibliographyError("Bibliography text must be a string")
    if _byte_size(text) > MAX_TEXT_BYTES:
        raise BibliographyError("Bibliography text exceeds MAX_TEXT_BYTES")
    if not text.strip():
        raise BibliographyError("Bibliography text is empty")
    text = text.lstrip("\ufeff")
    if fmt == "auto":
        if re.search(r"(?m)^\s*@[A-Za-z]+\s*[({]", text):
            fmt = "bibtex"
        elif re.search(r"(?m)^TY\s*-", text):
            fmt = "ris"
        elif re.search(r"(?m)^%[0AT]\s", text):
            fmt = "endnote"
        elif re.search(r"(?m)^RT\s+", text):
            fmt = "refworks"
        else:
            raise BibliographyError("Cannot detect a supported bibliography format")
    warnings: list[str] = []
    parsed = _parse_bibtex(text, warnings) if fmt == "bibtex" else _parse_tagged(text, fmt, warnings)
    if len(parsed) > MAX_RECORDS:
        raise BibliographyError("Too many bibliography records")
    records = []
    for index, raw in enumerate(parsed, 1):
        if raw is None:
            warnings.append(f"record {index}: invalid record ignored")
            continue
        try:
            records.append(_record(raw, fmt, index, warnings))
        except BibliographyError as exc:
            # Limits are hard failures, not a way to silently truncate the batch.
            if isinstance(exc, _InvalidUnicodeError) or "limit" in str(exc):
                raise
            warnings.append(f"record {index}: {exc}; record ignored")
    if not records:
        raise BibliographyError("No valid bibliography records")
    result = _deduplicate(records, warnings)
    output = {"format": fmt, "input_count": len(parsed), "total": len(result),
              "duplicates": len(records) - len(result), "warnings": warnings, "results": result}
    if _byte_size(json.dumps(output, ensure_ascii=False)) > MAX_TEXT_BYTES:
        raise BibliographyError("Imported bibliography output exceeds MAX_TEXT_BYTES")
    return output


def _bib_escape(value: str) -> str:
    substitutions = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}",
                     "%": r"\%", "&": r"\&", "#": r"\#", "_": r"\_",
                     "$": r"\$", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(substitutions.get(char, char) for char in value)


def _citation_keys(records: list[dict]) -> list[str]:
    keys, used = [], set()
    for record in records:
        identity = json.dumps([record["title"], record["authors"], record["year"], record["doi"]],
                              ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:10]
        slug = re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", record["title"]).encode("ascii", "ignore").decode().lower())[:24]
        base = (slug or "cite") + str(record["year"] or "") + "_" + digest
        key, counter = base, 2
        while key in used:
            key = base + "_" + str(counter)
            counter += 1
        used.add(key)
        keys.append(key)
    return keys


def _export_bibtex(records: list[dict], keys: list[str], warnings: list[str]) -> str:
    entries = []
    for record, key in zip(records, keys, strict=True):
        metadata = record["extra"]["bibliography"]
        kind = metadata.get("entry_type", "misc").lower()
        if not re.fullmatch(r"[a-z]+", kind) or kind in ("string", "preamble", "comment"):
            warnings.append("entry_type: unsafe or unsupported type replaced with misc")
            kind = "misc"
        literals = metadata.get("author_literals", [])
        fields = {"title": _bib_escape(record["title"])}
        if record["authors"]:
            # Protect corporate names AND literal names containing the word 'and'.
            fields["author"] = " and ".join(
                "{" + _bib_escape(a) + "}" if a in literals or re.search(r"\band\b", a, re.IGNORECASE)
                else _bib_escape(a) for a in record["authors"])
        for source, dest in (("year", "year"), ("doi", "doi"), ("venue", "journal"),
                             ("abstract", "abstract"), ("landing_url", "url")):
            if record.get(source) is not None and record.get(source) != "":
                if source == "venue" and kind not in ("article", "misc"):
                    dest = "booktitle"
                fields[dest] = _bib_escape(str(record[source]))
        if record["keywords"]:
            fields["keywords"] = _bib_escape("; ".join(record["keywords"]))
        for field in _META_FIELDS:
            if field not in ("entry_type", "citation_key") and metadata.get(field):
                dest = "number" if field == "issue" else field
                fields[dest] = _bib_escape(metadata[field])
        entries.append("@" + kind + "{" + key + ",\n" + ",\n".join(
            "  " + name + " = {" + value + "}" for name, value in fields.items()) + "\n}")
    return "\n\n".join(entries) + "\n"


def _export_ris(records: list[dict], keys: list[str], warnings: list[str]) -> str:
    entries = []
    mapping = {"volume": "VL", "issue": "IS", "publisher": "PB", "address": "CY",
               "issn": "SN", "isbn": "SN", "edition": "ET", "language": "LA", "note": "N1",
               "series": "T3", "number": "M1", "chapter": "SE", "date": "DA"}
    for record, key in zip(records, keys, strict=True):
        metadata = record["extra"]["bibliography"]
        kind = metadata.get("entry_type", "misc").lower()
        lines = ["TY  - " + _BIB_RIS_TYPE.get(kind, "GEN"), "ID  - " + key]

        def add(tag, value, destination=lines):
            if value is not None and value != "":
                destination.append(tag + "  - " + str(value))

        if kind != _TYPE_BIB.get(_BIB_RIS_TYPE.get(kind, "GEN"), "misc"):
            add("M3", kind)
        add("TI", record["title"])
        for author in record["authors"]:
            add("AU", author)
        for field, tag in (("year", "PY"), ("doi", "DO"), ("venue", "JO"),
                           ("abstract", "AB"), ("landing_url", "UR")):
            add(tag, record.get(field))
        for keyword in record["keywords"]:
            add("KW", keyword)
        for field, tag in mapping.items():
            add(tag, metadata.get(field))
        if metadata.get("pages"):
            pages = metadata["pages"]
            match = re.fullmatch(r"([^-–]+)-([^-–]+)", pages)
            add("SP", match[1] if match else pages)
            if match:
                add("EP", match[2])
        if metadata.get("booktitle") and metadata["booktitle"] != record.get("venue"):
            add("T2", metadata["booktitle"])
        if metadata.get("editor"):
            add("A2", metadata["editor"])
        omitted = {field for field in ("month",) if metadata.get(field)}
        if omitted:
            warnings.append("RIS: fields not representable in supported tags: " + ", ".join(sorted(omitted)))
        if metadata.get("author_literals"):
            warnings.append("RIS: corporate authors retained as full names; literal-name marker unavailable")
        lines.append("ER  - ")
        entries.append("\n".join(lines))
    return "\n\n".join(entries) + "\n"


def _csl_author(name: str, literals: list[str]) -> dict:
    # Only explicit comma notation supplies a trustworthy family/given split.
    # In particular do not guess the family/given boundary for Chinese names.
    if name in literals or re.search(r"[\u3400-\u9fff]", name) or "," not in name:
        return {"literal": name}
    parts = [part.strip() for part in name.split(",")]
    if len(parts) == 2 and all(parts):
        return {"family": parts[0], "given": parts[1]}
    return {"literal": name}


def _export_csl(records: list[dict], keys: list[str], warnings: list[str]) -> str:
    items = []
    mapping = {"volume": "volume", "issue": "issue", "pages": "page",
               "publisher": "publisher", "address": "publisher-place", "edition": "edition",
               "series": "collection-title", "number": "collection-number", "chapter": "chapter-number",
               "isbn": "ISBN", "issn": "ISSN", "language": "language", "note": "note"}
    for record, key in zip(records, keys, strict=True):
        metadata = record["extra"]["bibliography"]
        item = {"id": key, "type": _BIB_CSL_TYPE.get(metadata.get("entry_type", "misc").lower(), "document"), "title": record["title"]}
        if record["authors"]:
            item["author"] = [_csl_author(a, metadata.get("author_literals", [])) for a in record["authors"]]
        if record["year"] is not None:
            item["issued"] = {"date-parts": [[record["year"]]]}
        for source, dest in (("doi", "DOI"), ("landing_url", "URL"), ("venue", "container-title"), ("abstract", "abstract")):
            if record.get(source):
                item[dest] = record[source]
        if record["keywords"]:
            item["keyword"] = "; ".join(record["keywords"])
        for source, dest in mapping.items():
            if metadata.get(source):
                item[dest] = metadata[source]
        if metadata.get("booktitle"):
            item["container-title"] = metadata["booktitle"]
        if metadata.get("editor"):
            item["editor"] = [{"literal": metadata["editor"]}]
        if metadata.get("month") or metadata.get("date"):
            warnings.append("CSL-JSON: only a validated year is used for issued; month/date not interpreted")
        items.append(item)
    return json.dumps(items, ensure_ascii=False, indent=2) + "\n"


def export_bibliography(records: list[dict], format: str = "bibtex") -> dict:
    """Validate a shallow record projection and produce bounded citation text."""
    fmt = _format(format, ("bibtex", "ris", "csl-json"))
    if not isinstance(records, list) or not records:
        raise BibliographyError("records must be a nonempty list of flat dictionaries")
    if len(records) > MAX_RECORDS:
        raise BibliographyError("Too many bibliography records")
    warnings: list[str] = []
    valid = []
    for index, raw in enumerate(records, 1):
        try:
            valid.append(_record(raw, fmt, index, warnings))
        except BibliographyError as exc:
            if isinstance(exc, _InvalidUnicodeError) or "limit" in str(exc):
                raise
            warnings.append(f"record {index}: {exc}; record ignored")
    if not valid:
        raise BibliographyError("No valid bibliography records")
    keys = _citation_keys(valid)
    if fmt == "bibtex":
        content = _export_bibtex(valid, keys, warnings)
        media_type, extension = "application/x-bibtex", ".bib"
    elif fmt == "ris":
        content = _export_ris(valid, keys, warnings)
        media_type, extension = "application/x-research-info-systems", ".ris"
    else:
        content = _export_csl(valid, keys, warnings)
        media_type, extension = "application/vnd.citationstyles.csl+json", ".json"
    if _byte_size(content) > MAX_TEXT_BYTES:
        raise BibliographyError("Exported bibliography exceeds MAX_TEXT_BYTES")
    return {"format": fmt, "content": content, "media_type": media_type,
            "extension": extension, "warnings": warnings}
