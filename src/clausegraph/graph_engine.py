"""Multi-hop Relate Cypher graph reasoning, conflict scanning, and RAG comparison."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import relate

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH, fetch_rows, open_readonly_db


def get_graph_overview(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Return full graph nodes, edges, and schema facets for UI visualization."""
    with open_readonly_db(db_path) as db:
        doc_rows = fetch_rows(
            db.execute(
                "MATCH (d:Document) RETURN d.id AS id, d.title AS label, d.domain AS domain, "
                "d.version AS version, d.file_name AS file_name ORDER BY d.id"
            )
        )
        clause_rows = fetch_rows(
            db.execute(
                "MATCH (c:Clause) RETURN c.id AS id, c.title AS label, c.text AS text, "
                "c.effect AS effect, c.priority AS priority, c.doc_id AS doc_id, "
                "c.doc_title AS doc_title, c.section AS section, c.file_name AS file_name, "
                "c.line_ref AS line_ref ORDER BY c.id"
            )
        )
        actor_rows = fetch_rows(db.execute("MATCH (a:Actor) RETURN a.name AS name ORDER BY a.name"))
        action_rows = fetch_rows(db.execute("MATCH (act:Action) RETURN act.name AS name ORDER BY act.name"))
        cond_rows = fetch_rows(db.execute("MATCH (k:Condition) RETURN k.name AS name ORDER BY k.name"))
        ctrl_rows = fetch_rows(
            db.execute("MATCH (c:Control) RETURN c.code AS code, c.framework AS framework ORDER BY c.code")
        )

        edge_rows = fetch_rows(
            db.execute(
                """
                MATCH (s)-[r]->(t)
                RETURN coalesce(s.id, s.name, s.code) AS source,
                       labels(s)[0] AS source_type,
                       type(r) AS rel_type,
                       r.reason AS reason,
                       coalesce(t.id, t.name, t.code) AS target,
                       labels(t)[0] AS target_type
                """
            )
        )

    nodes: list[dict[str, Any]] = []
    for d in doc_rows:
        nodes.append({"id": d["id"], "label": d["label"], "type": "Document", **d})
    for c in clause_rows:
        nodes.append({"id": c["id"], "label": f"{c['id']}: {c['label']}", "type": "Clause", **c})
    for a in actor_rows:
        nodes.append({"id": a["name"], "label": a["name"], "type": "Actor"})
    for act in action_rows:
        nodes.append({"id": act["name"], "label": act["name"], "type": "Action"})
    for k in cond_rows:
        nodes.append({"id": k["name"], "label": k["name"], "type": "Condition"})
    for ctrl in ctrl_rows:
        nodes.append({"id": ctrl["code"], "label": ctrl["code"], "type": "Control", **ctrl})

    edges = [
        {
            "id": f"{e['source']}--{e['rel_type']}-->{e['target']}",
            "source": e["source"],
            "target": e["target"],
            "type": e["rel_type"],
            "reason": e.get("reason") or "",
        }
        for e in edge_rows
    ]

    return {
        "nodes": nodes,
        "edges": edges,
        "stats": {
            "nodes": len(nodes),
            "edges": len(edges),
            "documents": len(doc_rows),
            "clauses": len(clause_rows),
        },
        "facets": {
            "actors": [a["name"] for a in actor_rows],
            "actions": [act["name"] for act in action_rows],
            "conditions": [k["name"] for k in cond_rows],
            "controls": [c["code"] for c in ctrl_rows],
        },
    }


