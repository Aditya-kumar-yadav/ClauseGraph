"""Optional BYO-API-Key AI Policy Reviewer with verbatim quote and clause verification."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH
from clausegraph.graph_engine import evaluate_scenario, get_graph_overview


def _extract_json_block(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError(f"Model response did not contain valid JSON: {text[:240]}")
    return json.loads(match.group(0))


def _call_openai(prompt: str, api_key: str, model: str, base_url: str | None = None) -> str:
    payload = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": "You are a strict compliance auditor. Return valid JSON only."},
            {"role": "user", "content": prompt},
        ],
    }
    endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        endpoint,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        data=json.dumps(payload).encode("utf-8"),
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["choices"][0]["message"]["content"]


def _call_anthropic(prompt: str, api_key: str, model: str) -> str:
    payload = {
        "model": model,
        "max_tokens": 1200,
        "messages": [{"role": "user", "content": prompt}],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        method="POST",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        data=json.dumps(payload).encode("utf-8"),
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return next(b["text"] for b in body.get("content", []) if b.get("type") == "text")


def _call_gemini(prompt: str, api_key: str, model: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }
    req = urllib.request.Request(
        url,
        method="POST",
        headers={"Content-Type": "application/json"},
        data=json.dumps(payload).encode("utf-8"),
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["candidates"][0]["content"]["parts"][0]["text"]


def _resolve_provider_key(
    provider: str | None,
    api_key: str | None,
    model: str | None,
) -> tuple[str, str, str, str | None]:
    chosen = (provider or os.getenv("CLAUSEGRAPH_LLM_PROVIDER") or "openai").strip().lower()
    if chosen in ("openai", "openai_compatible", "custom"):
        key = (api_key or os.getenv("OPENAI_API_KEY") or "").strip()
        mdl = (model or os.getenv("OPENAI_MODEL") or "gpt-4o-mini").strip()
        base_url = (os.getenv("OPENAI_BASE_URL") or "").strip() or None
        return "openai", key, mdl, base_url
    if chosen == "gemini":
        key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        mdl = (model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
        return chosen, key, mdl, None
    if chosen == "anthropic":
        key = (api_key or os.getenv("ANTHROPIC_API_KEY") or "").strip()
        mdl = (model or os.getenv("ANTHROPIC_MODEL") or "claude-3-5-sonnet-latest").strip()
        return chosen, key, mdl, None
    raise ValueError(f"Unsupported provider '{chosen}'. Use openai, gemini, or anthropic.")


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


def ask_policy_agent(
    question: str,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Answer a natural-language policy question using Relate graph ground truth + optional BYO LLM."""
    overview = get_graph_overview(db_path)
    facets = overview["facets"]
    clauses_by_id = {
        n["id"]: n for n in overview["nodes"] if n["type"] == "Clause"
    }

    chosen_provider, resolved_key, chosen_model, base_url = _resolve_provider_key(provider, api_key, model)
    vector_hits = vector_search_clauses(question, top_k=5, db_path=db_path)

    if not resolved_key:
        matched_actor, matched_action, matched_conds = _infer_scenario_without_key(
            question, facets, overview=overview, vector_hits=vector_hits
        )
        graph_res = evaluate_scenario(matched_actor, matched_action, matched_conds, db_path=db_path)
        return {
            "mode": "deterministic_no_key",
            "provider": chosen_provider,
            "model": None,
            "question": question,
            "inferred_scenario": {
                "actor": matched_actor,
                "action": matched_action,
                "conditions": matched_conds,
            },
            "answer": _synthesize_grounded_answer(question, graph_res, vector_hits),
            "resolution_steps": _build_resolution_steps(graph_res),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": [c["id"] for c in graph_res["winning_clauses"]],
            "quotes": [c["text"] for c in graph_res["winning_clauses"]],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": graph_res,
            "note": "Zero-key hybrid Vector + Relate Cypher solver mapped your question deterministically.",
        }

    try:
        # Step 1: Ask the LLM to map the question to exact graph facets.
        parse_prompt = (
            f"Map the user's policy question to exact graph entities.\n"
            f"Available Actors: {facets['actors']}\n"
            f"Available Actions: {facets['actions']}\n"
            f"Available Conditions: {facets['conditions']}\n\n"
            f"Question: {question}\n\n"
            'Return ONLY JSON: {"actor": "<exact actor>", "action": "<exact action>", "conditions": ["<exact conditions>"]}'
        )

        caller = {
            "openai": lambda p, k, m: _call_openai(p, k, m, base_url=base_url),
            "gemini": _call_gemini,
            "anthropic": _call_anthropic,
        }[chosen_provider]

        parsed = _extract_json_block(caller(parse_prompt, resolved_key, chosen_model))
        actor = parsed.get("actor", facets["actors"][0])
        action = parsed.get("action", facets["actions"][0])
        conditions = [c for c in parsed.get("conditions", []) if c in facets["conditions"]]

        graph_res = evaluate_scenario(actor, action, conditions, db_path=db_path)

        # Step 2: Ask the LLM to synthesize a grounded explanation using ONLY the Relate graph output.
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
            "vector_top_hits": [
                {"id": h["id"], "score": round(h["score"], 3), "effect": h["effect"]}
                for h in vector_hits["top_hits"][:3]
            ],
        }

        synth_prompt = (
            f"Question: {question}\n\n"
            f"Relate Graph Verdict & Evidence:\n{json.dumps(evidence_bundle, indent=2)}\n\n"
            "Explain the verdict concisely in 2-3 sentences. You MUST only cite clause IDs from the evidence "
            "and include at least one exact verbatim substring quote from a clause's `text` field.\n"
            'Return ONLY JSON: {"answer": "...", "cited_clauses": ["..."], "quotes": ["..."]}'
        )

        synth = _extract_json_block(caller(synth_prompt, resolved_key, chosen_model))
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
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": cited,
            "quotes": quotes,
            "citations_verified": citations_verified,
            "quotes_verified": quotes_verified,
            "graph_result": graph_res,
        }
    except Exception as exc:
        matched_actor, matched_action, matched_conds = _infer_scenario_without_key(
            question, facets, overview=overview, vector_hits=vector_hits
        )
        graph_res = evaluate_scenario(matched_actor, matched_action, matched_conds, db_path=db_path)
        return {
            "mode": "deterministic_fallback",
            "provider": chosen_provider,
            "model": chosen_model,
            "question": question,
            "inferred_scenario": {
                "actor": matched_actor,
                "action": matched_action,
                "conditions": matched_conds,
            },
            "answer": _synthesize_grounded_answer(question, graph_res, vector_hits),
            "resolution_steps": _build_resolution_steps(graph_res),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": [c["id"] for c in graph_res["winning_clauses"]],
            "quotes": [c["text"] for c in graph_res["winning_clauses"]],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": graph_res,
            "note": f"LLM endpoint unavailable ({type(exc).__name__}); answered deterministically via Relate Cypher.",
        }
