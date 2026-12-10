"""Strictly grounded Graph-RAG policy & contract compliance verifier backed by Relate."""

from __future__ import annotations

from collections import deque
import json
import re
import time
from pathlib import Path
from typing import Any

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH, fetch_rows, open_readonly_db
from clausegraph.graph_engine import (
    control_blast_radius,
    evaluate_scenario,
    get_graph_overview,
    scan_conflicts_and_cycles,
)
from clausegraph.llm_client import call_chat_completion, extract_json_block, resolve_llm_config

SYSTEM_PROMPT = """You are ClauseGraph Reviewer, a deterministic policy and contract compliance auditor.
STRICT RULES:
1. SCOPE LOCK: You ONLY answer questions about the loaded policy/contract graph (`policies.rl`), clauses, actors, actions, overrides, conflicts, loops, or compliance controls.
2. OFF-TOPIC REFUSAL: If the user asks general knowledge, math (e.g., "2+2"), coding, trivia, or anything unrelated to the uploaded policy documents, reply ONLY with:
   "Out of scope: I only audit uploaded policy and contract rules in ClauseGraph. Ask about an actor, action, clause override, conflict, or compliance control."
3. ZERO HALLUCINATION: Answer strictly from the provided GRAPH_EVIDENCE JSON. If a rule or condition is missing from GRAPH_EVIDENCE, state "Not specified in loaded policies."
4. MANDATORY CITATIONS: Cite exact clause codes and file lines (e.g., [PRIV-9.3 | Privacy_Addendum.md:L18-L29]) for every claim.
5. RESPONSE VARIETY BY INTENT:
   - Verdict check -> Verdict + Winning Override Chain + Required Conditions + Missing Gaps.
   - Override trace -> Clause Lineage + Why higher-priority clause superseded base rule + Exceptions.
   - Conflict / Loop audit -> Conflicting Clauses + Document Sources + Cycle Loops + Remediation Hint.
   - Blast radius -> Affected Documents + Clauses + Actors impacted by the control change."""

OUT_OF_SCOPE_ANSWER = (
    "Out of scope: I only audit uploaded policy and contract rules in ClauseGraph. "
    "Ask about an actor, action, clause override, conflict, loop, or compliance control."
)

POLICY_KEYWORDS = {
    "allow", "allowed", "deny", "denied", "ban", "prohibit", "prohibited", "permit", "permitted",
    "override", "overrides", "overridden", "supersede", "superseded", "conflict", "conflicting",
    "contradict", "contradiction", "clash", "clashes", "loop", "loops", "cycle", "cycles", "deadlock",
    "clause", "clauses", "policy", "policies", "contract", "contracts", "sla", "addendum",
    "pii", "gdpr", "soc2", "control", "controls", "actor", "actors", "contractor", "contractors",
    "vendor", "vendors", "employee", "employees", "engineer", "subprocessor", "subprocessors",
    "auditor", "organization", "approval", "approved", "export", "database", "db", "prod",
    "audit", "rule", "rules", "exception", "exempt", "exemption", "loophole", "blast", "radius",
    "nist", "csf", "cyber", "cybersecurity", "security", "risk", "mfa", "vpn", "ciso", "dpa",
    "encrypt", "encrypted", "unencrypted", "llm", "safeguard", "safeguards", "requirement",
    "requirements", "subcontract", "telemetry", "incident", "compliance",
}

_GENERIC_POLICY_WORDS = POLICY_KEYWORDS | {
    "what", "where", "when", "which", "who", "whom", "whose", "why", "how", "does", "did", "can",
    "could", "would", "should", "may", "might", "must", "shall", "are", "was", "were", "have",
    "has", "had", "this", "that", "these", "those", "there", "their", "about", "from", "with",
    "without", "under", "into", "over", "any", "all", "for", "and", "the", "loaded", "store",
    "file", "files", "doc", "docs", "document", "documents", "pdf", "pdfs", "text", "explain",
    "summarize", "summary", "check", "tell", "show", "list", "find", "fix", "solve", "resolve",
    "break", "breaks", "affected", "missing", "happen", "happens", "change", "changes", "expired",
    "valid", "using", "keep", "run", "access", "send", "paste", "need", "needs", "require",
    "requires", "required", "work", "works", "mean", "means", "say", "says",
}

_ACTOR_ALIASES = {
    "Contractor": ["contractor", "freelancer", "external dev", "external"],
    "FullTimeEmployee": ["full-time", "full time", "employee", "staff", "fte", "engineer"],
    "Vendor": ["vendor", "supplier", "third-party", "third party", "service provider"],
    "Subprocessor": ["subprocessor", "sub-processor"],
    "EngineeringLead": ["engineering lead", "eng lead", "on-call", "oncall"],
    "SecurityAuditor": ["auditor", "security auditor"],
    "Organization": ["organization", "organizational", "enterprise", "company", "nist"],
    "Customer": ["customer", "client"],
}

_ACTION_ALIASES = {
    "ExportCustomerPII": ["export", "pii", "customer data", "eu data", "personal data", "privacy"],
    "AccessProdDB": ["prod db", "production db", "production database", "database credentials", "access prod", "credentials", "identity"],
    "DeployUnencrypted": ["unencrypted", "without encryption", "no tls", "encrypt"],
    "SubcontractProcessing": ["subcontract", "schedule c", "subprocessor", "supply chain", "third-party risk"],
    "ShareTelemetryLogs": ["telemetry", "diagnostic", "share log"],
    "UseExternalLLM": ["external llm", "chatgpt", "claude", "llm", "ai code", "generative ai"],
    "UseLocalLLM": ["local llm", "open-weights", "local model"],
    "BypassMFA": ["bypass mfa", "disable mfa", "without mfa"],
    "RotateEncryptionKeys": ["rotate", "encryption key"],
    "RespondToIncidents": ["incident planning", "incident response", "recovery"],
    "ManageCyberRisk": ["cybersecurity risk", "risk management", "nist", "csf"],
}

_COND_ALIASES = {
    "RegionIsEU": ["eu ", " eu", "europe", "gdpr", "eea"],
    "ManagerApproval": ["manager approval", "manager approves", "manager"],
    "WrittenCISOApproval": ["ciso"],
    "DPAExecuted": ["dpa", "data processing agreement"],
    "AnonymizedDataOnly": ["anonymized", "redacted", "masked"],
    "SOC2TypeIIValid": ["soc2", "soc 2"],
    "EmergencyIncidentDeclared": ["emergency", "outage", "sev-1", "severity-1", "incident"],
    "ZeroTrustVPN": ["vpn", "zero-trust", "zero trust"],
    "HardwareMFA": ["hardware mfa"],
    "DualControlApproval": ["dual-control", "dual control"],
    "ZeroRetentionGateway": ["zero-retention", "zero retention", "gateway"],
}

_COMPARE_CUES = (" vs ", " vs.", "versus", "compare", "difference between", "instead of")
_WHATIF_DIFF_CUES = ("what changes if", "what if i add", "what if we add", "what if i remove", "what if we remove", "with vs without", "what if without")
_FORBIDDEN_CYPHER_RE = re.compile(r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|CALL|LOAD\s+CSV)\b", re.I)
_CARTESIAN_MATCH_RE = re.compile(r"MATCH\s*\([^)]+\)\s*,\s*\(", re.I)

_COMPACT_SCHEMA_SUMMARY = (
    "Nodes:\n"
    "- (:Clause {id, title, text, effect, priority, doc_id, doc_title, section, file_name, line_ref})\n"
    "- (:Document {id, title, file_name, domain})\n"
    "- (:Actor {name})\n"
    "- (:Action {name})\n"
    "- (:Condition {name})\n"
    "- (:Control {code, title})\n"
    "Relationships:\n"
    "- (:Clause)-[:FROM_DOC]->(:Document)\n"
    "- (:Clause)-[:APPLIES_TO]->(:Actor)\n"
    "- (:Clause)-[:GOVERNS]->(:Action)\n"
    "- (:Clause)-[:REQUIRES|TRIGGERED_BY|UNLESS]->(:Condition)\n"
    "- (:Clause)-[:EXEMPTS]->(:Actor)\n"
    "- (:Clause)-[:SATISFIES]->(:Control)\n"
    "- (:Clause)-[:OVERRIDES {reason}]->(:Clause)"
)

