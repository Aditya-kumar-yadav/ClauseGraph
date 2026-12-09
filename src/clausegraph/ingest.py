"""Parse markdown policy packs and build a persistent Relate `.rl` graph + vector index."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from clausegraph.db import DEFAULT_DB_PATH, open_writable_db

DEFAULT_PACKS_DIR = Path(__file__).resolve().parents[2] / "data" / "sample_packs"
CUSTOM_PACKS_DIR = Path(__file__).resolve().parents[2] / "data" / "custom_packs"
EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"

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


def _extract_pdf_pages(raw_bytes: bytes) -> list[tuple[int, str]]:
    """Extract text per page from a PDF byte payload."""
    import io
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    pages: list[tuple[int, str]] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append((idx, txt))
    return pages


_CODE_BULLET_RE = re.compile(
    r"^\s*(?:[o•\-*]\s+)?([A-Z]{2,6}\.[A-Z]{2,6}-\d{2}|[A-Z]{2,10}-\d+(?:\.\d+)?)\s*[:\-—]\s*(.+)$"
)
_NOISE_LINE_RE = re.compile(
    r"^(?:fig(?:ure)?\.?\s*\d+|table\s+\d+|appendix\s+[a-z0-9]+|https?://|this publication is available|"
    r"national institute of standards|acknowledgments?|references?|table of contents|[ivxlcdm]+|\d{1,3})\b",
    re.IGNORECASE,
)
_TOC_DOTS_RE = re.compile(r"\.{4,}\s*\d*\s*$")
_MODAL_VERB_RE = re.compile(
    r"\b(?:shall|must|should|may|prohibit(?:ed)?|forbid(?:den)?|ban(?:ned)?|allow(?:ed)?|"
    r"deny|denied|require[sd]?|enforce[sd]?|protect(?:ed)?|encrypt(?:ed)?|restrict(?:ed)?|"
    r"audit(?:ed)?|monitor(?:ed)?|authorized|established|integrated|performed)\b",
    re.IGNORECASE,
)
_EXPLICIT_ALLOW_RE = re.compile(
    r"\b(?:allow(?:ed)?|permit(?:ted)?|entitled|"
    r"(?:is|are|be)\s+authorized\s+to|"
    r"may\s+(?:access|export|use|share|transfer|engage|run|send|process|store|maintain|retain|connect))\b",
    re.IGNORECASE,
)
_EXPLICIT_DENY_RE = re.compile(
    r"\b(?:deny|denied|prohibit(?:ed)?|forbid(?:den)?|banned|"
    r"must not|shall not|may not|not permitted|never\s+(?:allow|permit|export|share|store))\b",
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
        "DeployUnencrypted": (r"\bdeployunencrypted\b", r"\bunencrypted\b", r"\bencrypt(?:ion|ed)?\b", r"\bconfidentiality\b"),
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

    candidate_items: list[tuple[str | None, str | None, str, int]] = []
    if has_md_clauses:
        blocks = [b.strip() for b in re.split(r"(?=^#{2,3}\s+)", raw_text, flags=re.M) if len(b.strip()) > 15]
        blocks = [b for b in blocks if not (b.startswith("# ") and "\n##" not in b and len(b.splitlines()) <= 2)]
        for idx, b in enumerate(blocks[:25], start=1):
            candidate_items.append((None, None, b, idx))
    elif len(code_entries) >= 3:
        # Rank structured framework rules so actor/action-bearing rules surface first (cap 18 for fast, clean graphs).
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
            candidate_items.append((code, code, body, idx))
    else:
        raw_blocks = [b.strip() for b in re.split(r"\n\s*\n+", cleaned_text) if b.strip()]
        if not raw_blocks:
            raw_blocks = [ln.strip() for ln in cleaned_text.splitlines() if ln.strip()]
        filtered_blocks: list[str] = []
        for blk in raw_blocks:
            flat = " ".join(blk.split())
            if _NOISE_LINE_RE.match(flat) or _TOC_DOTS_RE.search(flat):
                continue
            has_directive = bool(_STRUCTURED_DIRECTIVE_RE.search(flat) or _EXPLICIT_DENY_RE.search(flat) or _EXPLICIT_ALLOW_RE.search(flat))
            if len(flat) < 40 and not has_directive:
                continue
            if not _MODAL_VERB_RE.search(flat) and not has_directive:
                continue
            filtered_blocks.append(blk)
        # Fallback if all blocks were tiny test lines (keep original non-noise short directive)
        if not filtered_blocks and raw_blocks:
            filtered_blocks = [b for b in raw_blocks if not _NOISE_LINE_RE.match(b.strip())][:5]
        for idx, b in enumerate(filtered_blocks[:18], start=1):
            candidate_items.append((None, None, b, idx))

    clauses: list[ClauseSpec] = []
    for preset_id, preset_title, block, idx in candidate_items:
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
                cid = (heading_match.group(1) or heading_match.group(3) or heading_match.group(5) or f"{stem[:6]}-{idx}").strip()
                heading = (heading_match.group(2) or heading_match.group(4) or heading_match.group(6) or cid).strip()
            else:
                cid = f"{stem[:6]}-{idx}"
                heading = first_line[:64].strip("# ").strip() or f"Clause {idx}"

        if _EXPLICIT_DENY_RE.search(low):
            effect = "DENY"
        elif _EXPLICIT_ALLOW_RE.search(low):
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

        # Keep informational framework rules on :Document without attaching fake (Employee, PerformAction) clashes.
        if actors and not actions:
            actions = ["ManageCyberRisk"] if any(w in body_low for w in ("risk", "govern", "security", "policy")) else []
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
                section=f"Page {page_num}" if page_num else "Imported Text",
                file_name=file_name,
                start_line=idx,
                end_line=idx,
                effect=effect,
                priority=115 if overrides else (60 if effect == "DENY" else 40),
                actors=actors,
                actions=actions,
                requires=requires,
                unless=unless,
                overrides=overrides,
            )
        )

    return DocumentSpec(
        id=doc_id,
        title=Path(file_name).stem.replace("_", " ").replace("-", " "),
        domain="Uploaded Document",
        version="1.0",
        effective_date="2026-12-09",
        file_name=file_name,
        clauses=clauses,
    )


def _extract_image_text_with_byo_key(raw_bytes: bytes, file_name: str) -> str:
    """Extract policy text from an uploaded image using an optional BYO OpenAI or Gemini key."""
    import base64
    import os
    import urllib.request

    suffix = Path(file_name).suffix.lower().lstrip(".")
    mime = "image/jpeg" if suffix in ("jpg", "jpeg") else f"image/{suffix or 'png'}"
    b64 = base64.b64encode(raw_bytes).decode("ascii")

    openai_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()

    if openai_key:
        endpoint = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        model = (os.getenv("OPENAI_MODEL") or "gpt-4o-mini").strip()
        payload = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Transcribe all policy/contract clauses verbatim as plain text."},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    ],
                }
            ],
        }
        req = urllib.request.Request(
            endpoint,
            method="POST",
            headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
            data=json.dumps(payload).encode("utf-8"),
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]

    if gemini_key:
        model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": "Transcribe all policy/contract clauses verbatim as plain text."},
                        {"inline_data": {"mime_type": mime, "data": b64}},
                    ]
                }
            ]
        }
        req = urllib.request.Request(
            url,
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload).encode("utf-8"),
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            return json.loads(resp.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"]

    raise ValueError(
        "Image text extraction requires OPENAI_API_KEY or GEMINI_API_KEY in .env; "
        "PDF, MD, TXT, and JSON files work 100% offline."
    )


def parse_uploaded_bytes(raw_bytes: bytes, file_name: str) -> DocumentSpec:
    """Parse an uploaded `.pdf`, `.json`, `.md`, `.txt`, or image file into a DocumentSpec."""
    suffix = Path(file_name).suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        extracted = _extract_image_text_with_byo_key(raw_bytes, file_name)
        return parse_freeform_document(extracted, file_name=file_name, page_num=1)
    if suffix == ".pdf":
        pages = _extract_pdf_pages(raw_bytes)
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
    """Load and parse `.md`, `.txt`, `.json`, and `.pdf` policy files."""
    if isinstance(packs_dir, (str, Path)):
        dirs = [Path(packs_dir), *(Path(d) for d in extra_dirs)]
        paths: list[Path] = []
        for d in dirs:
            if d.exists():
                for ext in ("*.md", "*.json", "*.txt", "*.pdf"):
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