def _find_cycles_for_ids(db: relate.Database, clause_ids: set[str]) -> list[list[str]]:
    """Detect any OVERRIDES cycles whose nodes are all active in the current scenario."""
    if not clause_ids:
        return []
    cycle_rows = fetch_rows(
        db.execute(
            """
            MATCH p = (c:Clause)-[:OVERRIDES*2..6]->(c)
            WHERE ALL(n IN nodes(p) WHERE n.id IN $active_ids)
            RETURN [n IN nodes(p) | n.id] AS cycle_ids
            """,
            {"active_ids": sorted(clause_ids)},
        )
    )
    seen: set[tuple[str, ...]] = set()
    cycles: list[list[str]] = []
    for row in cycle_rows:
        ids = row["cycle_ids"]
        canonical = tuple(sorted(set(ids)))
        if canonical not in seen:
            seen.add(canonical)
            cycles.append(ids)
    return cycles


def evaluate_scenario(
    actor: str,
    action: str,
    conditions: list[str] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Evaluate a deterministic policy verdict using multi-hop Relate Cypher traversal."""
    t0 = time.perf_counter()
    active_conditions = set(conditions or [])

    cypher = """
    MATCH (c:Clause)-[:APPLIES_TO]->(a:Actor {name: $actor}),
          (c)-[:GOVERNS]->(act:Action {name: $action})
    OPTIONAL MATCH (c)-[:TRIGGERED_BY]->(trig:Condition)
    OPTIONAL MATCH (c)-[:REQUIRES]->(req:Condition)
    OPTIONAL MATCH (c)-[:UNLESS]->(unl:Condition)
    OPTIONAL MATCH (c)-[:EXEMPTS]->(ex:Actor {name: $actor})
    OPTIONAL MATCH (c)-[:SATISFIES]->(ctrl:Control)
    OPTIONAL MATCH (c)-[ov:OVERRIDES]->(target:Clause)
    RETURN c.id AS id, c.title AS title, c.text AS text, c.effect AS effect,
           c.priority AS priority, c.doc_id AS doc_id, c.doc_title AS doc_title,
           c.section AS section, c.file_name AS file_name, c.line_ref AS line_ref,
           collect(DISTINCT trig.name) AS triggered_by,
           collect(DISTINCT req.name) AS requires,
           collect(DISTINCT unl.name) AS unless_conds,
           count(DISTINCT ex) > 0 AS is_exempt,
           collect(DISTINCT ctrl.code) AS controls,
           collect(DISTINCT {target: target.id, target_file: target.file_name, target_line: target.line_ref, reason: ov.reason}) AS overrides
    ORDER BY c.priority DESC, c.id ASC
    """

    with open_readonly_db(db_path) as db:
        raw_clauses = fetch_rows(db.execute(cypher, {"actor": actor, "action": action}))
        if not raw_clauses:
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            return {
                "verdict": "NO_MATCH",
                "summary": f"No policy clauses govern actor '{actor}' performing '{action}'.",
                "actor": actor,
                "action": action,
                "conditions": sorted(active_conditions),
                "active_clauses": [],
                "override_chain": [],
                "winning_clauses": [],
                "missing_conditions": [],
                "blind_spots": [f"No explicit coverage in graph for ({actor}, {action})."],
                "highlighted_nodes": [actor, action],
                "highlighted_edges": [],
                "cypher": cypher.strip(),
                "latency_ms": latency_ms,
            }

        # Filter to clauses whose TRIGGERED_BY conditions are satisfied in this scenario.
        active_clauses: list[dict[str, Any]] = []
        inactive_clauses: list[dict[str, Any]] = []
        for c in raw_clauses:
            c["overrides"] = [o for o in c["overrides"] if o.get("target")]
            trig = set(c["triggered_by"])
            if trig.issubset(active_conditions):
                active_clauses.append(c)
            else:
                c["missing_triggers"] = sorted(trig - active_conditions)
                inactive_clauses.append(c)

        active_ids = {c["id"] for c in active_clauses}
        cycles = _find_cycles_for_ids(db, active_ids)

    # Disarm any active DENY clause whose UNLESS escape hatch is fully satisfied.
    lifted_clauses: list[dict[str, Any]] = []
    effective_clauses: list[dict[str, Any]] = []
    for c in active_clauses:
        unless = set(c["unless_conds"])
        if c["effect"] == "DENY" and unless and unless.issubset(active_conditions):
            lifted_clauses.append(c)
        else:
            effective_clauses.append(c)

    effective_ids = {c["id"] for c in effective_clauses}

    # Build override chains among effective clauses.
    superseded_ids: set[str] = set()
    override_chain: list[dict[str, Any]] = []
    for c in effective_clauses:
        for ov in c["overrides"]:
            if ov["target"] in effective_ids or ov["target"] in {lc["id"] for lc in lifted_clauses}:
                superseded_ids.add(ov["target"])
                override_chain.append(
                    {
                        "from": c["id"],
                        "to": ov["target"],
                        "reason": ov["reason"],
                        "from_ref": f"{c['file_name']}:{c['line_ref']}",
                        "to_ref": f"{ov.get('target_file', '')}:{ov.get('target_line', '')}".strip(":"),
                    }
                )

    # Also record lifted override links for transparency.
    for lc in lifted_clauses:
        for ov in lc["overrides"]:
            override_chain.append(
                {
                    "from": lc["id"],
                    "to": ov["target"],
                    "reason": f"Exception satisfied ({', '.join(lc['unless_conds'])}): prohibition lifted",
                    "from_ref": f"{lc['file_name']}:{lc['line_ref']}",
                    "to_ref": f"{ov.get('target_file', '')}:{ov.get('target_line', '')}".strip(":"),
                }
            )

    surviving = [c for c in effective_clauses if c["id"] not in superseded_ids]
    blind_spots: list[str] = []

    if cycles:
        verdict = "AMBIGUOUS_CONFLICT"
        summary = f"Circular override deadlock detected across clauses: {' -> '.join(cycles[0])}."
        blind_spots.append(f"Circular OVERRIDES loop prevents deterministic precedence: {' -> '.join(cycles[0])}.")
        winning = surviving or active_clauses
        missing_conditions: list[str] = []
    elif not surviving and lifted_clauses:
        verdict = "ALLOWED"
        lifted = lifted_clauses[0]
        cond_note = ", ".join(lifted["unless_conds"])
        summary = (
            f"Exception satisfied ({cond_note}); prohibition in [{lifted['id']}] "
            f"({lifted['file_name']} {lifted['line_ref']}) lifted."
        )
        winning = lifted_clauses
        missing_conditions = []
    elif not surviving:
        verdict = "NO_MATCH"
        summary = "All matching clauses had unmet trigger conditions."
        winning = []
        missing_conditions = []
    else:
        denies = [c for c in surviving if c["effect"] == "DENY"]
        allows = [c for c in surviving if c["effect"] in ("ALLOW", "REQUIRE")]

        if denies and allows:
            verdict = "AMBIGUOUS_CONFLICT"
            c_names = ", ".join(c["id"] for c in surviving)
            summary = (
                f"Unresolved cross-document conflict between active clauses ({c_names}) "
                f"for ({actor}, {action}) with no OVERRIDES precedence edge."
            )
            blind_spots.append(
                "Conflicting clauses exist across documents without an explicit OVERRIDES relationship."
            )
            winning = surviving
            missing_conditions = []
        elif denies:
            verdict = "DENIED"
            top_deny = denies[0]
            missing_unless = sorted(set(top_deny["unless_conds"]) - active_conditions)
            unless_note = f" (unless {', '.join(missing_unless)} is satisfied)" if missing_unless else ""
            summary = (
                f"Blocked by [{top_deny['id']}] ({top_deny['file_name']} {top_deny['line_ref']}): "
                f"{top_deny['title']}{unless_note}."
            )
            winning = denies
            missing_conditions = missing_unless
        else:
            # ALLOW / REQUIRE winning clause(s)
            satisfied_allows = [c for c in allows if set(c["requires"]).issubset(active_conditions)]
            unsatisfied_allows = [c for c in allows if not set(c["requires"]).issubset(active_conditions)]

            if satisfied_allows and unsatisfied_allows:
                verdict = "AMBIGUOUS_CONFLICT"
                missing_set: set[str] = set()
                for c in unsatisfied_allows:
                    missing_set.update(set(c["requires"]) - active_conditions)
                missing_conditions = sorted(missing_set)
                winning = allows
                summary = (
                    f"Cross-document precondition conflict: [{satisfied_allows[0]['id']}] permits the action, "
                    f"while [{unsatisfied_allows[0]['id']}] still requires {', '.join(missing_conditions)}."
                )
                blind_spots.append(
                    "Two active ALLOW/REQUIRE clauses impose different mandatory conditions without an OVERRIDES edge."
                )
            else:
                missing_set = set()
                for c in allows:
                    missing_set.update(set(c["requires"]) - active_conditions)
                missing_conditions = sorted(missing_set)
                winning = allows
                if missing_conditions:
                    verdict = "DENIED"
                    summary = (
                        f"Conditional permission [{allows[0]['id']}] cannot be granted; "
                        f"missing required condition(s): {', '.join(missing_conditions)}."
                    )
                else:
                    verdict = "ALLOWED"
                    summary = (
                        f"Permitted under [{allows[0]['id']}] ({allows[0]['file_name']} {allows[0]['line_ref']})."
                    )
                    if any(c["is_exempt"] for c in allows):
                        blind_spots.append(
                            f"[{allows[0]['id']}] grants an actor exemption without dual-control/CISO sign-off."
                        )

    if inactive_clauses:
        blind_spots.append(
            f"{len(inactive_clauses)} clause(s) did not trigger due to inactive context flags: "
            + ", ".join(f"{c['id']} (needs {', '.join(c['missing_triggers'])})" for c in inactive_clauses)
        )

    highlighted_nodes: set[str] = {actor, action}
    highlighted_edges: set[str] = set()
    for c in active_clauses:
        highlighted_nodes.add(c["id"])
        highlighted_nodes.add(c["doc_id"])
        highlighted_edges.add(f"{c['doc_id']}--CONTAINS-->{c['id']}")
        highlighted_edges.add(f"{c['id']}--APPLIES_TO-->{actor}")
        highlighted_edges.add(f"{c['id']}--GOVERNS-->{action}")
        for cond in c["requires"]:
            highlighted_nodes.add(cond)
            highlighted_edges.add(f"{c['id']}--REQUIRES-->{cond}")
        for cond in c["triggered_by"]:
            highlighted_nodes.add(cond)
            highlighted_edges.add(f"{c['id']}--TRIGGERED_BY-->{cond}")
        for cond in c["unless_conds"]:
            highlighted_nodes.add(cond)
            highlighted_edges.add(f"{c['id']}--UNLESS-->{cond}")
        for ctrl in c["controls"]:
            highlighted_nodes.add(ctrl)
            highlighted_edges.add(f"{c['id']}--SATISFIES-->{ctrl}")
        if c["is_exempt"]:
            highlighted_edges.add(f"{c['id']}--EXEMPTS-->{actor}")
    for ov in override_chain:
        highlighted_nodes.update([ov["from"], ov["to"]])
        highlighted_edges.add(f"{ov['from']}--OVERRIDES-->{ov['to']}")

    latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "verdict": verdict,
        "summary": summary,
        "actor": actor,
        "action": action,
        "conditions": sorted(active_conditions),
        "active_clauses": active_clauses,
        "lifted_clauses": lifted_clauses,
        "override_chain": override_chain,
        "winning_clauses": winning,
        "missing_conditions": missing_conditions,
        "cycles": cycles,
        "blind_spots": blind_spots,
        "highlighted_nodes": sorted(highlighted_nodes),
        "highlighted_edges": sorted(highlighted_edges),
        "cypher": cypher.strip(),
        "latency_ms": latency_ms,
    }


def scan_conflicts_and_cycles(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Scan the entire Relate graph for cross-doc conflicts, override cycles, and exemption loopholes."""
    t0 = time.perf_counter()

    conflict_cypher = """
    MATCH (c1:Clause)-[:APPLIES_TO]->(a:Actor)<-[:APPLIES_TO]-(c2:Clause),
          (c1)-[:GOVERNS]->(act:Action)<-[:GOVERNS]-(c2)
    WHERE c1.id < c2.id
      AND c1.effect <> c2.effect
      AND (c1.effect = 'DENY' OR c2.effect = 'DENY')
      AND NOT EXISTS { MATCH (c1)-[:OVERRIDES*1..5]->(c2) }
      AND NOT EXISTS { MATCH (c2)-[:OVERRIDES*1..5]->(c1) }
    OPTIONAL MATCH (c1)-[:TRIGGERED_BY]->(t1:Condition)
    OPTIONAL MATCH (c2)-[:TRIGGERED_BY]->(t2:Condition)
    RETURN c1.id AS clause_a, c1.effect AS effect_a, c1.doc_title AS doc_a,
           c1.file_name AS file_a, c1.line_ref AS line_a, c1.text AS quote_a,
           c2.id AS clause_b, c2.effect AS effect_b, c2.doc_title AS doc_b,
           c2.file_name AS file_b, c2.line_ref AS line_b, c2.text AS quote_b,
           a.name AS actor, act.name AS action,
           collect(DISTINCT t1.name) AS triggers_a,
           collect(DISTINCT t2.name) AS triggers_b
    ORDER BY actor, action, clause_a
    """

    cycle_cypher = """
    MATCH p = (c:Clause)-[:OVERRIDES*2..6]->(c)
    RETURN [n IN nodes(p) | n.id] AS cycle_ids,
           [n IN nodes(p) | n.file_name + ' ' + n.line_ref] AS refs
    """

    loophole_cypher = """
    MATCH (ex:Clause)-[:EXEMPTS]->(a:Actor),
          (ex)-[:GOVERNS]->(act:Action),
          (base:Clause)-[:APPLIES_TO]->(a),
          (base)-[:GOVERNS]->(act)
    WHERE base.effect = 'DENY' AND ex.id <> base.id
    OPTIONAL MATCH (ex)-[:REQUIRES]->(req:Condition)
    OPTIONAL MATCH (base)-[:SATISFIES]->(ctrl:Control)
    RETURN ex.id AS exempt_clause, ex.title AS exempt_title, ex.text AS exempt_quote,
           ex.file_name AS exempt_file, ex.line_ref AS exempt_line,
           base.id AS base_clause, base.title AS base_title,
           a.name AS actor, act.name AS action,
           collect(DISTINCT req.name) AS required_safeguards,
           collect(DISTINCT ctrl.code) AS impacted_controls
    """

    with open_readonly_db(db_path) as db:
        raw_conflicts = fetch_rows(db.execute(conflict_cypher))
        raw_cycles = fetch_rows(db.execute(cycle_cypher))
        loopholes = fetch_rows(db.execute(loophole_cypher))

    # Deduplicate unordered pair conflicts while grouping shared actor/action.
    conflicts = []
    for row in raw_conflicts:
        # Skip pairs where one clause only triggers under a strict condition that the other doesn't conflict with
        # only if neither is a standing DENY vs standing ALLOW/ALLOW-with-cond. Here both apply cleanly.
        conflicts.append(row)

    seen_cycles: set[tuple[str, ...]] = set()
    cycles = []
    for row in raw_cycles:
        key = tuple(sorted(set(row["cycle_ids"])))
        if key not in seen_cycles:
            seen_cycles.add(key)
            cycles.append(row)

    latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "conflicts": conflicts,
        "cycles": cycles,
        "loopholes": loopholes,
        "counts": {
            "conflicts": len(conflicts),
            "cycles": len(cycles),
            "loopholes": len(loopholes),
        },
        "cypher": {
            "conflicts": conflict_cypher.strip(),
            "cycles": cycle_cypher.strip(),
            "loopholes": loophole_cypher.strip(),
        },
        "latency_ms": latency_ms,
    }


