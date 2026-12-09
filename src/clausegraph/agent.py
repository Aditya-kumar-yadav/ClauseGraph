"""Optional BYO-API-Key AI Policy Reviewer with verbatim quote and clause verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH
from clausegraph.graph_engine import evaluate_scenario, get_graph_overview
from clausegraph.llm_client import call_chat_completion, extract_json_block, resolve_llm_config


def _infer_scenario_without_key(
    question: str,
    facets: dict[str, list[str]],
    overview: dict[str, Any] | None = None,
    vector_hits: dict[str, Any] | None = None,
) -> tuple[str, str, list[str]]:
    """Deterministic keyword + vector-assisted mapper so zero-key NL questions hit the right Cypher parameters."""
    q = question.lower()
    actor_aliases = {
        "Contractor": ["contractor", "freelancer", "external dev", "external"],
        "FullTimeEmployee": ["full-time", "full time", "employee", "staff", "fte", "engineer"],
        "Vendor": ["vendor", "supplier", "third-party", "third party", "service provider"],
        "Subprocessor": ["subprocessor", "sub-processor"],
        "EngineeringLead": ["engineering lead", "eng lead", "on-call", "oncall"],
        "SecurityAuditor": ["auditor", "security auditor"],
        "Organization": ["organization", "organizational", "enterprise", "company", "nist"],
        "Customer": ["customer", "client"],
    }
    action_aliases = {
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

    matched_actor = next(
        (a for a in facets["actors"] if a.lower() in q or any(k in q for k in actor_aliases.get(a, []))),
        None,
    )
    matched_action = next(
        (act for act in facets["actions"] if act.lower() in q or any(k in q for k in action_aliases.get(act, []))),
        None,
    )

    # Vector-assisted fallback for open-ended questions about newly uploaded PDFs/docs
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

    cond_aliases = {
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
    negations = ("expired", "missing", "without", "no ", "not ", "unmasked")
    matched_conds: list[str] = []
    for cond in facets["conditions"]:
        if cond.lower() in q:
            matched_conds.append(cond)
            continue
        for kw in cond_aliases.get(cond, []):
            idx = q.find(kw)
            if idx != -1:
                window = q[max(0, idx - 18) : idx + len(kw) + 18]
                if not any(neg in window for neg in negations):
                    matched_conds.append(cond)
                    break

    return matched_actor, matched_action, matched_conds


def _has_policy_signal(question: str, facets: dict[str, list[str]], clauses_by_id: dict[str, Any]) -> bool:
    """Return True when the prompt mentions an actor, action, condition, clause ID, or policy intent."""
    q = question.lower().strip()
    if len(q) <= 3:
        return False
    if any(cid.lower() in q for cid in clauses_by_id):
        return True
    policy_words = (
        "allow", "allowed", "deny", "denied", "ban", "prohibit", "permit", "can ", "could ",
        "may ", "must", "require", "required", "conflict", "override", "rule", "clause", "policy",
        "contract", "pdf", "document", "file", "summarize", "summary", "explain", "what does",
        "contractor", "vendor", "employee", "engineer", "subprocessor", "auditor", "customer", "organization",
        "pii", "db", "database", "llm", "mfa", "vpn", "soc2", "gdpr", "ciso", "dpa", "encrypt",
        "incident", "risk", "nist", "telemetry", "subcontract", "safeguard", "approval",
    )
    if any(w in q for w in policy_words):
        return True
    return any(x.lower() in q for x in (*facets.get("actors", ()), *facets.get("actions", ()), *facets.get("conditions", ())))


def _build_resolution_steps(graph_res: dict[str, Any]) -> list[str]:
    """Generate actionable problem-solving next steps from the Relate graph verdict."""
    verdict = graph_res.get("verdict")
    missing = graph_res.get("missing_conditions", []) or []
    cycles = graph_res.get("cycles", []) or []
    steps: list[str] = []

    if verdict == "ALLOWED":
        winners = [c["id"] for c in graph_res.get("winning_clauses", [])]
        steps.append(f"All required conditions satisfied ({', '.join(winners) or 'active rule'}).")
    elif verdict == "DENIED":
        if missing:
            steps.append(f"Satisfy missing condition(s): {', '.join(missing)}.")
        else:
            steps.append("Explicit prohibition applies; obtain a formal CISO override addendum.")
        if graph_res.get("override_chain"):
            top_ov = graph_res["override_chain"][0]
            steps.append(f"Note override precedence: {top_ov['from']} supersedes {top_ov['to']}.")
    elif verdict == "AMBIGUOUS_CONFLICT":
        if cycles:
            steps.append(f"Break circular override cycle ({' -> '.join(cycles[0])}) before automating.")
        else:
            steps.append("Add an explicit OVERRIDES edge in policy Markdown to resolve conflicting clauses.")
    else:
        steps.append("Try specifying an actor (Contractor, Vendor, Employee) and action or upload a policy file.")
    return steps


def _synthesize_grounded_answer(
    question: str,
    graph_res: dict[str, Any],
    vector_hits: dict[str, Any] | None = None,
) -> str:
    """Produce a clear multi-sentence AI-style answer strictly grounded in Relate Cypher + vector hits."""
    parts: list[str] = [graph_res.get("summary", "")]

    overrides = graph_res.get("override_chain") or []
    if overrides:
        chain_txt = " → ".join(
            [overrides[0]["from"]] + [ov["to"] for ov in overrides]
        )
        parts.append(f"Precedence path: {chain_txt}.")

    missing = graph_res.get("missing_conditions") or []
    if missing:
        parts.append(f"To satisfy this rule, provide: {', '.join(missing)}.")

    top_hits = (vector_hits or {}).get("top_hits") or []
    q_low = question.lower()
    is_broad = any(w in q_low for w in ("what", "how", "why", "summarize", "explain", "which", "require", "nist", "say"))
    if top_hits and (is_broad or graph_res.get("verdict") == "NO_MATCH"):
        h = top_hits[0]
        excerpt = str(h.get("text") or "").strip()
        if len(excerpt) > 170:
            excerpt = excerpt[:167].rstrip() + "…"
        if excerpt and excerpt not in parts[0]:
            parts.append(f"Closest rule [{h.get('id')}] ({h.get('file_name')} {h.get('line_ref')}): \"{excerpt}\"")

    return " ".join(p for p in parts if p).strip()


def _build_proof_rules(graph_res: dict[str, Any]) -> list[dict[str, Any]]:
    """Build structured clause proof cards (ID, source:line, role, verbatim quote) for UI & API."""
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


def _no_match_payload(
    question: str,
    provider: str,
    model: str | None,
    overview: dict[str, Any],
    error: Exception | None = None,
) -> dict[str, Any]:
    docs = [str(n.get("file_name") or n.get("id")) for n in overview.get("nodes", []) if n.get("type") == "Document"]
    if error is not None:
        docs_count = len(docs)
        clauses_count = int(overview.get("stats", {}).get("clauses", 0))
        q_low = question.lower().strip()
        if any(w in q_low for w in ("site", "clausegraph", "this app", "this tool", "what do", "how does", "help")):
            msg = (
                f"ClauseGraph is a multi-hop policy & contract contradiction debugger powered by Relate by Neo4j. "
                f"Loaded right now: {docs_count} documents and {clauses_count} rules ({', '.join(docs[:4])}). "
                "Ask a permission check, pick a scenario above, or ask \"how to fix this\" when viewing any conflict."
            )
        else:
            msg = (
                f"Ready across {docs_count} documents and {clauses_count} rules ({', '.join(docs[:4])}). "
                "Ask a compliance check, a conflict question, or click one of the prompts below to trace Proof Rules."
            )
    else:
        msg = (
            f"No policy rule matched \"{question.strip()}\" across {', '.join(docs[:4]) or 'the loaded store'}. "
            "Ask a compliance, permission, or document question (for example, Contractor PII export, Vendor DB access, or uploaded PDF rules)."
        )
    return {
        "mode": "relate_guide" if error else "no_policy_match",
        "provider": provider,
        "model": model,
        "question": question,
        "inferred_scenario": None,
        "answer": msg,
        "resolution_steps": [],
        "proof_rules": [],
        "vector_matches": [],
        "cited_clauses": [],
        "quotes": [],
        "citations_verified": True,
        "quotes_verified": True,
        "graph_result": None,
        "suggestions": [
            "How do we resolve the active conflict?",
            "Can a contractor export EU customer PII with manager approval?",
            "Can a SOC2 vendor keep persistent production DB credentials?",
        ] if error else [],
        "note": f"LLM endpoint unavailable ({type(error).__name__}); returned Relate store guidance." if error else None,
    }


def ask_policy_agent(
    question: str,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    active_actor: str | None = None,
    active_action: str | None = None,
    active_conditions: list[str] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Answer any user message via LLM + Relate graph grounding, with deterministic policy fallback."""
    overview = get_graph_overview(db_path)
    facets = overview["facets"]
    clauses_by_id = {n["id"]: n for n in overview["nodes"] if n["type"] == "Clause"}
    docs_summary = [
        {"file": n.get("file_name"), "title": n.get("label")}
        for n in overview.get("nodes", [])
        if n.get("type") == "Document"
    ]

    q_clean = question.strip()
    q_low = q_clean.lower()
    active_followup = bool(
        active_actor
        and active_action
        and any(w in q_low for w in ("fix", "solve", "resolve", "this", "why", "explain", "conflict", "denied", "allow", "missing"))
    )
    has_signal = _has_policy_signal(q_clean, facets, clauses_by_id) or active_followup
    chosen_provider, resolved_key, chosen_model, base_url = resolve_llm_config(provider, api_key, model)
    vector_hits = vector_search_clauses(question, top_k=5, db_path=db_path)

    def _deterministic_response(mode_name: str, mdl_name: str | None, note_txt: str) -> dict[str, Any]:
        if active_followup and active_actor and active_action:
            matched_actor = active_actor
            matched_action = active_action
            matched_conds = list(active_conditions or [])
        else:
            matched_actor, matched_action, matched_conds = _infer_scenario_without_key(
                question, facets, overview=overview, vector_hits=vector_hits
            )
        graph_res = evaluate_scenario(matched_actor, matched_action, matched_conds, db_path=db_path)
        return {
            "mode": mode_name,
            "provider": chosen_provider,
            "model": mdl_name,
            "question": question,
            "inferred_scenario": {
                "actor": matched_actor,
                "action": matched_action,
                "conditions": matched_conds,
            },
            "answer": _synthesize_grounded_answer(question, graph_res, vector_hits),
            "resolution_steps": _build_resolution_steps(graph_res),
            "proof_rules": _build_proof_rules(graph_res),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": [c["id"] for c in graph_res["winning_clauses"]],
            "quotes": [c["text"] for c in graph_res["winning_clauses"]],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": graph_res,
            "note": note_txt,
        }

    if not resolved_key:
        if not has_signal:
            return _no_match_payload(question, chosen_provider, None, overview)
        return _deterministic_response(
            "deterministic_no_key",
            None,
            "Zero-key hybrid Vector + Relate Cypher solver mapped your question deterministically.",
        )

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
        top_vec = [
            {"id": h["id"], "file": h.get("file_name"), "effect": h.get("effect"), "text": h.get("text", "")[:220]}
            for h in vector_hits.get("top_hits", [])[:4]
        ]
        active_ctx = (
            {"actor": active_actor, "action": active_action, "conditions": active_conditions or []}
            if active_actor and active_action
            else None
        )
        route_prompt = (
            f"Loaded documents ({overview['stats'].get('clauses', 0)} rules): {json.dumps(docs_summary)}\n"
            f"Currently viewed graph scenario: {json.dumps(active_ctx)}\n"
            f"Graph Actors: {facets['actors']}\n"
            f"Graph Actions: {facets['actions']}\n"
            f"Graph Conditions: {facets['conditions']}\n"
            f"Top vector snippets: {json.dumps(top_vec)}\n\n"
            f"User message: {question}\n\n"
            "Decide intent:\n"
            '- If conversational/general chat OR answerable without running a specific (actor, action) permission check, '
            'return JSON: {"intent": "chat", "answer": "<helpful, concise response grounded in loaded docs when relevant>"}\n'
            '- If it asks about a policy/permission/conflict/safeguard (or refers to "this" currently viewed scenario), return JSON: '
            '{"intent": "policy", "actor": "<exact actor>", "action": "<exact action>", "conditions": ["<exact conditions>"]}'
        )

        parsed = extract_json_block(
            _caller(route_prompt, "You are ClauseGraph AI, an intelligent legal & security policy assistant. Return valid JSON only.")
        )

        if parsed.get("intent") == "chat" or (parsed.get("answer") and not parsed.get("actor")):
            return {
                "mode": "byo_key_agent",
                "provider": chosen_provider,
                "model": chosen_model,
                "question": question,
                "inferred_scenario": None,
                "answer": str(parsed.get("answer") or "").strip(),
                "resolution_steps": [],
                "vector_matches": [],
                "cited_clauses": [],
                "quotes": [],
                "citations_verified": True,
                "quotes_verified": True,
                "graph_result": None,
            }

        actor = parsed.get("actor") if parsed.get("actor") in facets["actors"] else facets["actors"][0]
        action = parsed.get("action") if parsed.get("action") in facets["actions"] else facets["actions"][0]
        conditions = [c for c in parsed.get("conditions", []) if c in facets["conditions"]]

        graph_res = evaluate_scenario(actor, action, conditions, db_path=db_path)

        evidence_bundle = {
            "verdict": graph_res["verdict"],
            "summary": graph_res["summary"],
            "override_chain": graph_res["override_chain"],
            "missing_conditions": graph_res["missing_conditions"],
            "blind_spots": graph_res["blind_spots"],
            "clauses": [
                {
                    "id": c["id"],
                    "doc_title": c["doc_title"],
                    "line_ref": c["line_ref"],
                    "effect": c["effect"],
                    "text": c["text"],
                }
                for c in graph_res["active_clauses"]
            ],
            "vector_top_hits": top_vec[:3],
        }

        synth_prompt = (
            f"Question: {question}\n\n"
            f"Relate Graph Verdict & Evidence:\n{json.dumps(evidence_bundle, indent=2)}\n\n"
            "Explain the verdict clearly and concisely in 2-3 sentences. Cite only clause IDs from the evidence "
            "and include at least one verbatim quote from a clause's `text` field.\n"
            'Return ONLY JSON: {"answer": "...", "cited_clauses": ["..."], "quotes": ["..."]}'
        )

        synth = extract_json_block(
            _caller(synth_prompt, "You are a strict compliance auditor. Return valid JSON only.")
        )
        cited = synth.get("cited_clauses", [])
        quotes = synth.get("quotes", [])

        citations_verified = bool(cited) and all(cid in clauses_by_id for cid in cited)
        all_texts = " ".join(c["text"] for c in clauses_by_id.values())
        quotes_verified = bool(quotes) and all(q and (q in all_texts) for q in quotes)

        return {
            "mode": "byo_key_agent",
            "provider": chosen_provider,
            "model": chosen_model,
            "question": question,
            "inferred_scenario": {"actor": actor, "action": action, "conditions": conditions},
            "answer": synth.get("answer", graph_res["summary"]),
            "resolution_steps": _build_resolution_steps(graph_res),
            "proof_rules": _build_proof_rules(graph_res),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": cited,
            "quotes": quotes,
            "citations_verified": citations_verified,
            "quotes_verified": quotes_verified,
            "graph_result": graph_res,
        }
    except Exception as exc:
        if not has_signal:
            return _no_match_payload(question, chosen_provider, chosen_model, overview, error=exc)
        return _deterministic_response(
            "deterministic_fallback",
            chosen_model,
            f"LLM endpoint unavailable ({type(exc).__name__}); answered deterministically via Relate Cypher.",
        )