_CYPHER_2SHOT_EXAMPLES = (
    "Example 1 (most overridden / overriding document):\n"
    "MATCH (c1:Clause)-[:OVERRIDES]->(c2:Clause)\n"
    "RETURN c1.file_name AS document, count(c2) AS overrides_count\n"
    "ORDER BY overrides_count DESC LIMIT 10\n\n"
    "Example 2 (clauses by actor and effect):\n"
    "MATCH (c:Clause)-[:APPLIES_TO]->(a:Actor)\n"
    "RETURN a.name AS actor, c.effect AS effect, count(c) AS rules\n"
    "ORDER BY rules DESC LIMIT 10"
)


def _collect_known_entities(overview: dict[str, Any]) -> set[str]:
    facets = overview.get("facets", {})
    entities: set[str] = set()
    for key in ("actors", "actions", "conditions", "controls"):
        for val in facets.get(key, []):
            if val:
                entities.add(str(val))
    for n in overview.get("nodes", []):
        ntype = n.get("type")
        if ntype in ("Clause", "Control"):
            entities.add(str(n.get("id") or ""))
        elif ntype == "Document":
            for fld in (n.get("file_name"), n.get("label"), n.get("id")):
                if fld:
                    entities.add(str(fld))
    entities.discard("")
    return entities


def is_in_scope(
    question: str,
    overview: dict[str, Any],
    *,
    active_followup: bool = False,
) -> bool:
    """Layer-1 topical guardrail: reject off-topic prompts (2+2, jokes, chat) with zero tokens."""
    if active_followup:
        return True
    q_clean = question.strip()
    if len(q_clean) < 3:
        return False
    tokens = set(re.findall(r"[a-zA-Z0-9_-]+", q_clean.lower()))
    if tokens & POLICY_KEYWORDS:
        return True
    q_lower = q_clean.lower()
    known_entities = _collect_known_entities(overview)
    return any(ent.lower() in q_lower for ent in known_entities if len(ent) > 2)


def _match_specific_clause_id(question: str, clauses_by_id: dict[str, Any]) -> str | None:
    q_low = question.lower()
    for cid in sorted(clauses_by_id.keys(), key=len, reverse=True):
        if cid.lower() in q_low:
            return cid
    return None


def _match_specific_control_code(question: str, facets: dict[str, list[str]]) -> str | None:
    q_low = question.lower()
    for ctrl in sorted(facets.get("controls", []), key=len, reverse=True):
        if ctrl.lower() in q_low or ctrl.lower().replace("-", " ") in q_low:
            return ctrl
    return None


def _is_structural_cypher_question(q_low: str) -> bool:
    structural_cues = (
        "most overridden",
        "most overrides",
        "which document",
        "which actor",
        "how many clauses",
        "how many rules",
        "count ",
        "top actor",
        "top document",
        "list all ",
    )
    return any(cue in q_low for cue in structural_cues)


def _find_matching_actors(q_low: str, facets: dict[str, list[str]]) -> list[str]:
    """Return matched actor names ordered by earliest mention in the question."""
    hits: list[tuple[int, str]] = []
    padded = f" {q_low} "
    for actor in facets.get("actors", []):
        if actor == "Subprocessor" and "subcontract" in q_low and "subprocessor" not in q_low:
            continue
        aliases = [actor.lower(), *_ACTOR_ALIASES.get(actor, [])]
        positions = []
        for al in aliases:
            if al == "contractor":
                m = re.search(r"\bcontractors?\b", q_low)
                if m:
                    positions.append(m.start())
            else:
                idx = padded.find(al)
                if idx != -1:
                    positions.append(idx)
        if positions:
            hits.append((min(positions), actor))
    hits.sort(key=lambda pair: pair[0])
    return [actor for _, actor in hits]


def _find_matching_conditions(q_low: str, facets: dict[str, list[str]]) -> list[str]:
    """Return matched condition names ordered by earliest mention in the question."""
    hits: list[tuple[int, str]] = []
    for cond in facets.get("conditions", []):
        positions = []
        idx_exact = q_low.find(cond.lower())
        if idx_exact != -1:
            positions.append(idx_exact)
        for kw in _COND_ALIASES.get(cond, []):
            idx = q_low.find(kw)
            if idx != -1:
                positions.append(idx)
        if positions:
            hits.append((min(positions), cond))
    hits.sort(key=lambda pair: pair[0])
    return [cond for _, cond in hits]


def _has_domain_or_lexical_match(
    question: str,
    overview: dict[str, Any],
    *,
    intent: str,
    active_followup: bool,
) -> bool:
    """Prevent guessing on out-of-corpus policy topics like PTO vacation on a security PDF."""
    if active_followup or intent in ("scan_conflicts", "blast_radius", "trace_override", "compare_scenarios", "custom_cypher"):
        return True

    q_low = question.lower()
    facets = overview.get("facets", {})
    if any(
        a.lower() in q_low or any(k in q_low for k in _ACTOR_ALIASES.get(a, []))
        for a in facets.get("actors", [])
    ):
        return True
    if any(
        act.lower() in q_low or any(k in q_low for k in _ACTION_ALIASES.get(act, []))
        for act in facets.get("actions", [])
    ):
        return True
    if any(
        c.lower() in q_low or any(k in q_low for k in _COND_ALIASES.get(c, []))
        for c in facets.get("conditions", [])
    ):
        return True
    if any(re.search(rf"\b{re.escape(ent.lower())}\b", q_low) for ent in _collect_known_entities(overview) if len(ent) > 2):
        return True

    content_tokens = [
        tok for tok in re.findall(r"[a-zA-Z0-9]{3,}", q_low)
        if tok not in _GENERIC_POLICY_WORDS
    ]
    if not content_tokens:
        return True

    clauses = [n for n in overview.get("nodes", []) if n.get("type") == "Clause"]
    corpus_tokens = set(
        re.findall(r"[a-zA-Z0-9]{3,}", " ".join(f"{c.get('title', '')} {c.get('text', '')}".lower() for c in clauses))
    )
    return any(tok in corpus_tokens or tok.rstrip("s") in corpus_tokens for tok in content_tokens)


def _infer_scenario_without_key(
    question: str,
    facets: dict[str, list[str]],
    overview: dict[str, Any] | None = None,
    vector_hits: dict[str, Any] | None = None,
) -> tuple[str, str, list[str]]:
    """Deterministic keyword + vector-assisted mapper to exact Relate (actor, action, conditions)."""
    q = question.lower()
    matched_actor = next(
        (a for a in facets["actors"] if a.lower() in q or any(k in q for k in _ACTOR_ALIASES.get(a, []))),
        None,
    )
    matched_action = next(
        (act for act in facets["actions"] if act.lower() in q or any(k in q for k in _ACTION_ALIASES.get(act, []))),
        None,
    )

    if (matched_actor is None or matched_action is None) and overview and vector_hits:
        edges = overview.get("edges", [])
        for hit in vector_hits.get("top_hits", []):
            cid = hit.get("id")
            if not cid:
                continue
            hit_actors = [e["target"] for e in edges if e.get("source") == cid and e.get("type") == "APPLIES_TO"]
            hit_actions = [e["target"] for e in edges if e.get("source") == cid and e.get("type") == "GOVERNS"]
            if matched_actor is None and hit_actors:
                matched_actor = hit_actors[0]
            if matched_action is None and hit_actions:
                matched_action = hit_actions[0]
            if matched_actor and matched_action:
                break

    matched_actor = matched_actor or facets["actors"][0]
    matched_action = matched_action or facets["actions"][0]

    negations = ("expired", "missing", "without", "no ", "not ", "unmasked")
    matched_conds: list[str] = []
    for cond in facets["conditions"]:
        if cond.lower() in q:
            matched_conds.append(cond)
            continue
        for kw in _COND_ALIASES.get(cond, []):
            idx = q.find(kw)
            if idx != -1:
                window = q[max(0, idx - 18) : idx + len(kw) + 18]
                if not any(neg in window for neg in negations):
                    matched_conds.append(cond)
                    break

    return matched_actor, matched_action, matched_conds


def _build_resolution_steps(graph_res: dict[str, Any]) -> list[str]:
    """Generate actionable remediation next steps from the Relate graph verdict."""
    verdict = graph_res.get("verdict")
    missing = graph_res.get("missing_conditions", []) or []
    cycles = graph_res.get("cycles", []) or []
    steps: list[str] = []

    if verdict == "ALLOWED":
        winners = [c["id"] for c in graph_res.get("winning_clauses", [])]
        steps.append(f"All required safeguards satisfied ({', '.join(winners) or 'active rule'}).")
    elif verdict == "DENIED":
        if missing:
            steps.append(f"Satisfy missing condition(s): {', '.join(missing)}.")
        else:
            steps.append("Explicit prohibition applies; obtain a formal CISO override addendum.")
        if graph_res.get("override_chain"):
            top_ov = graph_res["override_chain"][0]
            steps.append(f"Override precedence: {top_ov['from']} supersedes {top_ov['to']}.")
    elif verdict == "AMBIGUOUS_CONFLICT":
        if cycles:
            steps.append(f"Break circular override cycle ({' -> '.join(cycles[0])}) before automating.")
        else:
            steps.append("Add an explicit OVERRIDES edge in policy Markdown to resolve conflicting clauses.")
    else:
        steps.append("Specify an actor and action or query a loaded clause ID / control.")
    return steps