def control_blast_radius(control_code: str, db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Trace every document, clause, actor, and override neighbor linked to a compliance control."""
    t0 = time.perf_counter()
    cypher = """
    MATCH (ctrl:Control {code: $code})<-[:SATISFIES]-(c:Clause)<-[:CONTAINS]-(d:Document)
    OPTIONAL MATCH (c)-[:APPLIES_TO]->(a:Actor)
    OPTIONAL MATCH (c)-[:GOVERNS]->(act:Action)
    OPTIONAL MATCH (c)-[:OVERRIDES*1..3]-(related:Clause)
    RETURN ctrl.code AS control, ctrl.framework AS framework,
           c.id AS clause_id, c.title AS title, c.effect AS effect,
           c.file_name AS file_name, c.line_ref AS line_ref,
           d.id AS doc_id, d.title AS doc_title,
           collect(DISTINCT a.name) AS actors,
           collect(DISTINCT act.name) AS actions,
           collect(DISTINCT related.id) AS override_neighbors
    ORDER BY c.id
    """
    with open_readonly_db(db_path) as db:
        rows = fetch_rows(db.execute(cypher, {"code": control_code}))

    latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "control": control_code,
        "affected_clauses": rows,
        "cypher": cypher.strip(),
        "latency_ms": latency_ms,
    }


def compare_vector_vs_graph(
    question: str,
    actor: str,
    action: str,
    conditions: list[str] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Run flat Relate Vector RAG and multi-hop Relate Graph on the same store and compare."""
    vector_res = vector_search_clauses(question, top_k=4, db_path=db_path)
    graph_res = evaluate_scenario(actor, action, conditions, db_path=db_path)

    agreement = vector_res["naive_verdict"] == graph_res["verdict"]
    if agreement:
        diagnosis = "Both Vector RAG and Relate Graph arrived at the same verdict on this query."
    else:
        diagnosis = (
            f"Vector RAG returned {vector_res['naive_verdict']} based on surface text similarity "
            f"(top hit: {vector_res['top_hits'][0]['id'] if vector_res['top_hits'] else 'none'}), "
            f"whereas Relate Graph traversed connected relationships to determine {graph_res['verdict']}."
        )

    return {
        "question": question,
        "agreement": agreement,
        "diagnosis": diagnosis,
        "vector_baseline": vector_res,
        "graph_reasoning": graph_res,
    }


def export_viz_html(
    actor: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> str:
    """Render a dark #0A0A0A Left-to-Right Dagre lineage explorer HTML from Relate entities."""
    import json

    overview = get_graph_overview(db_path)

    if actor:
        clause_ids = {
            e["source"] for e in overview["edges"] if e["target"] == actor and e["type"] in ("APPLIES_TO", "EXEMPTS")
        }
        edges = [
            e for e in overview["edges"]
            if e["source"] in clause_ids or e["target"] in clause_ids
        ]
        node_ids = {e["source"] for e in edges} | {e["target"] for e in edges}
        nodes = [n for n in overview["nodes"] if n["id"] in node_ids]
    else:
        nodes = overview["nodes"]
        edges = overview["edges"]

    payload = json.dumps({"nodes": nodes, "edges": edges, "stats": overview["stats"]})
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ClauseGraph — Full Relate Lineage</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Geist+Mono:wght@400;500;600;700&family=Geist:wght@400;500;600;700&family=Syne:wght@700;800&display=swap" rel="stylesheet" />
  <script src="https://unpkg.com/cytoscape@3.30.2/dist/cytoscape.min.js"></script>
  <script src="https://unpkg.com/dagre@0.8.5/dist/dagre.min.js"></script>
  <script src="https://unpkg.com/cytoscape-dagre@2.5.0/cytoscape-dagre.js"></script>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: #0a0a0a;
      color: #ffffff;
      font-family: "Geist", sans-serif;
      overflow: hidden;
      height: 100vh;
      background-image: radial-gradient(#1f1f24 1px, transparent 1px);
      background-size: 22px 22px;
    }}
    .bar {{
      position: fixed;
      top: 14px;
      left: 14px;
      right: 14px;
      z-index: 20;
      display: flex;
      justify-content: space-between;
      align-items: center;
      pointer-events: none;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .pill-group {{
      pointer-events: auto;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      background: rgba(14, 14, 16, 0.92);
      backdrop-filter: blur(8px);
      border: 1px solid #26262a;
      border-radius: 9px;
      padding: 6px 10px;
    }}
    .title {{ font-family: "Syne", "Geist", sans-serif; font-weight: 800; font-size: 13.5px; letter-spacing: -0.02em; }}
    .meta {{ font-family: "Geist Mono", monospace; font-size: 11px; color: #a1a1aa; }}
    .btn {{
      background: #141417;
      border: 1px solid #2a2a30;
      color: #a1a1aa;
      border-radius: 6px;
      padding: 4px 10px;
      font-size: 11.5px;
      font-weight: 500;
      cursor: pointer;
      text-decoration: none;
    }}
    .btn:hover {{ color: #ffffff; border-color: #52525b; }}
    .btn.active {{ background: #ffffff; color: #09090a; border-color: #ffffff; font-weight: 600; }}
    #cy {{ width: 100vw; height: 100vh; }}
    .inspector {{
      position: fixed;
      left: 14px;
      bottom: 14px;
      max-width: 480px;
      z-index: 20;
      background: rgba(14, 14, 16, 0.94);
      border: 1px solid #3f3f46;
      border-radius: 9px;
      padding: 10px 14px;
      font-size: 12px;
      color: #d4d4d8;
    }}
    .inspector code {{ font-family: "Geist Mono", monospace; color: #ffffff; font-size: 11px; }}
  </style>
</head>
<body>
  <div class="bar">
    <div class="pill-group">
      <a class="btn" href="/">← Back</a>
      <span class="title">ClauseGraph Lineage</span>
      <span class="meta" id="stats"></span>
    </div>
    <div class="pill-group">
      <button class="btn active" data-filter="all">All Nodes</button>
      <button class="btn" data-filter="clauses">Docs &amp; Clauses</button>
      <button class="btn" data-filter="overrides">Overrides Only</button>
      <button class="btn" id="btn-fit">Fit</button>
    </div>
  </div>
  <div id="cy"></div>
  <div id="inspector" class="inspector">
    Hover or click any node card to isolate its connected lineage and reveal edge labels.
  </div>
  <script>
    const RAW = {payload};
    if (typeof cytoscapeDagre !== "undefined") cytoscape.use(cytoscapeDagre);
    document.getElementById("stats").textContent = RAW.nodes.length + " nodes · " + RAW.edges.length + " edges";

    let cy = null;
    function render(filterMode) {{
      let nodes = RAW.nodes;
      let edges = RAW.edges;
      if (filterMode === "clauses") {{
        nodes = RAW.nodes.filter((n) => n.type === "Document" || n.type === "Clause");
        const ids = new Set(nodes.map((n) => n.id));
        edges = RAW.edges.filter((e) => ids.has(e.source) && ids.has(e.target));
      }} else if (filterMode === "overrides") {{
        edges = RAW.edges.filter((e) => e.type === "OVERRIDES");
        const ids = new Set();
        edges.forEach((e) => {{ ids.add(e.source); ids.add(e.target); }});
        nodes = RAW.nodes.filter((n) => ids.has(n.id));
      }}

      const elements = [
        ...nodes.map((n) => ({{
          data: {{
            ...n,
            disp: n.type === "Clause" ? n.id + "\\n" + (n.effect || "") : n.id,
          }},
        }})),
        ...edges.map((e) => ({{ data: e }})),
      ];

      if (cy) cy.destroy();
      cy = cytoscape({{
        container: document.getElementById("cy"),
        elements,
        style: [
          {{
            selector: "node",
            style: {{
              shape: "round-rectangle",
              width: 118,
              height: 36,
              "background-color": "#141414",
              "border-width": 1.4,
              "border-color": "#2e2e34",
              color: "#ffffff",
              label: "data(disp)",
              "font-family": "Geist Mono, monospace",
              "font-size": 9.5,
              "text-wrap": "wrap",
              "text-valign": "center",
              "text-halign": "center",
              padding: "6px",
            }},
          }},
          {{
            selector: 'node[type = "Document"]',
            style: {{ "background-color": "#1c1c20", "border-color": "#52525b", width: 132 }},
          }},
          {{
            selector: "edge",
            style: {{
              width: 1.2,
              "line-color": "#2e2e34",
              "target-arrow-color": "#2e2e34",
              "target-arrow-shape": "triangle",
              "curve-style": "bezier",
              label: "",
              "font-family": "Geist Mono, monospace",
              "font-size": 8.5,
              color: "#ffffff",
              "text-background-color": "#0a0a0a",
              "text-background-opacity": 0.92,
              "text-background-padding": "2px",
            }},
          }},
          {{
            selector: 'edge[type = "OVERRIDES"]',
            style: {{ "line-style": "dashed", "line-color": "#71717a", "target-arrow-color": "#71717a", width: 1.8 }},
          }},
          {{ selector: ".dim", style: {{ opacity: 0.12 }} }},
          {{
            selector: "node.hi",
            style: {{ "border-color": "#ffffff", "border-width": 2, "background-color": "#1b1b1f", opacity: 1 }},
          }},
          {{
            selector: "edge.hi",
            style: {{ label: "data(type)", "line-color": "#ffffff", "target-arrow-color": "#ffffff", width: 2.2, opacity: 1 }},
          }},
        ],
        layout: {{
          name: typeof cytoscapeDagre !== "undefined" ? "dagre" : "breadthfirst",
          rankDir: "LR",
          acyclicer: "greedy",
          nodeSep: 22,
          rankSep: 88,
          edgeSep: 12,
          padding: 40,
          animate: false,
        }},
      }});

      const focusNeighborhood = (node) => {{
        const hood = node.closedNeighborhood();
        cy.elements().addClass("dim").removeClass("hi");
        hood.removeClass("dim").addClass("hi");
        const d = node.data();
        const box = document.getElementById("inspector");
        if (d.type === "Clause") {{
          box.innerHTML = "<code>" + d.id + " · " + (d.file_name || "") + ":" + (d.line_ref || "") + "</code><br>" + (d.text || "");
        }} else {{
          box.innerHTML = "<code>" + d.type + ": " + d.id + "</code> (" + (d.label || d.id) + ")";
        }}
      }};

      cy.on("mouseover", "node", (e) => focusNeighborhood(e.target));
      cy.on("tap", "node", (e) => focusNeighborhood(e.target));
      cy.on("tap", (e) => {{
        if (e.target === cy) cy.elements().removeClass("dim hi");
      }});
      cy.on("mouseover", "edge", (e) => {{
        cy.elements().addClass("dim").removeClass("hi");
        e.target.removeClass("dim").addClass("hi");
        e.target.connectedNodes().removeClass("dim").addClass("hi");
      }});
    }}

    document.querySelectorAll("[data-filter]").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        document.querySelectorAll("[data-filter]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        render(btn.dataset.filter);
      }});
    }});
    document.getElementById("btn-fit").addEventListener("click", () => cy && cy.fit(undefined, 36));
    render("all");
  </script>
</body>
</html>"""
