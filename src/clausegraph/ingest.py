"""Parse markdown policy packs and build a persistent Relate `.rl` graph + vector index."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from clausegraph.db import DEFAULT_DB_PATH, open_writable_db
from clausegraph.llm_client import (
    call_chat_completion,
    call_vision_structured,
    call_vision_transcription,
    extract_json_block,
    get_disk_cache_json,
    resolve_llm_config,
    set_disk_cache_json,
)

_PDF_PAGES_CACHE: dict[str, list[tuple[int, str]]] = {}
_LLM_FALLBACK_CACHE: dict[str, list[dict[str, object]]] = {}

DEFAULT_PACKS_DIR = Path(__file__).resolve().parents[2] / "data" / "sample_packs"
CUSTOM_PACKS_DIR = Path(__file__).resolve().parents[2] / "data" / "custom_packs"
EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"
MAX_PDF_PAGES = 25

_DOC_HEADER_RE = re.compile(r"^#\s+(.+?)\s*$")
_META_LINE_RE = re.compile(r"^-\s+\*\*(.+?):\*\*\s+(.+?)\s*$")
_SECTION_RE = re.compile(r"^##\s+(?!Clause\b)(.+?)\s*$", re.IGNORECASE)
_CLAUSE_RE = re.compile(
    r"^#{2,3}\s+(?:\[([A-Za-z0-9_.-]+)\]\s+(.+?)|Clause\s+([A-Za-z0-9_.-]+)\s*[:\-—]\s*(.+?)|([A-Z]{2,10}-[A-Za-z0-9_.-]+)\s*[:\-—]\s*(.+?))\s*$",
    re.IGNORECASE,
)
_OVERRIDE_ITEM_RE = re.compile(r"^([A-Za-z0-9_.-]+)(?:\s*\((.+)\))?$")
_INLINE_OVERRIDE_RE = re.compile(r"\b(?:overrides|supersedes)\b[:\s]+([^\n;]+)", re.IGNORECASE)
_CLAUSE_ID_TOKEN_RE = re.compile(r"^[A-Z]{2,10}-[A-Za-z0-9.]+$|^\d+(?:\.\d+)+$", re.IGNORECASE)
_INLINE_APPLIES_RE = re.compile(r"\bapplies\s+to\s+([A-Za-z0-9_,\s-]+?)(?:\.|;|\n|$)", re.IGNORECASE)
_INLINE_REQUIRES_RE = re.compile(r"\brequires?\s+([A-Za-z0-9_,\s-]+?)(?:\.|;|\n|$)", re.IGNORECASE)
_INLINE_UNLESS_RE = re.compile(r"\bunless\s+([A-Za-z0-9_,\s-]+?)(?:\.|;|\n|$)", re.IGNORECASE)


@dataclass
class OverrideSpec:
    target_id: str
    reason: str = ""


@dataclass
class ClauseSpec:
    id: str
    title: str
    text: str
    section: str
    file_name: str
    start_line: int
    end_line: int
    effect: str = "REQUIRE"
    priority: int = 50
    actors: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    when: list[str] = field(default_factory=list)
    unless: list[str] = field(default_factory=list)
    exempts: list[str] = field(default_factory=list)
    overrides: list[OverrideSpec] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)

    @property
    def line_ref(self) -> str:
        return f"L{self.start_line}-L{self.end_line}"


@dataclass
class DocumentSpec:
    id: str
    title: str
    domain: str
    version: str
    effective_date: str
    file_name: str
    clauses: list[ClauseSpec] = field(default_factory=list)


def _split_csv(value: str) -> list[str]:
    return [item.strip().strip("`") for item in value.split(",") if item.strip()]


def _parse_overrides(value: str) -> list[OverrideSpec]:
    specs: list[OverrideSpec] = []
    # Support single override with parenthetical reason or comma-separated IDs.
    match = _OVERRIDE_ITEM_RE.match(value.strip())
    if match and "(" in value:
        specs.append(OverrideSpec(target_id=match.group(1), reason=(match.group(2) or "").strip()))
        return specs
    for item in _split_csv(value):
        m = _OVERRIDE_ITEM_RE.match(item)
        if m:
            specs.append(OverrideSpec(target_id=m.group(1), reason=(m.group(2) or "").strip()))
    return specs


def parse_policy_markdown(path: Path) -> DocumentSpec:
    """Parse one markdown policy file into a DocumentSpec with exact line ranges."""
    lines = path.read_text(encoding="utf-8").splitlines()
    title = path.stem
    doc_meta: dict[str, str] = {}
    current_section = "General"
    clauses: list[ClauseSpec] = []

    current_clause: ClauseSpec | None = None
    prose_lines: list[str] = []

    def finalize_clause(end_line_num: int) -> None:
        nonlocal current_clause, prose_lines
        if current_clause is None:
            return
        current_clause.text = " ".join(part.strip() for part in prose_lines if part.strip())
        current_clause.end_line = end_line_num
        clauses.append(current_clause)
        current_clause = None
        prose_lines = []

    for idx, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if idx == 1 or (title == path.stem and _DOC_HEADER_RE.match(line)):
            header_match = _DOC_HEADER_RE.match(line)
            if header_match:
                title = header_match.group(1).strip()
                continue

        section_match = _SECTION_RE.match(line)
        if section_match:
            finalize_clause(idx - 1)
            current_section = section_match.group(1).strip()
            continue

        clause_match = _CLAUSE_RE.match(line)
        if clause_match:
            finalize_clause(idx - 1)
            cid = (clause_match.group(1) or clause_match.group(3) or clause_match.group(5) or "").strip()
            ctitle = (clause_match.group(2) or clause_match.group(4) or clause_match.group(6) or "").strip()
            current_clause = ClauseSpec(
                id=cid,
                title=ctitle,
                text="",
                section=current_section,
                file_name=path.name,
                start_line=idx,
                end_line=idx,
            )
            continue

        meta_match = _META_LINE_RE.match(line)
        if meta_match:
            key = meta_match.group(1).strip().lower()
            val = meta_match.group(2).strip().strip("`")
            if current_clause is None:
                doc_meta[key] = val
            else:
                if key == "effect":
                    current_clause.effect = val.upper()
                elif key == "priority":
                    current_clause.priority = int(val)
                elif key == "actors":
                    current_clause.actors = _split_csv(val)
                elif key == "actions":
                    current_clause.actions = _split_csv(val)
                elif key == "requires":
                    current_clause.requires = _split_csv(val)
                elif key == "when":
                    current_clause.when = _split_csv(val)
                elif key == "unless":
                    current_clause.unless = _split_csv(val)
                elif key == "exempts":
                    current_clause.exempts = _split_csv(val)
                elif key == "overrides":
                    current_clause.overrides = _parse_overrides(val)
                elif key == "controls":
                    current_clause.controls = _split_csv(val)
            continue

        if current_clause is not None and line:
            prose_lines.append(line)

    finalize_clause(len(lines))

    return DocumentSpec(
        id=doc_meta.get("document id", f"DOC-{path.stem.upper()}"),
        title=title,
        domain=doc_meta.get("domain", "General"),
        version=doc_meta.get("version", "1.0"),
        effective_date=doc_meta.get("effective date", "2026-01-01"),
        file_name=path.name,
        clauses=clauses,
    )


def parse_policy_json(raw_text: str, file_name: str = "custom.json") -> DocumentSpec:
    """Parse a JSON policy pack into a DocumentSpec."""
    payload = json.loads(raw_text)
    doc_id = str(payload.get("id") or f"DOC-{Path(file_name).stem.upper()}")
    title = str(payload.get("title") or Path(file_name).stem)
    clauses: list[ClauseSpec] = []
    for idx, item in enumerate(payload.get("clauses", []), start=1):
        ov_specs: list[OverrideSpec] = []
        for ov in item.get("overrides", []):
            if isinstance(ov, dict):
                ov_specs.append(OverrideSpec(target_id=str(ov["target"]), reason=str(ov.get("reason", ""))))
            else:
                ov_specs.append(OverrideSpec(target_id=str(ov)))
        clauses.append(
            ClauseSpec(
                id=str(item["id"]),
                title=str(item.get("title", item["id"])),
                text=str(item.get("text", "")),
                section=str(item.get("section", "General")),
                file_name=file_name,
                start_line=int(item.get("line_start", idx)),
                end_line=int(item.get("line_end", idx)),
                effect=str(item.get("effect", "REQUIRE")).upper(),
                priority=int(item.get("priority", 50)),
                actors=[str(x) for x in item.get("actors", [])],
                actions=[str(x) for x in item.get("actions", [])],
                requires=[str(x) for x in item.get("requires", [])],
                when=[str(x) for x in item.get("when", [])],
                unless=[str(x) for x in item.get("unless", [])],
                exempts=[str(x) for x in item.get("exempts", [])],
                overrides=ov_specs,
                controls=[str(x) for x in item.get("controls", [])],
            )
        )
    return DocumentSpec(
        id=doc_id,
        title=title,
        domain=str(payload.get("domain", "Custom")),
        version=str(payload.get("version", "1.0")),
        effective_date=str(payload.get("effective_date", "2026-12-09")),
        file_name=file_name,
        clauses=clauses,
    )


def _extract_pdf_pages(
    raw_bytes: bytes,
    file_name: str = "uploaded.pdf",
    max_pages: int | None = None,
    allow_llm: bool = True,
) -> list[tuple[int, str]]:
    """Extract layout-ordered text blocks per PDF page via PyMuPDF, with SHA-256 cache & OCR fallback."""
    page_limit = max_pages if max_pages is not None else int(os.getenv("CLAUSEGRAPH_MAX_PDF_PAGES", str(MAX_PDF_PAGES)))
    pdf_key = f"{hashlib.sha256(raw_bytes).hexdigest()}_p{page_limit}{'' if allow_llm else '_off'}"
    if pdf_key in _PDF_PAGES_CACHE:
        return list(_PDF_PAGES_CACHE[pdf_key])
    disk_pages = get_disk_cache_json("pdf", pdf_key)
    if isinstance(disk_pages, list) and disk_pages:
        restored = [(int(p[0]), str(p[1])) for p in disk_pages]
        _PDF_PAGES_CACHE[pdf_key] = restored
        return list(restored)

    try:
        import pymupdf

        pages: list[tuple[int, str]] = []
        with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
            if page_limit > 0 and len(doc) > page_limit:
                raise ValueError(f"PDF has {len(doc)} pages (max allowed: {page_limit} pages).")
            for idx, page in enumerate(doc, start=1):
                blocks = [
                    b for b in page.get_text("blocks")
                    if len(b) >= 7 and b[6] == 0 and str(b[4] or "").strip()
                ]
                blocks.sort(key=lambda b: (round(float(b[1]) / 12.0), float(b[0])))
                txt = "\n\n".join(" ".join(str(b[4]).splitlines()).strip() for b in blocks if str(b[4]).strip())
                if len(txt.strip()) < 25:
                    # Scanned image-only PDF page: offline RapidOCR during prescan, Vision LLM during compile
                    try:
                        pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
                        png_bytes = pix.tobytes("png")
                        if allow_llm:
                            txt = call_vision_transcription(png_bytes, f"{Path(file_name).stem}_p{idx}.png")
                        else:
                            from clausegraph.llm_client import _extract_text_rapidocr, _extract_text_windows_ocr

                            txt = _extract_text_rapidocr(png_bytes) or _extract_text_windows_ocr(png_bytes)
                    except Exception:
                        txt = txt.strip()
                if txt and txt.strip():
                    pages.append((idx, txt.strip()))
        if pages:
            _PDF_PAGES_CACHE[pdf_key] = pages
            set_disk_cache_json("pdf", pdf_key, [[p[0], p[1]] for p in pages])
            return list(pages)
    except ValueError:
        raise
    except Exception:
        pass

    import io
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    if page_limit > 0 and len(reader.pages) > page_limit:
        raise ValueError(f"PDF has {len(reader.pages)} pages (max allowed: {page_limit} pages).")
    pages = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append((idx, txt))
    if pages:
        _PDF_PAGES_CACHE[pdf_key] = pages
        set_disk_cache_json("pdf", pdf_key, [[p[0], p[1]] for p in pages])
    return pages


_CODE_BULLET_RE = re.compile(
    r"^\s*(?:[o•\-*]\s+)?([A-Z]{2,6}\.[A-Z]{2,6}-\d{2}|[A-Z]{2,10}-\d+(?:\.\d+)?)\s*[:\-—]\s*(.+)$"
)
_NOISE_LINE_RE = re.compile(
    r"^(?:(?:fig(?:ure)?\.?\s*\d+|table\s+\d+|appendix\s+[a-z0-9]+|this publication is available|"
    r"national institute of standards|acknowledgments?|references?|table of contents)\b|https?://|(?:[ivxlcdm]+|\d{1,3})$)",
    re.IGNORECASE,
)
_TOC_DOTS_RE = re.compile(r"\.{4,}\s*\d*\s*$")
_MODAL_VERB_RE = re.compile(
    r"\b(?:shall(?:\s+not)?|must(?:\s+not)?|will\s+not|won't|should(?:\s+not)?|may(?:\s+not)?|"
    r"cannot|can't|grants?|prohibit(?:ed)?|forbid(?:den)?|ban(?:ned)?|allow(?:ed)?|"
    r"deny|denied|unauthorized|disallowed|require[sd]?|enforce[sd]?|protect(?:ed)?|encrypt(?:ed)?|restrict(?:ed)?|"
    r"audit(?:ed)?|monitor(?:ed)?|authorized|established|integrated|performed)\b",
    re.IGNORECASE,
)
_EXPLICIT_DENY_RE = re.compile(
    r"\b(?:deny|denied|prohibit(?:ed)?|forbid(?:den)?|ban(?:ned)?|"
    r"unauthorized|not\s+authorized|disallowed|barred\s+from|"
    r"shall\s+not|will\s+not|must\s+not|may\s+not|should\s+not|cannot|can't|won't|shan't|"
    r"not\s+permitted|not\s+allowed|agrees?\s+not\s+to|no\s+right\s+to|restricted\s+from|"
    r"no\s+(?:user|contractor|party|employee|person)\s+(?:may|shall|can)|"
    r"under\s+no\s+circumstances|never)\b",
    re.IGNORECASE,
)
_EXPLICIT_ALLOW_RE = re.compile(
    r"\b(?:allow(?:ed)?|permit(?:ted)?|entitled|hereby\s+grants?|grants?|"
    r"authorized\s+to|"
    r"may\s+(?:access|export|use|share|transfer|engage|run|send|process|store|maintain|retain|connect|install|copy|deploy|execute|modify))\b",
    re.IGNORECASE,
)
_STRUCTURED_DIRECTIVE_RE = re.compile(
    r"\b(?:ALLOW|DENY|REQUIRE)\s+([A-Z][A-Za-z0-9_]+)\s+([A-Z][A-Za-z0-9_]+)\b"
)


def _clean_document_noise(raw_text: str) -> str:
    """Strip PDF running headers/footers, TOC lines, page numbers, and figure captions."""
    raw_lines = raw_text.splitlines()
    freq: dict[str, int] = {}
    for ln in raw_lines:
        norm = " ".join(ln.split())
        if 4 <= len(norm) <= 120:
            freq[norm] = freq.get(norm, 0) + 1

    cleaned: list[str] = []
    for ln in raw_lines:
        s = ln.strip()
        if not s:
            cleaned.append("")
            continue
        norm = " ".join(s.split())
        if freq.get(norm, 0) >= 3:
            continue
        if _TOC_DOTS_RE.search(s) or _NOISE_LINE_RE.match(s):
            continue
        cleaned.append(s)
    return "\n".join(cleaned)


def _extract_structured_code_blocks(cleaned_text: str) -> list[tuple[str, str]]:
    """Extract structured framework/standard rules like `GV.SC-05: ...` with wrapped continuations."""
    entries: list[tuple[str, str]] = []
    current_code: str | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal current_code, buf
        if current_code and buf:
            entries.append((current_code, " ".join(buf).strip()))
        current_code = None
        buf = []

    for ln in cleaned_text.splitlines():
        s = ln.strip()
        if not s:
            flush()
            continue
        m = _CODE_BULLET_RE.match(s)
        if m:
            flush()
            current_code = m.group(1).strip()
            buf = [m.group(2).strip()]
        elif current_code:
            # Stop if another bullet/heading begins
            if re.match(r"^(?:[o•\-*]\s+[A-Z]|#{1,3}\s+|\d+\.\s+[A-Z])", s):
                flush()
            else:
                buf.append(s)
    flush()
    return entries


_ALL_CAPS_HEADING_RE = re.compile(r"^[A-Z0-9][A-Z0-9\s,&/\-.:()§]{2,72}$")
_NUMBERED_HEADING_RE = re.compile(
    r"^(?:Section|Article|Part|§)?\s*\d+(?:\.\d+)*[.:)]?\s+[A-Z][A-Za-z0-9\s,&/\-()]{2,60}$"
)
_INLINE_SECTION_PREFIX_RE = re.compile(
    r"^\s*((?:Section|Article|Part|§)?\s*\d+(?:\.\d+)*\.?\s+[A-Z][A-Za-z0-9,&/\-\s]{1,42}?)"
    r"(?::\s+|\.\s+|\s+[-—]\s+)(.+)$"
)
_INLINE_ALLCAPS_SEC_RE = re.compile(
    r"^\s*([A-Z][A-Z0-9\s,&/\-]{3,40}?)(?::\s+|\.\s+|\s+[-—]\s+)(.+)$"
)
_NOSPACE_BANNER_RE = re.compile(r"^[A-Z0-9_-]{14,}$")
_KNOWN_MERGED_HEADERS = {
    "CONFIDENTIALINFORMATION": "CONFIDENTIAL INFORMATION",
    "RETURNOFMATERIAL": "RETURN OF MATERIAL",
    "GRANTEDRIGHTS": "GRANTED RIGHTS",
    "GRANTOFLICENSE": "GRANT OF LICENSE",
    "DATAPRIVACY": "DATA PRIVACY",
    "ACCESSCONTROL": "ACCESS CONTROL",
}
_STOP_ENTITY_WORDS = {
    "the", "a", "an", "any", "all", "such", "each", "every", "this", "that", "other",
    "to", "of", "for", "with", "without", "or", "and", "in", "on", "by", "from", "into",
}
_MODAL_ACTOR_ACTION_RE = re.compile(
    r"(?:^|[.;:\n]\s*)(?:(?:upon|during|before|after)\s+[^,]{3,40},\s*)?"
    r"((?:the\s+)?[A-Za-z][A-Za-z0-9_-]{1,30}(?:\s+(?!shall\b|will\b|must\b|may\b|should\b|agrees?\b|is\b|are\b)[A-Za-z0-9_-]{2,24}){0,2})\s+"
    r"(?:shall\s+not|will\s+not|must\s+not|may\s+not|should\s+not|cannot|can't|won't|"
    r"agrees?\s+not\s+to|is\s+prohibited\s+from|are\s+prohibited\s+from|"
    r"shall|must|may|should|agrees?\s+to|hereby\s+grants?|grants?)\s+"
    r"(?!not\b)([a-zA-Z][a-zA-Z0-9_-]{2,20}(?:\s+[a-zA-Z0-9_-]{2,24}){0,4})",
    re.IGNORECASE,
)


def _to_pascal_identifier(phrase: str, max_words: int = 3) -> str:
    words = [re.sub(r"[^A-Za-z0-9]", "", w) for w in phrase.split()]
    kept = [w for w in words if w and w.lower() not in _STOP_ENTITY_WORDS][:max_words]
    if not kept:
        return ""
    return "".join(w[0].upper() + w[1:] for w in kept)


def _normalize_actor_identifier(actor: str) -> str:
    if len(actor) > 4 and actor.endswith("s") and not actor.endswith(("ss", "us", "is", "as")):
        return actor[:-1]
    return actor


def _infer_modal_actor_action(text: str) -> tuple[str | None, str | None]:
    """Infer domain-specific (Actor, Action) from deontic modal phrasing instead of generic defaults."""
    m = _MODAL_ACTOR_ACTION_RE.search(text)
    if not m:
        return None, None
    raw_actor, raw_action = m.group(1).strip(), m.group(2).strip()
    raw_action = re.split(r"\b(?:unless|except|without|within|before|after|under|subject|provided)\b", raw_action, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    actor = _normalize_actor_identifier(_to_pascal_identifier(raw_actor, max_words=3))
    action = _to_pascal_identifier(raw_action, max_words=3)
    if len(actor) < 3 or len(action) < 4:
        return None, None
    return actor, action


def _is_section_heading(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 85:
        return False
    if re.match(r"^#{1,4}\s+\S+", s):
        return True
    if _STRUCTURED_DIRECTIVE_RE.search(s) or _CODE_BULLET_RE.match(s):
        return False
    if _NUMBERED_HEADING_RE.match(s) and not s.endswith((".", ";")) and not re.search(r"\b(?:shall|will|must|may|cannot|prohibited|forbidden)\b", s, re.I):
        return True
    if _MODAL_VERB_RE.search(s):
        return False
    if s.endswith((".", ";")) and not _ALL_CAPS_HEADING_RE.match(s):
        return False
    alpha_chars = [ch for ch in s if ch.isalpha()]
    if len(alpha_chars) >= 3 and _ALL_CAPS_HEADING_RE.match(s) and sum(ch.isupper() for ch in alpha_chars) / len(alpha_chars) >= 0.85:
        return True
    return False


def _clean_section_label(raw_sec: str, default_section: str) -> str:
    sec = raw_sec.lstrip("#").strip(" :-")
    if not sec or _NOSPACE_BANNER_RE.match(sec):
        return default_section
    # Reject garbled OCR tokens (20+ unbroken chars without spaces or punctuation)
    if any(len(tok) >= 20 for tok in sec.split()):
        return default_section
    return sec[:48].rstrip()


def _segment_sections_and_paragraphs(cleaned_text: str, default_section: str = "Imported Text") -> list[tuple[str, str, int, int]]:
    """Group consecutive non-heading lines under active section headings with exact 1-based line ranges."""
    raw_lines = cleaned_text.splitlines()
    active_section = default_section
    segments: list[tuple[str, str, int, int]] = []
    buf: list[str] = []
    buf_start: int | None = None
    buf_end: int | None = None

    def flush() -> None:
        nonlocal buf, buf_start, buf_end
        if buf and buf_start is not None and buf_end is not None:
            segments.append((active_section, " ".join(buf).strip(), buf_start, buf_end))
        buf = []
        buf_start = None
        buf_end = None

    for line_no, raw_ln in enumerate(raw_lines, start=1):
        s = raw_ln.strip()
        if not s:
            flush()
            continue
        merged_key = re.sub(r"[^A-Z0-9]", "", s.upper())
        if merged_key in _KNOWN_MERGED_HEADERS:
            flush()
            active_section = _KNOWN_MERGED_HEADERS[merged_key]
            continue
        if _NOSPACE_BANNER_RE.match(s):
            # Ignore unbroken all-caps document banners like SOFTWARELICENSEAGREEMENT
            flush()
            continue
        if _is_section_heading(s):
            flush()
            active_section = _clean_section_label(s, default_section)
            continue
        inline_m = _INLINE_SECTION_PREFIX_RE.match(s) or _INLINE_ALLCAPS_SEC_RE.match(s)
        if inline_m and len(inline_m.group(2).strip()) >= 15 and not _MODAL_VERB_RE.search(inline_m.group(1)):
            flush()
            active_section = _clean_section_label(inline_m.group(1), active_section)
            buf_start = line_no
            buf_end = line_no
            buf.append(inline_m.group(2).strip())
            continue
        if buf_start is None:
            buf_start = line_no
        buf_end = line_no
        buf.append(s)
    flush()
    return segments


_GENERIC_FILE_PREFIX_RE = re.compile(
    r"^(?:IMAGES?|IMG|SCAN|PHOTO|PIC|DOC|DOCUMENT|FILE|UPLOAD|PAGE|SCREENSHOT|UNTITLED)(?:[-_\s]*\d+)?$",
    re.IGNORECASE,
)


_WITHOUT_CONSENT_RE = re.compile(
    r"\b(?:without|absent|unless)\s+(?:first\s+)?(?:obtaining\s+)?(?:the\s+)?(?:prior\s+)?(?:express\s+)?(?:written\s+)?(?:consent|permission|authorization)\b",
    re.IGNORECASE,
)


def _attach_consent_exception(text: str, effect: str, unless: list[str], requires: list[str]) -> None:
    """Attach ObtainingConsent as an UNLESS exception when a DENY clause carves out consent."""
    if effect != "DENY" or unless:
        return
    if _WITHOUT_CONSENT_RE.search(text):
        if "WrittenCISOApproval" not in requires and "ObtainingConsent" not in unless:
            unless.append("ObtainingConsent")
        elif "obtaining" in text.lower() and "ObtainingConsent" not in unless:
            unless.append("ObtainingConsent")


def _derive_clause_prefix(stem: str, sec_name: str, body_text: str) -> str:
    """Avoid generic IMAGES-1 IDs by deriving a domain/heading prefix for generic filenames."""
    clean_stem = re.sub(r"[^A-Za-z0-9]", "", stem).upper()
    if clean_stem and not _GENERIC_FILE_PREFIX_RE.match(stem):
        return clean_stem[:6]
    combined = f"{sec_name} {body_text[:120]}".lower()
    if any(k in combined for k in ("privacy", "personal data", "pii", "gdpr", "data protection")):
        return "PRIV"
    if any(k in combined for k in ("access control", "unauthorized", "password", "mfa", "security", "encrypt")):
        return "SEC"
    if any(k in combined for k in ("license", "sublicense", "software", "licensor", "grant")):
        return "LIC"
    if any(k in combined for k in ("confidential", "non-disclosure", "nda", "proprietary")):
        return "NDA"
    if any(k in combined for k in ("liability", "indemnif", "warranty", "sla", "vendor")):
        return "SLA"
    if sec_name and not sec_name.startswith("Page ") and sec_name not in ("Imported Text", "Framework Control"):
        words = [re.sub(r"[^A-Za-z]", "", w).upper() for w in sec_name.split() if re.sub(r"[^A-Za-z]", "", w)]
        if len(words) >= 2:
            return "".join(w[0] for w in words[:4])[:4] or "POL"
        if words:
            return words[0][:4]
    return "POL"


def parse_freeform_document(
    raw_text: str,
    file_name: str = "uploaded_doc.txt",
    page_num: int | None = None,
) -> DocumentSpec:
    """Extract actionable policy rules from Markdown, TXT, PDF, or framework documents without noise."""
    stem = re.sub(r"[^A-Za-z0-9]+", "-", Path(file_name).stem).strip("-").upper() or "DOC"
    doc_id = f"DOC-{stem[:16]}"
    cleaned_text = _clean_document_noise(raw_text)

    actor_kw = {
        "Contractor": (r"\bcontractors?\b", r"\bfreelancers?\b", r"\bexternal (?:party|staff|developer|personnel)\b"),
        "Vendor": (r"\bvendors?\b", r"\bsuppliers?\b", r"\bthird[- ]part(?:y|ies)\b", r"\bservice providers?\b"),
        "FullTimeEmployee": (r"\bemployees?\b", r"\bstaff\b", r"\bpersonnel\b", r"\bworkforce\b", r"\bfulltimeemployee\b"),
        "Subprocessor": (r"\bsubprocessors?\b", r"\bsub-processors?\b", r"\bdownstream\b"),
        "EngineeringLead": (r"\bengineeringlead\b", r"\bengineering leads?\b"),
        "SecurityAuditor": (r"\bsecurityauditor\b", r"\bauditors?\b"),
        "Customer": (r"\bcustomers?\b", r"\bclients?\b", r"\bindividuals?\b"),
        "Organization": (r"\borganizations?\b", r"\borganizational\b", r"\benterprise\b"),
    }
    action_kw = {
        "ExportCustomerPII": (r"\bexportcustomerpii\b", r"\bexport(?:ing)?\b", r"\bpii\b", r"\bpersonal data\b", r"\bprivacy risks?\b"),
        "AccessProdDB": (r"\baccessproddb\b", r"\bdatabases?\b", r"\bcredentials?\b", r"\bprod(?:uction)? db\b", r"\bauthentication\b"),
        "ShareTelemetryLogs": (r"\bsharetelemetrylogs\b", r"\btelemetry\b", r"\bshare\s+logs?\b"),
        "SubcontractProcessing": (r"\bsubcontractprocessing\b", r"\bsubcontract(?:ing)?\b", r"\bsupply chains?\b"),
        "UseExternalLLM": (r"\buseexternalllm\b", r"\bexternal llm\b", r"\bgenerative ai\b", r"\bllm\b"),
        "DeployUnencrypted": (r"\bdeployunencrypted\b", r"\bunencrypted\b", r"\bencrypt(?:ion|ed)?\b"),
        "BypassMFA": (r"\bbypassmfa\b", r"\bbypass mfa\b", r"\bmfa\b", r"\bmulti-factor\b"),
        "RespondToIncidents": (r"\bincident planning\b", r"\bincident response\b", r"\brecovery activities\b"),
        "ManageCyberRisk": (r"\bcybersecurity risks?\b", r"\brisk management\b", r"\bassessment\b"),
    }
    cond_kw = {
        "WrittenCISOApproval": (r"\bwrittencisoapproval\b", r"\bciso\b", r"\bwritten approval\b", r"\bwritten consent\b"),
        "ManagerApproval": (r"\bmanagerapproval\b", r"\bmanager approval\b"),
        "DPAExecuted": (r"\bdpaexecuted\b", r"\bdpa\b", r"\bdata processing agreement\b", r"\bcontracts?\b"),
        "AnonymizedDataOnly": (r"\banonymizeddataonly\b", r"\banonymiz\w*\b", r"\bredact\w*\b", r"\bmasked\b"),
        "SOC2TypeIIValid": (r"\bsoc2typeiivalid\b", r"\bsoc ?2\b", r"\bdue diligence\b"),
        "RegionIsEU": (r"\bregioniseu\b", r"\beuropean\b", r"\bgdpr\b", r"\beea\b"),
        "EmergencyIncidentDeclared": (r"\bemergencyincidentdeclared\b", r"\bemergency\b", r"\boutage\b"),
        "ZeroTrustVPN": (r"\bzerotrustvpn\b", r"\bvpn\b"),
    }

    has_md_clauses = bool(re.search(r"^#{2,3}\s+", raw_text, re.M))
    code_entries = _extract_structured_code_blocks(cleaned_text) if not has_md_clauses else []

    # Tuples: (preset_id, preset_title, section_name, body, idx, line_start, line_end)
    candidate_items: list[tuple[str | None, str | None, str, str, int, int, int]] = []
    if has_md_clauses:
        blocks = [b.strip() for b in re.split(r"(?=^#{2,3}\s+)", raw_text, flags=re.M) if len(b.strip()) > 15]
        blocks = [b for b in blocks if not (b.startswith("# ") and "\n##" not in b and len(b.splitlines()) <= 2)]
        cur_line = 1
        for idx, b in enumerate(blocks[:25], start=1):
            lc = max(1, len(b.splitlines()))
            candidate_items.append((None, None, f"Page {page_num}" if page_num else "Imported Text", b, idx, cur_line, cur_line + lc - 1))
            cur_line += lc + 1
    elif len(code_entries) >= 3:
        line_map: dict[str, tuple[int, int]] = {}
        raw_lines = cleaned_text.splitlines()
        for code, _ in code_entries:
            for ln_no, ln_txt in enumerate(raw_lines, start=1):
                if ln_txt.strip().startswith(code) or re.match(rf"^[o•\-*\s]*{re.escape(code)}\b", ln_txt.strip()):
                    line_map[code] = (ln_no, ln_no)
                    break

        scored: list[tuple[int, int, str, str]] = []
        for idx, (code, body) in enumerate(code_entries, start=1):
            low = body.lower()
            a_hits = sum(1 for pats in actor_kw.values() if any(re.search(p, low) for p in pats))
            act_hits = sum(1 for pats in action_kw.values() if any(re.search(p, low) for p in pats))
            c_hits = sum(1 for pats in cond_kw.values() if any(re.search(p, low) for p in pats))
            score = a_hits * 4 + act_hits * 4 + c_hits * 2 + (1 if _MODAL_VERB_RE.search(low) else 0)
            scored.append((score, idx, code, body))
        scored.sort(key=lambda t: (-t[0], t[1]))
        chosen = sorted(scored[:18], key=lambda t: t[1])
        for _, idx, code, body in chosen:
            ls, le = line_map.get(code, (idx, idx))
            candidate_items.append((code, code, f"Page {page_num}" if page_num else "Framework Control", body, idx, ls, le))
    else:
        default_sec = f"Page {page_num}" if page_num else "Imported Text"
        segmented = _segment_sections_and_paragraphs(cleaned_text, default_section=default_sec)
        filtered_segs: list[tuple[str, str, int, int]] = []
        for sec, blk, ls, le in segmented:
            flat = " ".join(blk.split())
            if _NOISE_LINE_RE.match(flat) or _TOC_DOTS_RE.search(flat):
                continue
            has_directive = bool(_STRUCTURED_DIRECTIVE_RE.search(flat) or _EXPLICIT_DENY_RE.search(flat) or _EXPLICIT_ALLOW_RE.search(flat))
            if len(flat) < 35 and not has_directive:
                continue
            if not _MODAL_VERB_RE.search(flat) and not has_directive:
                continue
            filtered_segs.append((sec, flat, ls, le))
        # Fallback if a valid short directive was tested directly
        if not filtered_segs and segmented:
            for sec, blk, ls, le in segmented[:5]:
                flat = " ".join(blk.split())
                if not _NOISE_LINE_RE.match(flat) and (_MODAL_VERB_RE.search(flat) or _STRUCTURED_DIRECTIVE_RE.search(flat) or len(flat) >= 20):
                    filtered_segs.append((sec, flat, ls, le))
        for idx, (sec, blk, ls, le) in enumerate(filtered_segs[:18], start=1):
            candidate_items.append((None, None, sec, blk, idx, ls, le))

    clauses: list[ClauseSpec] = []
    for preset_id, preset_title, sec_name, block, idx, line_start, line_end in candidate_items:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        first_line = lines[0] if lines else f"Clause {idx}"
        body_text = " ".join(lines[1:] if (not preset_id and first_line.startswith("#") and len(lines) > 1) else lines)
        low = block.lower()
        body_low = body_text.lower()

        if preset_id:
            cid = preset_id
            heading = f"{preset_title}: {' '.join(body_text.split()[:7])}…"
        else:
            heading_match = _CLAUSE_RE.match(first_line)
            if heading_match:
                cid = (heading_match.group(1) or heading_match.group(3) or heading_match.group(5) or f"{_derive_clause_prefix(stem, sec_name, body_text)}-{idx}").strip()
                heading = (heading_match.group(2) or heading_match.group(4) or heading_match.group(6) or cid).strip()
            else:
                cid = f"{_derive_clause_prefix(stem, sec_name, body_text)}-{idx}"
                heading = (
                    sec_name
                    if sec_name not in ("Imported Text", "Framework Control") and not sec_name.startswith("Page ")
                    else (first_line[:64].strip("# ").strip() or f"Clause {idx}")
                )

        if _EXPLICIT_DENY_RE.search(body_low):
            effect = "DENY"
        elif _EXPLICIT_ALLOW_RE.search(body_low):
            effect = "ALLOW"
        else:
            effect = "REQUIRE"

        actors = [k for k, pats in actor_kw.items() if any(re.search(p, body_low) for p in pats)]
        for m_dir in _STRUCTURED_DIRECTIVE_RE.finditer(body_text):
            if m_dir.group(1) not in actors:
                actors.append(m_dir.group(1))
        for am in _INLINE_APPLIES_RE.findall(body_text):
            for tok in _split_csv(am):
                if tok and tok not in actors:
                    actors.append(tok)

        actions = [k for k, pats in action_kw.items() if any(re.search(p, body_low) for p in pats)]
        for m_dir in _STRUCTURED_DIRECTIVE_RE.finditer(body_text):
            if m_dir.group(2) not in actions:
                actions.append(m_dir.group(2))

        inferred_actor, inferred_action = _infer_modal_actor_action(body_text)
        # If an explicit grammatical party sits before the modal verb (e.g. "Receiving Party shall not..."),
        # match known actor roles on that subject first instead of matching object phrases like "third party".
        if inferred_actor:
            subj_low = re.sub(r"([a-z])([A-Z])", r"\1 \2", inferred_actor).lower()
            subj_actors = [k for k, pats in actor_kw.items() if any(re.search(p, subj_low) for p in pats)]
            if subj_actors:
                actors = list(dict.fromkeys(subj_actors + actors))
            elif inferred_actor.endswith(("Party", "Controller", "Processor", "Recipient", "Discloser")):
                actors = [inferred_actor]
        if not actors and inferred_actor:
            actors = [inferred_actor]
        if not actions and inferred_action:
            actions = [inferred_action]
        elif actors and not actions:
            actions = ["ComplyWithRule"] if any(w in body_low for w in ("govern", "security", "policy", "confidential", "return")) else []
        elif actions and not actors:
            actors = ["Organization"]

        requires = [k for k, pats in cond_kw.items() if any(re.search(p, body_low) for p in pats)]
        for rm in _INLINE_REQUIRES_RE.findall(body_text):
            for tok in _split_csv(rm):
                tok = tok.rstrip(".")
                if tok and re.match(r"^[A-Z][A-Za-z0-9_]+$", tok) and tok not in requires:
                    requires.append(tok)

        unless: list[str] = []
        for um in _INLINE_UNLESS_RE.findall(body_text):
            um_low = um.lower()
            if "otherwise noted" in um_low or "specifically noted" in um_low or "expressly" in um_low:
                continue
            for ck, pats in cond_kw.items():
                if any(re.search(p, um_low) for p in pats) and ck not in unless:
                    unless.append(ck)
            for tok in _split_csv(um):
                tok = tok.rstrip(".")
                if tok and re.match(r"^[A-Z][A-Za-z0-9_]+$", tok) and tok not in unless:
                    unless.append(tok)
        _attach_consent_exception(body_text, effect, unless, requires)

        ov_targets: list[str] = []
        for ov_group in _INLINE_OVERRIDE_RE.findall(body_text):
            ov_chunk = re.split(r"\b(?:requires|unless|applies)\b", ov_group, maxsplit=1, flags=re.IGNORECASE)[0]
            for tok in re.split(r"[,&\s]+|\band\b", ov_chunk, flags=re.IGNORECASE):
                cleaned = tok.strip("[]()., ")
                if cleaned and _CLAUSE_ID_TOKEN_RE.match(cleaned) and cleaned not in ov_targets:
                    ov_targets.append(cleaned)
        overrides = [
            OverrideSpec(target_id=target_id, reason=f"Extracted from {file_name}")
            for target_id in ov_targets
        ]

        clauses.append(
            ClauseSpec(
                id=cid,
                title=heading,
                text=" ".join(body_text.split()),
                section=sec_name,
                file_name=file_name,
                start_line=line_start,
                end_line=line_end,
                effect=effect,
                priority=115 if overrides else (60 if effect == "DENY" else 40),
                actors=actors,
                actions=actions,
                requires=requires,
                unless=unless,
                overrides=overrides,
            )
        )

    if not clauses:
        clauses = _extract_clauses_with_llm_fallback(raw_text, file_name=file_name, page_num=page_num)

    return DocumentSpec(
        id=doc_id,
        title=Path(file_name).stem.replace("_", " ").replace("-", " "),
        domain="Uploaded Document",
        version="1.0",
        effective_date="2026-12-09",
        file_name=file_name,
        clauses=clauses,
    )


def _extract_clauses_with_llm_fallback(
    raw_text: str,
    file_name: str,
    page_num: int | None = None,
) -> list[ClauseSpec]:
    """Use configured Covexcode/OpenAI/Gemini/Anthropic LLM with Pydantic schema if rules find nothing."""
    from clausegraph.llm_client import VisionExtractionPayload

    chosen, key, mdl, _ = resolve_llm_config()
    if not key or not raw_text.strip():
        return []
    fb_key = f"{hashlib.sha256(raw_text.encode('utf-8')).hexdigest()}_v2_{chosen}_{mdl}_{page_num or 0}"
    items = _LLM_FALLBACK_CACHE.get(fb_key)
    if items is None:
        disk_items = get_disk_cache_json("llm_fb", fb_key)
        if isinstance(disk_items, list):
            items = disk_items
            _LLM_FALLBACK_CACHE[fb_key] = items
    if items is None:
        snippet = raw_text.strip()[:5000]
        prompt = (
            f"Extract up to 8 enforceable policy or contract clauses from `{file_name}`.\n"
            'Return ONLY JSON matching: {"verbatim_text": "", "clauses": [{"id": "POL-1", '
            '"title": "short rule title", "section": "nearest section heading", '
            '"effect": "ALLOW|DENY|REQUIRE", "actors": ["PascalCaseActor"], '
            '"actions": ["PascalCaseAction"], "requires": ["ConditionTag"], '
            '"unless": ["ExceptionTag"], "overrides": ["TargetClauseId"], '
            '"verbatim_quote": "exact quote", "line_start": 1, "line_end": 1}]}\n\n'
            f"Document excerpt:\n{snippet}"
        )
        try:
            raw_parsed = extract_json_block(call_chat_completion(prompt, timeout=4.0))
            if "clauses" in raw_parsed and isinstance(raw_parsed["clauses"], list):
                for entry in raw_parsed["clauses"]:
                    if isinstance(entry, dict) and "verbatim_quote" not in entry and "text" in entry:
                        entry["verbatim_quote"] = entry["text"]
            validated = VisionExtractionPayload.model_validate(raw_parsed)
            items = [c.model_dump() for c in validated.clauses[:8]]
            if items:
                _LLM_FALLBACK_CACHE[fb_key] = items
                set_disk_cache_json("llm_fb", fb_key, items)
        except Exception:
            return []

    out: list[ClauseSpec] = []
    for idx, item in enumerate(items[:8], start=1):
        text = str(item.get("verbatim_quote") or item.get("text") or "").strip()
        if not text:
            continue
        effect = str(item.get("effect") or "REQUIRE").upper()
        if effect not in ("ALLOW", "DENY", "REQUIRE"):
            effect = "REQUIRE"
        actors = [_normalize_actor_identifier(str(a)) for a in (item.get("actors") or []) if a]
        actions = [str(a) for a in (item.get("actions") or []) if a]
        ov_specs = [OverrideSpec(target_id=str(t), reason=f"Extracted from {file_name}") for t in (item.get("overrides") or []) if t]
        out.append(
            ClauseSpec(
                id=str(item.get("id") or f"LLM-{idx}"),
                title=str(item.get("title") or f"Extracted Clause {idx}"),
                text=text,
                section=str(item.get("section") or (f"Page {page_num}" if page_num else "LLM Extracted")),
                file_name=file_name,
                start_line=max(1, int(item.get("line_start") or idx)),
                end_line=max(1, int(item.get("line_end") or idx)),
                effect=effect,
                priority=115 if ov_specs else (60 if effect == "DENY" else 40),
                actors=actors,
                actions=actions,
                requires=[str(c) for c in (item.get("requires") or []) if c],
                unless=[str(u) for u in (item.get("unless") or []) if u],
                overrides=ov_specs,
            )
        )
    return out


def _extract_image_text_with_byo_key(raw_bytes: bytes, file_name: str) -> str:
    """Extract policy text from an uploaded image using configured Covexcode/OpenAI/Gemini key."""
    return call_vision_transcription(raw_bytes, file_name)


def extract_offline_preview(raw_bytes: bytes, file_name: str) -> tuple[DocumentSpec, str, bool]:
    """Run fast, zero-LLM extraction on uploaded PDF/image/text bytes and cache offline OCR output."""
    from clausegraph.llm_client import (
        _OCR_CACHE,
        _OCR_STRUCTURED_CACHE,
        _extract_text_rapidocr,
        _extract_text_windows_ocr,
        get_disk_cache_json,
        set_disk_cache_json,
    )

    suffix = Path(file_name).suffix.lower()
    digest = hashlib.sha256(raw_bytes).hexdigest()

    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        offline_key = f"{digest}_v4_offline"
        disk_hit = get_disk_cache_json("ocr", offline_key)
        if isinstance(disk_hit, dict) and disk_hit.get("text"):
            text = str(disk_hit["text"])
            doc = parse_freeform_document(text, file_name=file_name, page_num=1)
            return doc, str(disk_hit.get("ocr_engine") or "cache"), True
        if digest in _OCR_CACHE and _OCR_CACHE[digest]:
            doc = parse_freeform_document(_OCR_CACHE[digest], file_name=file_name, page_num=1)
            return doc, "cache", True

        text = _extract_text_rapidocr(raw_bytes)
        engine = "rapidocr"
        if not text:
            text = _extract_text_windows_ocr(raw_bytes)
            engine = "windows_ocr"
        if not text:
            raise ValueError(f"Could not read text offline from '{file_name}'. Click Compile to try Vision LLM.")
        _OCR_CACHE[digest] = text
        payload = {"text": text, "clauses": [], "ocr_engine": engine}
        _OCR_STRUCTURED_CACHE[offline_key] = payload
        set_disk_cache_json("ocr", offline_key, payload)
        doc = parse_freeform_document(text, file_name=file_name, page_num=1)
        return doc, engine, False

    if suffix == ".pdf":
        page_limit = int(os.getenv("CLAUSEGRAPH_MAX_PDF_PAGES", str(MAX_PDF_PAGES)))
        pdf_key = f"{digest}_p{page_limit}_off"
        was_cached = pdf_key in _PDF_PAGES_CACHE or bool(get_disk_cache_json("pdf", pdf_key))
        pages = _extract_pdf_pages(raw_bytes, file_name=file_name, max_pages=page_limit, allow_llm=False)
        if not pages:
            raise ValueError(f"Could not extract readable text from '{file_name}'.")
        combined = "\n\n".join(text for _, text in pages)
        doc = parse_freeform_document(combined, file_name=file_name, page_num=1)
        return doc, "pymupdf", was_cached

    text = raw_bytes.decode("utf-8", errors="replace")
    if suffix == ".json":
        return parse_policy_json(text, file_name=file_name), "json", False
    if "### [" in text and "- **Effect:**" in text:
        tmp_path = CUSTOM_PACKS_DIR / f"_tmp_{Path(file_name).name}"
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(text, encoding="utf-8")
        try:
            return parse_policy_markdown(tmp_path), "markdown", False
        finally:
            tmp_path.unlink(missing_ok=True)
    return parse_freeform_document(text, file_name=file_name), "text", False


def parse_uploaded_bytes(raw_bytes: bytes, file_name: str) -> DocumentSpec:
    """Parse an uploaded `.pdf`, `.json`, `.md`, `.txt`, or image file into a DocumentSpec."""
    suffix = Path(file_name).suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        structured = call_vision_structured(raw_bytes, file_name)
        v_clauses = structured.get("clauses") or []
        if v_clauses:
            stem = re.sub(r"[^A-Za-z0-9]+", "-", Path(file_name).stem).strip("-").upper() or "DOC"
            doc_id = f"DOC-{stem[:16]}"
            parsed_clauses: list[ClauseSpec] = []
            for idx, item in enumerate(v_clauses, start=1):
                quote = str(item.get("verbatim_quote") or "").strip()
                actors = [str(a) for a in (item.get("actors") or []) if a]
                actions = [str(a) for a in (item.get("actions") or []) if a]
                if not actors or not actions:
                    inf_a, inf_act = _infer_modal_actor_action(quote)
                    if not actors and inf_a:
                        actors = [inf_a]
                    if not actions and inf_act:
                        actions = [inf_act]
                ov_specs = [OverrideSpec(target_id=str(t), reason=f"Extracted from {file_name}") for t in (item.get("overrides") or []) if t]
                eff = str(item.get("effect") or "REQUIRE").upper()
                eff_norm = eff if eff in ("ALLOW", "DENY", "REQUIRE") else "REQUIRE"
                req_list = [str(r) for r in (item.get("requires") or []) if r]
                unl_list = [str(u) for u in (item.get("unless") or []) if u]
                _attach_consent_exception(quote, eff_norm, unl_list, req_list)
                sec_val = str(item.get("section") or "Page 1")
                if sec_val.strip().upper() == "PARTIES" and "confidential" in quote.lower() and "disclos" in quote.lower():
                    sec_val = "CONFIDENTIAL INFORMATION"
                title_val = str(item.get("title") or f"Clause {idx}")
                if title_val.strip().upper() == "PARTIES" and sec_val == "CONFIDENTIAL INFORMATION":
                    title_val = "CONFIDENTIAL INFORMATION"
                parsed_clauses.append(
                    ClauseSpec(
                        id=str(item.get("id") or f"{stem[:6]}-{idx}"),
                        title=title_val,
                        text=quote,
                        section=sec_val,
                        file_name=file_name,
                        start_line=max(1, int(item.get("line_start") or 1)),
                        end_line=max(1, int(item.get("line_end") or 1)),
                        effect=eff_norm,
                        priority=115 if ov_specs else (60 if eff_norm == "DENY" else 40),
                        actors=actors,
                        actions=actions,
                        requires=req_list,
                        unless=unl_list,
                        overrides=ov_specs,
                    )
                )
            if parsed_clauses:
                return DocumentSpec(
                    id=doc_id,
                    title=Path(file_name).stem.replace("_", " ").replace("-", " "),
                    domain="Uploaded Document",
                    version="1.0",
                    effective_date="2026-12-09",
                    file_name=file_name,
                    clauses=parsed_clauses,
                )
        return parse_freeform_document(str(structured.get("text") or ""), file_name=file_name, page_num=1)
    if suffix == ".pdf":
        pages = _extract_pdf_pages(raw_bytes, file_name=file_name)
        if not pages:
            raise ValueError("Could not extract readable text from this PDF.")
        combined = "\n\n".join(text for _, text in pages)
        return parse_freeform_document(combined, file_name=file_name, page_num=1)

    text = raw_bytes.decode("utf-8", errors="replace")
    if suffix == ".json":
        return parse_policy_json(text, file_name=file_name)
    if "### [" in text and "- **Effect:**" in text:
        # Write temp parse via lines helper cleanly
        doc = DocumentSpec(
            id=f"DOC-{Path(file_name).stem.upper()}",
            title=Path(file_name).stem,
            domain="Custom",
            version="1.0",
            effective_date="2026-12-09",
            file_name=file_name,
        )
        tmp_path = CUSTOM_PACKS_DIR / f"_tmp_{Path(file_name).name}"
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(text, encoding="utf-8")
        try:
            return parse_policy_markdown(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)
    return parse_freeform_document(text, file_name=file_name)


def load_policy_packs(
    packs_dir: Path | Iterable[Path] = DEFAULT_PACKS_DIR,
    extra_dirs: Iterable[Path] = (),
) -> list[DocumentSpec]:
    """Load and parse `.md`, `.txt`, `.json`, `.pdf`, and image policy files."""
    if isinstance(packs_dir, (str, Path)):
        dirs = [Path(packs_dir), *(Path(d) for d in extra_dirs)]
        paths: list[Path] = []
        for d in dirs:
            if d.exists():
                for ext in ("*.md", "*.json", "*.txt", "*.pdf", "*.png", "*.jpg", "*.jpeg", "*.webp"):
                    paths.extend(sorted(d.glob(ext)))
    else:
        paths = list(packs_dir)

    docs: list[DocumentSpec] = []
    for p in paths:
        if p.name.startswith("_tmp_"):
            continue
        raw = p.read_bytes()
        if p.suffix.lower() == ".md" and "### [" in raw.decode("utf-8", errors="replace"):
            docs.append(parse_policy_markdown(p))
        else:
            docs.append(parse_uploaded_bytes(raw, p.name))
    return docs


def build_store(
    packs_dir: Path = DEFAULT_PACKS_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    embed_model: str = EMBEDDING_MODEL_NAME,
    rebuild: bool = True,
    extra_dirs: Iterable[Path] = (),
) -> dict[str, int]:
    """Build a fresh persistent Relate `.rl` store with graph nodes, edges, and vector index."""
    from fastembed import TextEmbedding

    docs = load_policy_packs(packs_dir, extra_dirs=extra_dirs)
    seen_clause_ids: set[str] = set()
    for doc in docs:
        for clause in doc.clauses:
            if clause.id in seen_clause_ids:
                clause.id = f"{doc.id[:10]}-{clause.id}"
            seen_clause_ids.add(clause.id)

    all_clauses = [c for d in docs for c in d.clauses]
    if not all_clauses:
        raise ValueError(f"No policy clauses found in {packs_dir}")

    if rebuild and db_path.exists():
        db_path.unlink()

    embedder = TextEmbedding(embed_model)
    clause_texts = [
        f"{c.id} {c.title}. {c.text} Effect: {c.effect}. Actors: {', '.join(c.actors)}. Actions: {', '.join(c.actions)}."
        for c in all_clauses
    ]
    vectors = [[float(x) for x in vec] for vec in embedder.embed(clause_texts)]
    dim = len(vectors[0])

    with open_writable_db(db_path) as db:
        for doc in docs:
            db.execute(
                """
                MERGE (d:Document {id: $id})
                SET d.title = $title,
                    d.domain = $domain,
                    d.version = $version,
                    d.effective_date = $effective_date,
                    d.file_name = $file_name
                """,
                {
                    "id": doc.id,
                    "title": doc.title,
                    "domain": doc.domain,
                    "version": doc.version,
                    "effective_date": doc.effective_date,
                    "file_name": doc.file_name,
                },
            )

        vec_idx = 0
        for doc in docs:
            for clause in doc.clauses:
                vec = vectors[vec_idx]
                vec_idx += 1
                db.execute(
                    f"""
                    MATCH (d:Document {{id: $doc_id}})
                    MERGE (c:Clause {{id: $id}})
                    SET c.title = $title,
                        c.text = $text,
                        c.quote = $text,
                        c.section = $section,
                        c.file_name = $file_name,
                        c.line_start = $line_start,
                        c.line_end = $line_end,
                        c.line_ref = $line_ref,
                        c.effect = $effect,
                        c.priority = $priority,
                        c.doc_id = $doc_id,
                        c.doc_title = $doc_title,
                        c.vec = vector($vec, {dim}, FLOAT32)
                    MERGE (d)-[:CONTAINS]->(c)
                    """,
                    {
                        "doc_id": doc.id,
                        "doc_title": doc.title,
                        "id": clause.id,
                        "title": clause.title,
                        "text": clause.text,
                        "section": clause.section,
                        "file_name": clause.file_name,
                        "line_start": clause.start_line,
                        "line_end": clause.end_line,
                        "line_ref": clause.line_ref,
                        "effect": clause.effect,
                        "priority": clause.priority,
                        "vec": vec,
                    },
                )

                for actor in clause.actors:
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (a:Actor {name: $name})
                        MERGE (c)-[:APPLIES_TO]->(a)
                        """,
                        {"cid": clause.id, "name": actor},
                    )

                for action in clause.actions:
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (act:Action {name: $name})
                        MERGE (c)-[:GOVERNS]->(act)
                        """,
                        {"cid": clause.id, "name": action},
                    )

                for cond in clause.requires:
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (cond:Condition {name: $name})
                        MERGE (c)-[:REQUIRES]->(cond)
                        """,
                        {"cid": clause.id, "name": cond},
                    )

                for cond in clause.when:
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (cond:Condition {name: $name})
                        MERGE (c)-[:TRIGGERED_BY]->(cond)
                        """,
                        {"cid": clause.id, "name": cond},
                    )

                for cond in clause.unless:
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (cond:Condition {name: $name})
                        MERGE (c)-[:UNLESS]->(cond)
                        """,
                        {"cid": clause.id, "name": cond},
                    )

                for actor in clause.exempts:
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (a:Actor {name: $name})
                        MERGE (c)-[:EXEMPTS {reason: $reason}]->(a)
                        """,
                        {"cid": clause.id, "name": actor, "reason": clause.title},
                    )

                for ctrl in clause.controls:
                    framework = ctrl.split("-", 1)[0] if "-" in ctrl else "Policy"
                    db.execute(
                        """
                        MATCH (c:Clause {id: $cid})
                        MERGE (k:Control {code: $code})
                        SET k.framework = $framework
                        MERGE (c)-[:SATISFIES]->(k)
                        """,
                        {"cid": clause.id, "code": ctrl, "framework": framework},
                    )

        # Second pass: cross-document OVERRIDES links once all :Clause nodes exist
        for clause in all_clauses:
            for ov in clause.overrides:
                db.execute(
                    """
                    MATCH (src:Clause {id: $src_id}), (dst:Clause {id: $dst_id})
                    MERGE (src)-[r:OVERRIDES]->(dst)
                    SET r.reason = $reason,
                        r.source_doc = src.doc_id,
                        r.source_file = src.file_name,
                        r.source_line = src.line_ref,
                        r.source_quote = src.text
                    """,
                    {
                        "src_id": clause.id,
                        "dst_id": ov.target_id,
                        "reason": ov.reason or f"{clause.id} overrides {ov.target_id}",
                    },
                )

        db.execute(
            f"""
            CREATE VECTOR INDEX clause_vec IF NOT EXISTS
            FOR (c:Clause) ON (c.vec)
            OPTIONS {{indexConfig: {{`vector.dimensions`: {dim}, `vector.similarity_function`: "cosine"}}}}
            """
        )

        counts = {
            "documents": len(docs),
            "clauses": len(all_clauses),
            "nodes": db.node_count(),
        }
    return counts