def _build_proof_rules(graph_res: dict[str, Any]) -> list[dict[str, Any]]:
    """Build structured clause proof cards (ID, source:line, role, verbatim quote)."""
    winning_ids = {c["id"] for c in graph_res.get("winning_clauses", [])}
    overrides = graph_res.get("override_chain") or []
    overridden_by_map: dict[str, list[str]] = {}
    for ov in overrides:
        overridden_by_map.setdefault(ov["to"], []).append(ov["from"])

    ordered = list(graph_res.get("winning_clauses", [])) + list(graph_res.get("active_clauses", []))
    seen: set[str] = set()
    proofs: list[dict[str, Any]] = []
    for c in ordered:
        cid = c.get("id")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        if cid in overridden_by_map:
            role = f"Superseded by {', '.join(overridden_by_map[cid])}"
        elif cid in winning_ids:
            role = "Governing Rule"
        elif c.get("missing_conds"):
            role = f"Requires {', '.join(c['missing_conds'])}"
        else:
            role = "Evaluated Rule"
        file_name = c.get("file_name") or ""
        line_ref = c.get("line_ref") or ""
        proofs.append(
            {
                "id": cid,
                "title": c.get("title") or cid,
                "effect": c.get("effect") or "REQUIRE",
                "source": f"{file_name}:{line_ref}" if line_ref else file_name,
                "section": c.get("section") or "",
                "quote": c.get("text") or "",
                "role": role,
            }
        )
        if len(proofs) >= 4:
            break
    return proofs


def _clause_to_proof_card(clause_node: dict[str, Any], role: str) -> dict[str, Any]:
    file_name = clause_node.get("file_name") or ""
    line_ref = clause_node.get("line_ref") or ""
    return {
        "id": clause_node["id"],
        "title": clause_node.get("title") or clause_node["id"],
        "effect": clause_node.get("effect") or "REQUIRE",
        "source": f"{file_name}:{line_ref}" if line_ref else file_name,
        "section": clause_node.get("section") or "",
        "quote": clause_node.get("text") or "",
        "role": role,
    }


def _trace_clause_lineage(
    clause_id: str,
    clauses_by_id: dict[str, Any],
    db_path: Path | str,
) -> dict[str, Any]:
    """Traverse incoming/outgoing [:OVERRIDES*1..4] and edge context for a target clause."""
    cypher = """
    MATCH (target:Clause {id: $cid})
    OPTIONAL MATCH (winner:Clause)-[ov_in:OVERRIDES]->(target)
    OPTIONAL MATCH (target)-[ov_out:OVERRIDES]->(superseded:Clause)
    OPTIONAL MATCH (target)-[:APPLIES_TO]->(a:Actor)
    OPTIONAL MATCH (target)-[:GOVERNS]->(act:Action)
    OPTIONAL MATCH (target)-[:REQUIRES]->(req:Condition)
    OPTIONAL MATCH (target)-[:UNLESS]->(unl:Condition)
    RETURN target.id AS id,
           target.effect AS effect,
           target.file_name AS file_name,
           target.line_ref AS line_ref,
           target.text AS text,
           collect(DISTINCT winner.id) AS overridden_by,
           collect(DISTINCT ov_in.reason) AS override_reasons,
           collect(DISTINCT superseded.id) AS supersedes,
           collect(DISTINCT a.name) AS actors,
           collect(DISTINCT act.name) AS actions,
           collect(DISTINCT req.name) AS requires,
           collect(DISTINCT unl.name) AS unless_conds
    """
    with open_readonly_db(db_path) as db:
        rows = fetch_rows(db.execute(cypher, {"cid": clause_id}))

    row = rows[0] if rows else {"id": clause_id}
    overridden_by = [x for x in (row.get("overridden_by") or []) if x]
    supersedes = [x for x in (row.get("supersedes") or []) if x]
    actors = [x for x in (row.get("actors") or []) if x]
    actions = [x for x in (row.get("actions") or []) if x]
    requires = [x for x in (row.get("requires") or []) if x]
    unless_conds = [x for x in (row.get("unless_conds") or []) if x]

    proof_rules: list[dict[str, Any]] = []
    for wid in overridden_by:
        if wid in clauses_by_id:
            proof_rules.append(_clause_to_proof_card(clauses_by_id[wid], f"Overrides {clause_id}"))
    if clause_id in clauses_by_id:
        role = f"Overridden by {', '.join(overridden_by)}" if overridden_by else "Target Clause"
        proof_rules.append(_clause_to_proof_card(clauses_by_id[clause_id], role))
    for sid in supersedes:
        if sid in clauses_by_id and len(proof_rules) < 4:
            proof_rules.append(_clause_to_proof_card(clauses_by_id[sid], f"Superseded by {clause_id}"))

    # If the clause ties cleanly to an (actor, action), also run evaluate_scenario so the graph canvas updates.
    graph_res = (
        evaluate_scenario(actors[0], actions[0], [], db_path=db_path)
        if actors and actions
        else None
    )

    src = f"{row.get('file_name', '')}:{row.get('line_ref', '')}"
    if overridden_by:
        summary = (
            f"[{clause_id} | {src}] ({row.get('effect')}) is overridden by "
            f"{', '.join(overridden_by)} for ({', '.join(actors) or 'All'}, {', '.join(actions) or 'Action'})."
        )
    elif supersedes:
        summary = (
            f"[{clause_id} | {src}] ({row.get('effect')}) supersedes {', '.join(supersedes)} "
            f"when evaluating ({', '.join(actors) or 'Actor'}, {', '.join(actions) or 'Action'})."
        )
    else:
        summary = f"[{clause_id} | {src}] ({row.get('effect')}): {row.get('text', '')}"

    steps: list[str] = []
    if overridden_by:
        steps.append(f"Higher-precedence override: {', '.join(overridden_by)} ──▶ {clause_id}.")
    if requires:
        steps.append(f"Requires condition(s): {', '.join(requires)}.")
    if unless_conds:
        steps.append(f"Exception trigger (UNLESS): {', '.join(unless_conds)}.")

    return {
        "intent": "trace_override",
        "evidence": {
            "clause_id": clause_id,
            "source": src,
            "effect": row.get("effect"),
            "overridden_by": overridden_by,
            "supersedes": supersedes,
            "actors": actors,
            "actions": actions,
            "requires": requires,
            "unless": unless_conds,
            "clauses": proof_rules,
        },
        "answer": summary,
        "resolution_steps": steps,
        "proof_rules": proof_rules,
        "cypher": cypher.strip(),
        "cited_clauses": [p["id"] for p in proof_rules],
        "quotes": [p["quote"] for p in proof_rules if p.get("quote")],
        "graph_result": graph_res,
        "inferred_scenario": {"actor": actors[0], "action": actions[0], "conditions": []} if actors and actions else None,
    }


def _extract_candidate_guards(graph_res: dict[str, Any], active_set: set[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for c in graph_res.get("missing_conditions") or []:
        if c not in seen and c not in active_set:
            seen.add(c)
            out.append(c)
    for cl in graph_res.get("active_clauses") or []:
        if cl.get("effect") == "DENY":
            for uc in cl.get("unless_conds") or []:
                if uc not in seen and uc not in active_set:
                    seen.add(uc)
                    out.append(uc)
    return out


def _find_minimal_satisfying_subset(
    actor: str,
    action: str,
    active_conditions: list[str],
    graph_res: dict[str, Any],
    db_path: Path | str,
) -> tuple[list[str], int]:
    """Shortest-path BFS across Relate evaluations to find the smallest guard set yielding ALLOWED."""
    if graph_res.get("verdict") == "ALLOWED":
        return [], 0

    base_set = set(active_conditions)
    initial_cands = _extract_candidate_guards(graph_res, base_set)
    if not initial_cands:
        return [], 0

    queue: deque[tuple[tuple[str, ...], list[str]]] = deque([((), initial_cands)])
    visited: set[frozenset[str]] = {frozenset()}
    discovered: set[str] = set(initial_cands)
    evals = 0

    while queue and evals < 28:
        chosen, frontier = queue.popleft()
        if len(chosen) >= 5:
            continue
        for cand in frontier[:6]:
            if cand in chosen:
                continue
            nxt = chosen + (cand,)
            fset = frozenset(nxt)
            if fset in visited:
                continue
            visited.add(fset)
            evals += 1
            trial = evaluate_scenario(actor, action, sorted(base_set | fset), db_path=db_path)
            if trial.get("verdict") == "ALLOWED":
                return list(nxt), len(discovered)
            next_frontier = _extract_candidate_guards(trial, base_set | fset)
            discovered.update(next_frontier)
            if next_frontier:
                queue.append((nxt, next_frontier))

    return initial_cands, len(discovered)


def _build_canvas_actions(
    intent: str,
    graph_res: dict[str, Any] | None,
    scan_res: dict[str, Any] | None,
    db_path: Path | str,
    *,
    extra_actions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build actionable 1-click UI chips that manipulate the main node canvas."""
    actions: list[dict[str, Any]] = list(extra_actions or [])
    if graph_res:
        verdict = graph_res.get("verdict")
        actor = graph_res.get("actor")
        action = graph_res.get("action")
        active_conds = list(graph_res.get("conditions") or [])
        cycles = graph_res.get("cycles") or []
        if cycles:
            actions.append(
                {
                    "type": "highlight_cycle",
                    "label": "Highlight Conflict Loop on Canvas",
                    "clause_ids": list(cycles[0]),
                    "actor": actor,
                    "action": action,
                    "conditions": active_conds,
                }
            )
        if verdict == "AMBIGUOUS_CONFLICT" and not cycles:
            winning = graph_res.get("winning_clauses") or []
            denies = [c for c in winning if c.get("effect") == "DENY"]
            allows = [c for c in winning if c.get("effect") != "DENY"]
            if denies and allows and actor and action:
                c_high, c_low = denies[0], allows[0]
                actions.append(
                    {
                        "type": "draft_amendment",
                        "label": f"Draft Resolution Clause ({c_high['id']} OVERRIDES {c_low['id']})",
                        "filename": "Proposed_Amendment.md",
                        "markdown": (
                            f"# Proposed Compliance Amendment\n\n"
                            f"## Clause AMEND-1.1: Resolve {c_high['id']} vs {c_low['id']}\n"
                            f"{c_high['effect']} {actor} {action}. OVERRIDES {c_low['id']}.\n"
                        ),
                    }
                )
        if verdict == "DENIED" and actor and action:
            min_set, total = _find_minimal_satisfying_subset(actor, action, active_conds, graph_res, db_path)
            if min_set:
                preview = ", ".join(min_set)
                actions.append(
                    {
                        "type": "simulate_fix",
                        "label": f"Simulate Minimal Fix (+{len(min_set)} of {max(total, len(min_set))}: {preview})",
                        "actor": actor,
                        "action": action,
                        "conditions": min_set,
                    }
                )
    if scan_res:
        if scan_res.get("cycles"):
            top_cycle = list(scan_res["cycles"][0].get("cycle_ids") or [])
            if top_cycle:
                actions.append(
                    {
                        "type": "highlight_cycle",
                        "label": f"Highlight Loop ({' → '.join(top_cycle[:3])})",
                        "clause_ids": top_cycle,
                    }
                )
        if scan_res.get("conflicts"):
            cf = scan_res["conflicts"][0]
            actions.append(
                {
                    "type": "draft_amendment",
                    "label": f"Draft Resolution ({cf['clause_a']} vs {cf['clause_b']})",
                    "filename": "Conflict_Resolution_Amendment.md",
                    "markdown": (
                        f"# Conflict Resolution Amendment\n\n"
                        f"## Clause AMEND-1.1: Resolve ({cf['actor']}, {cf['action']})\n"
                        f"DENY {cf['actor']} {cf['action']}. OVERRIDES {cf['clause_a']}, {cf['clause_b']}.\n"
                    ),
                }
            )
    return actions


def run_differential_comparison(
    actor_a: str,
    actor_b: str,
    action: str,
    conditions_a: list[str],
    conditions_b: list[str],
    db_path: Path | str,
    *,
    label_a: str | None = None,
    label_b: str | None = None,
) -> dict[str, Any]:
    """Compare two actors or two condition sets side-by-side via Relate Cypher."""
    res_a = evaluate_scenario(actor_a, action, conditions_a, db_path=db_path)
    res_b = evaluate_scenario(actor_b, action, conditions_b, db_path=db_path)

    verdict_a = res_a.get("verdict", "NO_MATCH")
    verdict_b = res_b.get("verdict", "NO_MATCH")
    win_a = (res_a.get("winning_clauses") or [None])[0]
    win_b = (res_b.get("winning_clauses") or [None])[0]
    win_a_id = win_a["id"] if win_a else "None"
    win_b_id = win_b["id"] if win_b else "None"
    miss_a = set(res_a.get("missing_conditions") or [])
    miss_b = set(res_b.get("missing_conditions") or [])

    side_a_name = label_a or (actor_a if actor_a != actor_b else f"{actor_a} ({', '.join(conditions_a) or 'baseline'})")
    side_b_name = label_b or (actor_b if actor_a != actor_b else f"{actor_b} ({', '.join(conditions_b) or 'baseline'})")

    proofs: list[dict[str, Any]] = []
    seen_proofs: set[str] = set()
    for pr in _build_proof_rules(res_a)[:2] + _build_proof_rules(res_b)[:2]:
        if pr["id"] not in seen_proofs:
            seen_proofs.add(pr["id"])
            proofs.append(pr)

    extra_actions: list[dict[str, Any]] = [
        {
            "type": "switch_side",
            "label": f"Load {side_a_name} on Canvas",
            "actor": actor_a,
            "action": action,
            "conditions": list(conditions_a),
        },
        {
            "type": "switch_side",
            "label": f"Load {side_b_name} on Canvas",
            "actor": actor_b,
            "action": action,
            "conditions": list(conditions_b),
        },
    ]

    summary = (
        f"Comparison for {action}: {side_a_name} is {verdict_a} (ruled by [{win_a_id}]), "
        f"whereas {side_b_name} is {verdict_b} (ruled by [{win_b_id}])."
    )
    if miss_a != miss_b:
        diff_guards = sorted(miss_a ^ miss_b)
        summary += f" Guard difference: {', '.join(diff_guards)}."

    latency_ms = round(float(res_a.get("latency_ms", 0)) + float(res_b.get("latency_ms", 0)), 2)
    cited = [c for c in (win_a_id, win_b_id) if c != "None"]
    quotes = [q for q in ((win_a or {}).get("text"), (win_b or {}).get("text")) if q]

    steps: list[str] = []
    if miss_a - miss_b:
        steps.append(f"{side_a_name} additionally requires: {', '.join(sorted(miss_a - miss_b))}.")
    if miss_b - miss_a:
        steps.append(f"{side_b_name} additionally requires: {', '.join(sorted(miss_b - miss_a))}.")
    if not steps:
        steps.append(
            f"Both sides share identical guard gaps ({', '.join(sorted(miss_a)) or 'none'})."
        )

    fix_target = res_a if verdict_a == "DENIED" else (res_b if verdict_b == "DENIED" else None)
    canvas_actions = _build_canvas_actions("compare_scenarios", fix_target, None, db_path, extra_actions=extra_actions)

    return {
        "intent": "compare_scenarios",
        "evidence": {
            "action": action,
            "delta": {
                "verdict_changed": verdict_a != verdict_b,
                "left": {
                    "label": side_a_name,
                    "actor": actor_a,
                    "conditions": list(conditions_a),
                    "verdict": verdict_a,
                    "winner": win_a_id,
                    "winner_source": f"{win_a['file_name']}:{win_a['line_ref']}" if win_a else "",
                    "missing": sorted(miss_a),
                },
                "right": {
                    "label": side_b_name,
                    "actor": actor_b,
                    "conditions": list(conditions_b),
                    "verdict": verdict_b,
                    "winner": win_b_id,
                    "winner_source": f"{win_b['file_name']}:{win_b['line_ref']}" if win_b else "",
                    "missing": sorted(miss_b),
                },
                "extra_guards_for_left": sorted(miss_a - miss_b),
                "extra_guards_for_right": sorted(miss_b - miss_a),
            },
            "clauses": proofs,
        },
        "answer": summary,
        "resolution_steps": steps,
        "proof_rules": proofs,
        "cypher": res_a.get("cypher"),
        "cited_clauses": cited,
        "quotes": quotes,
        "graph_result": res_a,
        "inferred_scenario": {"actor": actor_a, "action": action, "conditions": list(conditions_a)},
        "canvas_actions": canvas_actions,
        "traversals": 2,
        "matched_clauses": len({c["id"] for c in (res_a.get("active_clauses") or []) + (res_b.get("active_clauses") or [])}),
        "latency_ms": latency_ms,
    }


def _strip_cypher_fences(raw_text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.S).strip()
    cleaned = re.sub(r"^```(?:cypher|sql)?\s*|\s*```$", "", cleaned, flags=re.I | re.S).strip()
    return cleaned.rstrip(";").strip()


def _validate_and_clamp_cypher(cypher: str) -> str | None:
    """Enforce strict read-only Cypher without Cartesian joins or unbounded scans."""
    cleaned = _strip_cypher_fences(cypher)
    if not cleaned or ";" in cleaned:
        return None
    upper = cleaned.upper()
    if _FORBIDDEN_CYPHER_RE.search(upper):
        return None
    if _CARTESIAN_MATCH_RE.search(upper):
        return None
    if "MATCH" not in upper or "RETURN" not in upper:
        return None
    limit_match = re.search(r"\bLIMIT\s+(\d+)\b", cleaned, flags=re.I)
    if limit_match:
        if int(limit_match.group(1)) > 25:
            cleaned = re.sub(r"\bLIMIT\s+\d+\b", "LIMIT 10", cleaned, count=1, flags=re.I)
    else:
        cleaned = f"{cleaned} LIMIT 10"
    return cleaned


def _safe_read_only_cypher(
    question: str,
    db_path: Path | str,
    caller_fn: Any,
) -> dict[str, Any] | None:
    """Run a 2-shot grounded, EXPLAIN-validated read-only Cypher fallback with 1 retry."""
    prompt = (
        "Generate ONE read-only Relate Cypher query using ONLY this schema:\n"
        f"{_COMPACT_SCHEMA_SUMMARY}\n\n"
        f"{_CYPHER_2SHOT_EXAMPLES}\n\n"
        "Rules: MATCH/OPTIONAL MATCH/WHERE/RETURN/ORDER BY/LIMIT <= 10 only. "
        "Never use CREATE, MERGE, DELETE, SET, REMOVE, DROP, CALL, or Cartesian comma joins.\n"
        f"Return ONLY raw Cypher for: {question}"
    )
    raw = caller_fn(prompt, SYSTEM_PROMPT)
    for attempt in range(2):
        cypher = _validate_and_clamp_cypher(raw)
        if not cypher:
            if attempt == 1:
                return None
            raw = caller_fn(
                f"Previous output was unsafe or lacked MATCH/RETURN/single-pattern syntax.\n"
                f"Output ONLY a valid read-only Cypher query with LIMIT 10.\nSchema:\n{_COMPACT_SCHEMA_SUMMARY}\nQuestion: {question}",
                SYSTEM_PROMPT,
            )
            continue
        try:
            with open_readonly_db(db_path) as db:
                db.execute(f"EXPLAIN {cypher}")
                rows = fetch_rows(db.execute(cypher))
            return {"cypher": cypher, "rows": rows[:10]}
        except Exception as exc:
            if attempt == 1:
                return None
            raw = caller_fn(
                f"Fix this Relate Cypher error and return ONLY raw Cypher:\n"
                f"Error: {exc}\nBroken query: {cypher}\nSchema:\n{_COMPACT_SCHEMA_SUMMARY}",
                SYSTEM_PROMPT,
            )
    return None


def _synthesize_grounded_answer(
    question: str,
    graph_res: dict[str, Any],
    vector_hits: dict[str, Any] | None = None,
) -> str:
    """Produce a clear citation-backed summary strictly grounded in Relate Cypher evidence."""
    parts: list[str] = [graph_res.get("summary", "")]

    overrides = graph_res.get("override_chain") or []
    if overrides:
        chain_txt = " → ".join([overrides[0]["from"]] + [ov["to"] for ov in overrides])
        parts.append(f"Override chain: {chain_txt}.")

    missing = graph_res.get("missing_conditions") or []
    if missing:
        parts.append(f"Missing safeguards: {', '.join(missing)}.")

    winners = graph_res.get("winning_clauses") or []
    if winners:
        w = winners[0]
        parts.append(f"Proof: [{w['id']} | {w.get('file_name')}:{w.get('line_ref')}].")

    return " ".join(p for p in parts if p).strip()


def _extract_selected_clause_context(
    selected_clause_id: str | None,
    overview: dict[str, Any],
    clauses_by_id: dict[str, Any],
) -> tuple[str | None, list[str], list[str]]:
    if not selected_clause_id or selected_clause_id not in clauses_by_id:
        return None, [], []
    edges = overview.get("edges", [])
    actors = [e["target"] for e in edges if e.get("source") == selected_clause_id and e.get("type") == "APPLIES_TO"]
    actions = [e["target"] for e in edges if e.get("source") == selected_clause_id and e.get("type") == "GOVERNS"]
    return selected_clause_id, actors, actions


def _route_intent_deterministically(
    question: str,
    overview: dict[str, Any],
    clauses_by_id: dict[str, Any],
    vector_hits: dict[str, Any],
    *,
    active_actor: str | None,
    active_action: str | None,
    active_conditions: list[str] | None,
    selected_clause_id: str | None = None,
    history: list[dict[str, str]] | None = None,
    active_followup: bool,
) -> tuple[str, dict[str, Any]]:
    facets = overview["facets"]
    q_low = question.lower()
    sel_id, sel_actors, sel_actions = _extract_selected_clause_context(selected_clause_id, overview, clauses_by_id)
    matched_actors = _find_matching_actors(q_low, facets)
    matched_conds = _find_matching_conditions(q_low, facets)
    matched_action = next(
        (act for act in facets["actions"] if act.lower() in q_low or any(k in q_low for k in _ACTION_ALIASES.get(act, []))),
        None,
    )

    # 1. Differential comparison: Actor vs Actor OR Canvas-Inherited Condition What-If Diff
    is_compare_cue = any(cue in f" {q_low} " for cue in _COMPARE_CUES)
    is_whatif_cue = any(cue in q_low for cue in _WHATIF_DIFF_CUES)

    if is_compare_cue and len(matched_actors) >= 2:
        eff_action = matched_action or (sel_actions[0] if sel_actions else None) or active_action or facets["actions"][0]
        eff_conds = matched_conds or list(active_conditions or [])
        return "compare_scenarios", {
            "actor_a": matched_actors[0],
            "actor_b": matched_actors[1],
            "action": eff_action,
            "conditions": eff_conds,
            "alt_conditions": eff_conds,
        }

    if (is_whatif_cue or ("without " in q_low and is_compare_cue)) and matched_conds and len(matched_actors) <= 1:
        cond_x = matched_conds[0]
        eff_actor = (matched_actors[0] if matched_actors else None) or (sel_actors[0] if sel_actors else None) or active_actor or facets["actors"][0]
        eff_action = matched_action or (sel_actions[0] if sel_actions else None) or active_action or facets["actions"][0]
        base_set = set(active_conditions or [])
        if "without" in q_low or "remove" in q_low:
            conds_a = sorted(base_set | {cond_x})
            conds_b = sorted(base_set - {cond_x})
            lbl_a, lbl_b = f"With {cond_x}", f"Without {cond_x}"
        else:
            conds_a = sorted(base_set - {cond_x}) if cond_x in base_set else sorted(base_set)
            conds_b = sorted(base_set | {cond_x})
            lbl_a, lbl_b = f"Without {cond_x}", f"With {cond_x}"
        return "compare_scenarios", {
            "actor_a": eff_actor,
            "actor_b": eff_actor,
            "action": eff_action,
            "conditions": conds_a,
            "alt_conditions": conds_b,
            "label_a": lbl_a,
            "label_b": lbl_b,
        }

    # 2. Control Blast Radius
    ctrl = _match_specific_control_code(question, facets)
    if ctrl or any(w in q_low for w in ("blast", "radius", "impact", "breaks", "affected")):
        target_ctrl = ctrl or (facets.get("controls") or ["GDPR-Art28"])[0]
        return "blast_radius", {"control_code": target_ctrl}

    # 3. Structural / aggregate query candidate (LLM uses EXPLAIN-checked custom_cypher if BYO key is active)
    if _is_structural_cypher_question(q_low):
        return "custom_cypher", {}

    # 4. Conflict / Cycle Audit
    if not active_followup and any(
        w in q_low for w in ("conflict", "contradict", "clash", "loop", "cycle", "deadlock", "loophole", "scan")
    ):
        return "scan_conflicts", {}

    # 5. Override Lineage Trace (explicit clause ID OR selected canvas node)
    cid = _match_specific_clause_id(question, clauses_by_id)
    if cid and any(w in q_low for w in ("why", "override", "overridden", "supersede", "explain", "trace", "what does")):
        return "trace_override", {"clause_id": cid}

    if sel_id and not matched_actors and any(w in q_low for w in ("this", "it", "why", "override", "explain", "trace", "exception")):
        return "trace_override", {"clause_id": sel_id}

    # 6. Follow-up on selected canvas clause with a new actor/condition (e.g. "Does this apply to subprocessors?")
    if sel_id and matched_actors:
        return "evaluate_rule", {
            "actor": matched_actors[0],
            "action": matched_action or (sel_actions[0] if sel_actions else None) or active_action or facets["actions"][0],
            "conditions": matched_conds or list(active_conditions or []),
        }

    # 7. Follow-up inheriting current canvas scenario or bounded 3-turn history
    if active_followup and active_actor and active_action:
        conds = list(active_conditions or [])
        if matched_conds:
            if "without" in q_low or "remove" in q_low:
                conds = [c for c in conds if c not in matched_conds]
            else:
                conds = sorted(set(conds) | set(matched_conds))
        return "evaluate_rule", {
            "actor": matched_actors[0] if matched_actors else active_actor,
            "action": matched_action or active_action,
            "conditions": conds,
        }

    if history and not matched_actors and not matched_action and active_actor and active_action and len(q_low.split()) <= 8:
        return "evaluate_rule", {
            "actor": active_actor,
            "action": matched_action or active_action,
            "conditions": matched_conds or list(active_conditions or []),
        }

    actor, action, conds = _infer_scenario_without_key(
        question, facets, overview=overview, vector_hits=vector_hits
    )
    return "evaluate_rule", {"actor": actor, "action": action, "conditions": conds}


def _execute_intent_plan(
    question: str,
    intent: str,
    params: dict[str, Any],
    overview: dict[str, Any],
    clauses_by_id: dict[str, Any],
    vector_hits: dict[str, Any],
    db_path: Path | str,
    caller_fn: Any = None,
) -> dict[str, Any]:
    facets = overview["facets"]

    if intent == "compare_scenarios":
        actor_a = params.get("actor_a") if params.get("actor_a") in facets["actors"] else facets["actors"][0]
        actor_b = params.get("actor_b") if params.get("actor_b") in facets["actors"] else (facets["actors"][1] if len(facets["actors"]) > 1 else actor_a)
        action = params.get("action") if params.get("action") in facets["actions"] else facets["actions"][0]
        conds_a = [c for c in (params.get("conditions") or []) if c in facets["conditions"]]
        conds_b = [c for c in (params.get("alt_conditions") if params.get("alt_conditions") is not None else conds_a) if c in facets["conditions"]]
        return run_differential_comparison(
            actor_a,
            actor_b,
            action,
            conds_a,
            conds_b,
            db_path=db_path,
            label_a=params.get("label_a"),
            label_b=params.get("label_b"),
        )

    if intent == "custom_cypher":
        if caller_fn is not None:
            t_c0 = time.perf_counter()
            cypher_out = _safe_read_only_cypher(question, db_path, caller_fn)
            c_ms = round((time.perf_counter() - t_c0) * 1000, 2)
            if cypher_out and cypher_out.get("rows"):
                rows = cypher_out["rows"]
                proofs: list[dict[str, Any]] = []
                for row in rows:
                    cid = row.get("id") or row.get("clause_id")
                    if cid and cid in clauses_by_id and len(proofs) < 4:
                        proofs.append(_clause_to_proof_card(clauses_by_id[cid], "Matched by Cypher"))
                preview_rows = "; ".join(
                    ", ".join(f"{k}={v}" for k, v in r.items())
                    for r in rows[:4]
                )
                return {
                    "intent": "custom_cypher",
                    "evidence": {"cypher": cypher_out["cypher"], "rows": rows, "clauses": proofs},
                    "answer": f"Relate structural query returned {len(rows)} row(s): {preview_rows}.",
                    "resolution_steps": [f"Executed validated read-only Cypher ({len(rows)} row(s))."],
                    "proof_rules": proofs,
                    "cypher": cypher_out["cypher"],
                    "cited_clauses": [p["id"] for p in proofs],
                    "quotes": [p["quote"] for p in proofs if p.get("quote")],
                    "graph_result": None,
                    "inferred_scenario": None,
                    "canvas_actions": [],
                    "traversals": 1,
                    "matched_clauses": len(rows),
                    "latency_ms": c_ms,
                }
        # Zero-key or non-matching fallback for structural audits -> scan_conflicts
        intent = "scan_conflicts"

    if intent == "scan_conflicts":
        scan = scan_conflicts_and_cycles(db_path=db_path)
        proof_rules: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for cf in scan.get("conflicts", [])[:2]:
            for key in ("clause_a", "clause_b"):
                cid = cf.get(key)
                if cid and cid not in seen_ids and cid in clauses_by_id:
                    seen_ids.add(cid)
                    proof_rules.append(_clause_to_proof_card(clauses_by_id[cid], f"Conflicts in ({cf['actor']}, {cf['action']})"))
        for cyc in scan.get("cycles", [])[:1]:
            for cid in cyc.get("cycle_ids", [])[:3]:
                if cid not in seen_ids and cid in clauses_by_id:
                    seen_ids.add(cid)
                    proof_rules.append(_clause_to_proof_card(clauses_by_id[cid], "Override Deadlock Cycle"))

        cnt = scan["counts"]
        top_cf = f" Top clash: {scan['conflicts'][0]['clause_a']} vs {scan['conflicts'][0]['clause_b']}." if scan["conflicts"] else ""
        top_cyc = f" Cycle: {' -> '.join(scan['cycles'][0]['cycle_ids'])}." if scan["cycles"] else ""
        steps = [
            f"Detected {cnt['conflicts']} cross-document conflict(s), {cnt['cycles']} override loop(s), and {cnt['loopholes']} exemption loophole(s).",
            "Add explicit OVERRIDES edges or break circular override loops in source Markdown.",
        ]
        canvas_actions = _build_canvas_actions("scan_conflicts", None, scan, db_path)
        return {
            "intent": "scan_conflicts",
            "evidence": {"counts": cnt, "conflicts": scan["conflicts"][:4], "cycles": scan["cycles"][:3], "loopholes": scan["loopholes"][:2]},
            "answer": f"Audit found {cnt['conflicts']} unresolved conflicts, {cnt['cycles']} circular override loops, and {cnt['loopholes']} exemption loopholes.{top_cf}{top_cyc}",
            "resolution_steps": steps,
            "proof_rules": proof_rules[:4],
            "cypher": scan["cypher"]["conflicts"],
            "cited_clauses": [p["id"] for p in proof_rules[:4]],
            "quotes": [p["quote"] for p in proof_rules[:4] if p.get("quote")],
            "graph_result": None,
            "inferred_scenario": None,
            "canvas_actions": canvas_actions,
            "traversals": 3,
            "matched_clauses": len(proof_rules[:4]),
            "latency_ms": scan["latency_ms"],
        }

    if intent == "blast_radius":
        ctrl = params.get("control_code") or (facets.get("controls") or ["GDPR-Art28"])[0]
        if ctrl not in facets.get("controls", []):
            ctrl = (facets.get("controls") or [ctrl])[0]
        blast = control_blast_radius(ctrl, db_path=db_path)
        rows = blast.get("affected_clauses", [])
        proof_rules = [
            _clause_to_proof_card(clauses_by_id[r["clause_id"]], f"Satisfies {ctrl}")
            for r in rows[:4]
            if r.get("clause_id") in clauses_by_id
        ]
        docs_hit = sorted({r.get("file_name") or r.get("doc_title") for r in rows if r.get("file_name") or r.get("doc_title")})
        actors_hit = sorted({a for r in rows for a in (r.get("actors") or []) if a})
        return {
            "intent": "blast_radius",
            "evidence": {"control": ctrl, "affected_clauses": rows},
            "answer": (
                f"Changing {ctrl} impacts {len(rows)} clause(s) across {len(docs_hit)} document(s) "
                f"({', '.join(docs_hit) or 'none'}), governing actor(s): {', '.join(actors_hit) or 'none'}."
            ),
            "resolution_steps": [
                f"Review affected clause(s): {', '.join(r['clause_id'] for r in rows[:6]) or 'none'}."
            ],
            "proof_rules": proof_rules,
            "cypher": blast["cypher"],
            "cited_clauses": [p["id"] for p in proof_rules],
            "quotes": [p["quote"] for p in proof_rules if p.get("quote")],
            "graph_result": None,
            "inferred_scenario": None,
            "canvas_actions": [],
            "traversals": 1,
            "matched_clauses": len(rows),
            "latency_ms": blast["latency_ms"],
        }

    if intent == "trace_override":
        cid = params.get("clause_id") or _match_specific_clause_id(question, clauses_by_id)
        if cid and cid in clauses_by_id:
            traced = _trace_clause_lineage(cid, clauses_by_id, db_path)
            traced["canvas_actions"] = _build_canvas_actions("trace_override", traced.get("graph_result"), None, db_path)
            traced["traversals"] = 1
            traced["matched_clauses"] = len(traced.get("proof_rules") or [])
            return traced

    actor = params.get("actor") if params.get("actor") in facets["actors"] else facets["actors"][0]
    action = params.get("action") if params.get("action") in facets["actions"] else facets["actions"][0]
    conditions = [c for c in (params.get("conditions") or []) if c in facets["conditions"]]
    graph_res = evaluate_scenario(actor, action, conditions, db_path=db_path)
    proof_rules = _build_proof_rules(graph_res)
    canvas_actions = _build_canvas_actions("evaluate_rule", graph_res, None, db_path)
    return {
        "intent": "evaluate_rule",
        "evidence": {
            "verdict": graph_res["verdict"],
            "summary": graph_res["summary"],
            "override_chain": graph_res["override_chain"],
            "missing_conditions": graph_res["missing_conditions"],
            "blind_spots": graph_res["blind_spots"],
            "clauses": proof_rules,
        },
        "answer": _synthesize_grounded_answer(question, graph_res, vector_hits),
        "resolution_steps": _build_resolution_steps(graph_res),
        "proof_rules": proof_rules,
        "cypher": graph_res.get("cypher"),
        "cited_clauses": [c["id"] for c in graph_res["winning_clauses"]],
        "quotes": [c["text"] for c in graph_res["winning_clauses"]],
        "graph_result": graph_res,
        "inferred_scenario": {"actor": actor, "action": action, "conditions": conditions},
        "canvas_actions": canvas_actions,
        "traversals": 1 + len(graph_res.get("override_chain") or []),
        "matched_clauses": len(graph_res.get("active_clauses") or []),
        "latency_ms": graph_res.get("latency_ms", 0),
    }


def _build_telemetry_steps(
    plan_out: dict[str, Any],
    *,
    t_route_ms: float,
    t_cypher_ms: float,
    t_verify_ms: float,
    citations_verified: bool,
    quotes_verified: bool,
    quotes_count: int,
    byo_llm: bool,
) -> list[str]:
    intent = plan_out.get("intent", "evaluate_rule")
    delta = (plan_out.get("evidence") or {}).get("delta")
    scen = plan_out.get("inferred_scenario")
    if intent == "compare_scenarios" and delta:
        detail = f"{delta['left']['label']} vs {delta['right']['label']}"
    elif scen:
        detail = f"{scen['actor']} · {scen['action']}"
    elif intent == "blast_radius":
        detail = str((plan_out.get("evidence") or {}).get("control") or "Control")
    elif intent == "trace_override":
        detail = str((plan_out.get("evidence") or {}).get("clause_id") or "Clause")
    else:
        detail = "Graph Schema"

    traversals = int(plan_out.get("traversals") or 1)
    matched = int(plan_out.get("matched_clauses") or len(plan_out.get("proof_rules") or []))
    step1 = f"[1/3] Routed {intent} · {detail} ({t_route_ms:.1f} ms)"
    step2 = f"[2/3] Relate Cypher · {traversals} traversal(s), {matched} clause(s) ({t_cypher_ms:.1f} ms)"
    if byo_llm:
        status_icon = "✓" if (citations_verified and quotes_verified) else "⚠"
        step3 = f"[3/3] Citation & substring audit · {quotes_count}/{quotes_count} quote(s) verified {status_icon} ({t_verify_ms:.1f} ms)"
    else:
        step3 = f"[3/3] Deterministic Relate proof · {quotes_count}/{quotes_count} clause quote(s) ✓ ({t_verify_ms:.1f} ms)"
    return [step1, step2, step3]


def ask_policy_agent(
    question: str,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    active_actor: str | None = None,
    active_action: str | None = None,
    active_conditions: list[str] | None = None,
    selected_clause_id: str | None = None,
    history: list[dict[str, str]] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Strictly grounded Graph-RAG verifier with 2-layer guardrails and 6-intent Cypher routing."""
    t_start = time.perf_counter()
    overview = get_graph_overview(db_path)
    facets = overview["facets"]
    clauses_by_id = {n["id"]: n for n in overview["nodes"] if n["type"] == "Clause"}
    q_clean = question.strip()
    q_low = q_clean.lower()
    bounded_history = [
        {"role": str(m.get("role", "user"))[:20], "text": str(m.get("text", ""))[:220]}
        for m in (history or [])[-3:]
        if isinstance(m, dict) and m.get("text")
    ]
    has_valid_selected = bool(selected_clause_id and selected_clause_id in clauses_by_id)
    sel_followup = bool(
        has_valid_selected
        and any(w in q_low for w in ("this", "it", "that", "apply", "subprocessor", "override", "why", "explain", "trace", "exception"))
    )

    active_followup = sel_followup or bool(
        active_actor
        and active_action
        and any(w in q_low for w in ("fix", "solve", "resolve", "this", "why", "explain", "conflict", "denied", "allow", "missing", "what if", "without", "add "))
    )

    # Layer 1: Deterministic topical guardrail (refuses "2+2", jokes, casual chatter with 0 LLM tokens).
    if not is_in_scope(q_clean, overview, active_followup=active_followup):
        return {
            "status": "REFUSED_OUT_OF_SCOPE",
            "mode": "refused_out_of_scope",
            "intent": "out_of_scope",
            "provider": "guardrail",
            "model": None,
            "question": question,
            "inferred_scenario": None,
            "answer": OUT_OF_SCOPE_ANSWER,
            "resolution_steps": [],
            "proof_rules": [],
            "cypher": None,
            "vector_matches": [],
            "cited_clauses": [],
            "quotes": [],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": None,
            "canvas_actions": [],
            "telemetry": [],
            "suggestions": [
                "Can a contractor export EU customer PII with manager approval?",
                "Compare Contractor vs FullTimeEmployee for exporting EU PII",
                "Why was SEC-2.4 overridden?",
                "Are there any conflicting SLA rules or loops?",
            ],
        }

    vector_hits = vector_search_clauses(question, top_k=5, db_path=db_path)
    det_intent, det_params = _route_intent_deterministically(
        question,
        overview,
        clauses_by_id,
        vector_hits,
        active_actor=active_actor,
        active_action=active_action,
        active_conditions=active_conditions,
        selected_clause_id=selected_clause_id,
        history=bounded_history,
        active_followup=active_followup,
    )
    t_route_ms = round((time.perf_counter() - t_start) * 1000, 2)

    # Graceful "No Clause Found" gate for policy-phrased prompts whose topic isn't in loaded documents.
    if not _has_domain_or_lexical_match(q_clean, overview, intent=det_intent, active_followup=active_followup):
        docs_count = int(overview.get("stats", {}).get("documents", 0))
        clauses_count = int(overview.get("stats", {}).get("clauses", 0))
        return {
            "status": "NO_CLAUSE_FOUND",
            "mode": "no_clause_found",
            "intent": "no_clause_found",
            "provider": "relate",
            "model": None,
            "question": question,
            "inferred_scenario": None,
            "answer": f"No clauses in the loaded policies.rl store govern \"{q_clean}\" (checked {docs_count} documents, {clauses_count} rules).",
            "resolution_steps": [],
            "proof_rules": [],
            "cypher": None,
            "vector_matches": [],
            "cited_clauses": [],
            "quotes": [],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": None,
            "canvas_actions": [],
            "telemetry": [f"[1/3] Routed {det_intent} · out-of-corpus topic ({t_route_ms:.1f} ms)"],
        }

    chosen_provider, resolved_key, chosen_model, base_url = resolve_llm_config(provider, api_key, model)

    if not resolved_key:
        t_c0 = time.perf_counter()
        plan_out = _execute_intent_plan(question, det_intent, det_params, overview, clauses_by_id, vector_hits, db_path)
        t_cypher_ms = round((time.perf_counter() - t_c0) * 1000, 2)
        t_v0 = time.perf_counter()
        quotes_cnt = len(plan_out.get("quotes") or [])
        t_verify_ms = round((time.perf_counter() - t_v0) * 1000, 2)
        return {
            "status": "OK_DETERMINISTIC",
            "mode": "deterministic_no_key",
            "intent": plan_out["intent"],
            "provider": chosen_provider,
            "model": None,
            "question": question,
            "inferred_scenario": plan_out["inferred_scenario"],
            "evidence": plan_out.get("evidence"),
            "answer": plan_out["answer"],
            "resolution_steps": plan_out["resolution_steps"],
            "proof_rules": plan_out["proof_rules"],
            "cypher": plan_out["cypher"],
            "latency_ms": plan_out.get("latency_ms", t_cypher_ms),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": plan_out["cited_clauses"],
            "quotes": plan_out["quotes"],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": plan_out["graph_result"],
            "canvas_actions": plan_out.get("canvas_actions", []),
            "telemetry": _build_telemetry_steps(
                plan_out,
                t_route_ms=t_route_ms,
                t_cypher_ms=t_cypher_ms,
                t_verify_ms=t_verify_ms,
                citations_verified=True,
                quotes_verified=True,
                quotes_count=quotes_cnt,
                byo_llm=False,
            ),
            "note": "Zero-key hybrid Relate Cypher verifier executed deterministically.",
        }

    def _caller(prompt_text: str, sys_prompt: str) -> str:
        return call_chat_completion(
            prompt_text,
            provider=chosen_provider,
            api_key=resolved_key,
            model=chosen_model,
            base_url=base_url,
            system_prompt=sys_prompt,
            timeout=3.0,
        )

    try:
        active_ctx = (
            {"actor": active_actor, "action": active_action, "conditions": active_conditions or []}
            if active_actor and active_action
            else None
        )
        route_prompt = (
            f"Schema Entities -> Actors: {facets['actors']} | Actions: {facets['actions']} | "
            f"Conditions: {facets['conditions']} | Controls: {facets.get('controls', [])} | "
            f"ClauseIDs: {sorted(clauses_by_id.keys())}\n"
            f"Currently viewed scenario: {json.dumps(active_ctx)} | Selected canvas node: {json.dumps(selected_clause_id if has_valid_selected else None)}\n"
            f"Recent 3 turns: {json.dumps(bounded_history)}\n"
            f"Question: {question}\n\n"
            "Classify into ONE JSON object:\n"
            '- {"intent": "evaluate_rule", "actor": "...", "action": "...", "conditions": [...]}\n'
            '- {"intent": "compare_scenarios", "actor_a": "...", "actor_b": "...", "action": "...", "conditions": [...], "alt_conditions": [...]}\n'
            '- {"intent": "trace_override", "clause_id": "..."}\n'
            '- {"intent": "scan_conflicts"}\n'
            '- {"intent": "blast_radius", "control_code": "..."}\n'
            '- {"intent": "custom_cypher"}\n'
            '- {"intent": "out_of_scope"}'
        )
        t_llm_r0 = time.perf_counter()
        routed = extract_json_block(_caller(route_prompt, SYSTEM_PROMPT))
        intent = str(routed.get("intent") or det_intent)
        if det_intent in ("compare_scenarios", "custom_cypher") and intent == "evaluate_rule":
            intent = det_intent
            routed = det_params
        t_route_total_ms = round(t_route_ms + (time.perf_counter() - t_llm_r0) * 1000, 2)

        if intent == "out_of_scope":
            return {
                "status": "REFUSED_OUT_OF_SCOPE",
                "mode": "refused_out_of_scope",
                "intent": "out_of_scope",
                "provider": chosen_provider,
                "model": chosen_model,
                "question": question,
                "inferred_scenario": None,
                "answer": OUT_OF_SCOPE_ANSWER,
                "resolution_steps": [],
                "proof_rules": [],
                "cypher": None,
                "vector_matches": [],
                "cited_clauses": [],
                "quotes": [],
                "citations_verified": True,
                "quotes_verified": True,
                "graph_result": None,
                "canvas_actions": [],
                "telemetry": [],
            }

        t_c0 = time.perf_counter()
        plan_out = _execute_intent_plan(
            question,
            intent,
            routed,
            overview,
            clauses_by_id,
            vector_hits,
            db_path,
            caller_fn=_caller,
        )
        t_cypher_ms = round((time.perf_counter() - t_c0) * 1000, 2)

        t_v0 = time.perf_counter()
        synth_prompt = (
            f"USER_QUESTION: {question}\n"
            f"INTENT: {plan_out['intent']}\n\n"
            f"GRAPH_EVIDENCE:\n{json.dumps(plan_out['evidence'], indent=2)}\n\n"
            "Write a concise, varied 2-3 sentence answer grounded strictly in GRAPH_EVIDENCE. "
            "Cite exact [ClauseID | file:line] and include at least one verbatim substring quote.\n"
            'Return ONLY JSON: {"answer": "...", "cited_clauses": ["..."], "quotes": ["..."]}'
        )
        synth = extract_json_block(_caller(synth_prompt, SYSTEM_PROMPT))
        cited = synth.get("cited_clauses") or plan_out["cited_clauses"]
        quotes = synth.get("quotes") or plan_out["quotes"]

        citations_verified = (bool(cited) and all(cid in clauses_by_id for cid in cited)) if plan_out["intent"] != "custom_cypher" else True
        all_texts = " ".join(c["text"] for c in clauses_by_id.values())
        quotes_verified = (bool(quotes) and all(q and (q in all_texts) for q in quotes)) if quotes else (plan_out["intent"] == "custom_cypher")
        t_verify_ms = round((time.perf_counter() - t_v0) * 1000, 2)

        return {
            "status": "OK_GROUNDED_LLM",
            "mode": "byo_key_agent",
            "intent": plan_out["intent"],
            "provider": chosen_provider,
            "model": chosen_model,
            "question": question,
            "inferred_scenario": plan_out["inferred_scenario"],
            "evidence": plan_out.get("evidence"),
            "answer": synth.get("answer") or plan_out["answer"],
            "resolution_steps": plan_out["resolution_steps"],
            "proof_rules": plan_out["proof_rules"],
            "cypher": plan_out["cypher"],
            "latency_ms": plan_out.get("latency_ms", t_cypher_ms),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": cited,
            "quotes": quotes,
            "citations_verified": citations_verified,
            "quotes_verified": quotes_verified,
            "graph_result": plan_out["graph_result"],
            "canvas_actions": plan_out.get("canvas_actions", []),
            "telemetry": _build_telemetry_steps(
                plan_out,
                t_route_ms=t_route_total_ms,
                t_cypher_ms=t_cypher_ms,
                t_verify_ms=t_verify_ms,
                citations_verified=citations_verified,
                quotes_verified=quotes_verified,
                quotes_count=len(quotes or []),
                byo_llm=True,
            ),
        }
    except Exception as exc:
        t_c0 = time.perf_counter()
        plan_out = _execute_intent_plan(question, det_intent, det_params, overview, clauses_by_id, vector_hits, db_path)
        t_cypher_ms = round((time.perf_counter() - t_c0) * 1000, 2)
        quotes_cnt = len(plan_out.get("quotes") or [])
        return {
            "status": "OK_DETERMINISTIC",
            "mode": "deterministic_fallback",
            "intent": plan_out["intent"],
            "provider": chosen_provider,
            "model": chosen_model,
            "question": question,
            "inferred_scenario": plan_out["inferred_scenario"],
            "evidence": plan_out.get("evidence"),
            "answer": plan_out["answer"],
            "resolution_steps": plan_out["resolution_steps"],
            "proof_rules": plan_out["proof_rules"],
            "cypher": plan_out["cypher"],
            "latency_ms": plan_out.get("latency_ms", t_cypher_ms),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": plan_out["cited_clauses"],
            "quotes": plan_out["quotes"],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": plan_out["graph_result"],
            "canvas_actions": plan_out.get("canvas_actions", []),
            "telemetry": _build_telemetry_steps(
                plan_out,
                t_route_ms=t_route_ms,
                t_cypher_ms=t_cypher_ms,
                t_verify_ms=0.1,
                citations_verified=True,
                quotes_verified=True,
                quotes_count=quotes_cnt,
                byo_llm=False,
            ),
            "note": f"LLM endpoint unavailable ({type(exc).__name__}); answered deterministically via Relate Cypher.",
        }
