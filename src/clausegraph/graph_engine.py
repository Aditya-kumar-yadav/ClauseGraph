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
    """Render a dark #0A0A0A 60fps force-directed Relate lineage explorer with animated particles."""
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
  <script src="https://unpkg.com/force-graph"></script>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: #08090c;
      color: #ffffff;
      font-family: "Geist", system-ui, sans-serif;
      overflow: hidden;
      height: 100vh;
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
      background: rgba(14, 15, 19, 0.9);
      backdrop-filter: blur(12px);
      border: 1px solid #262833;
      border-radius: 10px;
      padding: 6px 10px;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.45);
    }}
    .title {{ font-family: "Syne", "Geist", sans-serif; font-weight: 800; font-size: 13.5px; letter-spacing: -0.02em; }}
    .meta {{ font-family: "Geist Mono", monospace; font-size: 11px; color: #a1a1aa; }}
    .search-in {{
      background: #090a0e;
      border: 1px solid #2a2d3a;
      color: #ffffff;
      border-radius: 7px;
      padding: 4px 9px;
      font-family: "Geist Mono", monospace;
      font-size: 11px;
      width: 170px;
      outline: none;
      transition: border-color 0.15s ease;
    }}
    .search-in:focus {{ border-color: #71717a; }}
    .btn {{
      background: #14161c;
      border: 1px solid #2a2d3a;
      color: #a1a1aa;
      border-radius: 7px;
      padding: 4px 10px;
      font-size: 11.5px;
      font-weight: 500;
      cursor: pointer;
      text-decoration: none;
      transition: color 0.14s, border-color 0.14s, background 0.14s;
    }}
    .btn:hover {{ color: #ffffff; border-color: #52525b; background: #1c1f27; }}
    .btn.active {{ background: #ffffff; color: #09090a; border-color: #ffffff; font-weight: 600; }}
    #graph-wrap {{ width: 100vw; height: 100vh; cursor: grab; }}
    #graph-wrap:active {{ cursor: grabbing; }}
    .legend {{
      position: fixed;
      right: 14px;
      bottom: 14px;
      z-index: 20;
      display: flex;
      flex-wrap: wrap;
      gap: 11px;
      background: rgba(14, 15, 19, 0.9);
      backdrop-filter: blur(10px);
      border: 1px solid #262833;
      border-radius: 10px;
      padding: 7px 12px;
      font-family: "Geist Mono", monospace;
      font-size: 10px;
      color: #a1a1aa;
    }}
    .lg-item {{ display: inline-flex; align-items: center; gap: 5px; }}
    .lg-dot {{ width: 8px; height: 8px; border-radius: 50%; display: inline-block; }}
    .inspector {{
      position: fixed;
      left: 14px;
      bottom: 14px;
      max-width: 480px;
      z-index: 20;
      background: rgba(14, 15, 19, 0.94);
      backdrop-filter: blur(12px);
      border: 1px solid #2c2f3b;
      border-radius: 10px;
      padding: 10px 14px;
      font-size: 12px;
      line-height: 1.48;
      color: #d4d4d8;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.5);
    }}
    .inspector code {{ font-family: "Geist Mono", monospace; color: #ffffff; font-size: 11px; }}
    .dwell-card {{
      position: fixed;
      z-index: 35;
      width: 380px;
      max-width: calc(100vw - 32px);
      background: rgba(11, 12, 16, 0.96);
      backdrop-filter: blur(14px);
      border: 1px solid #2e3240;
      border-radius: 12px;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.68);
      color: #e4e4e7;
      font-size: 12px;
      line-height: 1.5;
      overflow: hidden;
      opacity: 1;
      transform: translateY(0);
      transition: opacity 0.18s ease, transform 0.18s ease;
    }}
    .dwell-card.hidden {{
      opacity: 0;
      pointer-events: none;
      transform: translateY(6px);
    }}
    .dwell-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 10px 12px;
      background: #14161e;
      border-bottom: 1px solid #242836;
    }}
    .dwell-title-wrap {{ display: flex; align-items: center; gap: 8px; min-width: 0; }}
    .dwell-dot {{ width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }}
    .dwell-id {{
      font-family: "Geist Mono", monospace;
      font-weight: 700;
      font-size: 12.5px;
      color: #ffffff;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .dwell-head-right {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; }}
    .dwell-badge {{
      font-family: "Geist Mono", monospace;
      font-size: 10px;
      font-weight: 700;
      padding: 2px 7px;
      border-radius: 999px;
      border: 1px solid currentColor;
    }}
    .dwell-close {{
      background: rgba(239, 68, 68, 0.12);
      border: 1px solid rgba(239, 68, 68, 0.35);
      color: #fca5a5;
      border-radius: 6px;
      width: 22px;
      height: 22px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      font-size: 13px;
      line-height: 1;
    }}
    .dwell-close:hover {{ background: rgba(239, 68, 68, 0.28); color: #ffffff; }}
    .dwell-body {{ padding: 11px 13px; display: flex; flex-direction: column; gap: 8px; }}
    .dwell-meta {{
      font-family: "Geist Mono", monospace;
      font-size: 10.5px;
      color: #94a3b8;
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .dwell-text {{
      color: #e4e4e7;
      font-size: 12px;
      line-height: 1.52;
      max-height: 145px;
      overflow-y: auto;
      padding: 8px 10px;
      background: rgba(255, 255, 255, 0.03);
      border: 1px solid #222634;
      border-radius: 8px;
    }}
    .dwell-edges {{
      display: flex;
      flex-direction: column;
      gap: 4px;
      max-height: 120px;
      overflow-y: auto;
    }}
    .dwell-edge-row {{
      font-family: "Geist Mono", monospace;
      font-size: 10.5px;
      color: #cbd5e1;
      display: flex;
      align-items: center;
      gap: 6px;
    }}
    .dwell-edge-rel {{
      font-weight: 700;
      font-size: 9.5px;
      padding: 1px 5px;
      border-radius: 4px;
      background: rgba(148, 163, 184, 0.14);
      color: #f8fafc;
      flex-shrink: 0;
    }}
  </style>
</head>
<body>
  <div class="bar">
    <div class="pill-group">
      <span class="title">ClauseGraph Lineage</span>
      <span class="meta" id="stats"></span>
    </div>
    <div class="pill-group">
      <input id="viz-search" class="search-in" type="text" placeholder="Search node / ID…" />
      <button class="btn active" data-filter="all">All Nodes</button>
      <button class="btn" data-filter="clauses">Docs &amp; Clauses</button>
      <button class="btn" data-filter="overrides">Overrides Only</button>
      <button class="btn active" id="btn-node-style" title="Toggle Card / Dot nodes">Style: Cards</button>
      <button class="btn" id="btn-zin" title="Zoom In">+</button>
      <button class="btn" id="btn-zout" title="Zoom Out">−</button>
      <button class="btn" id="btn-fit">Fit</button>
    </div>
  </div>
  <div id="graph-wrap"></div>
  <div id="dwell-card" class="dwell-card hidden"></div>
  <div id="inspector" class="inspector">
    Hover to spotlight; click a node to focus, click again for full info.
  </div>
  <div class="legend">
    <span class="lg-item"><i class="lg-dot" style="background:#94a3b8;box-shadow:0 0 6px #94a3b8"></i>Doc</span>
    <span class="lg-item"><i class="lg-dot" style="background:#3b82f6;box-shadow:0 0 6px #3b82f6"></i>Actor</span>
    <span class="lg-item"><i class="lg-dot" style="background:#10b981;box-shadow:0 0 6px #10b981"></i>ALLOW</span>
    <span class="lg-item"><i class="lg-dot" style="background:#ef4444;box-shadow:0 0 6px #ef4444"></i>DENY</span>
    <span class="lg-item"><i class="lg-dot" style="background:#f59e0b;box-shadow:0 0 6px #f59e0b"></i>REQUIRE / OVERRIDES</span>
    <span class="lg-item"><i class="lg-dot" style="background:#a855f7;box-shadow:0 0 6px #a855f7"></i>Action</span>
    <span class="lg-item"><i class="lg-dot" style="background:#06b6d4;box-shadow:0 0 6px #06b6d4"></i>Control</span>
  </div>
  <script>
    const RAW = {payload};
    document.getElementById("stats").textContent = RAW.nodes.length + " nodes · " + RAW.edges.length + " edges";

    const TYPE_COLORS = {{
      ALLOW: "#10b981",
      DENY: "#ef4444",
      REQUIRE: "#f59e0b",
      Actor: "#3b82f6",
      Action: "#a855f7",
      Control: "#06b6d4",
      Condition: "#eab308",
      Document: "#94a3b8",
    }};

    function getNodeColor(n) {{
      if (n.type === "Clause") {{
        return TYPE_COLORS[String(n.effect || "REQUIRE").toUpperCase()] || "#f59e0b";
      }}
      return TYPE_COLORS[n.type] || "#64748b";
    }}

    function drawRoundRect(ctx, x, y, w, h, r) {{
      ctx.beginPath();
      if (typeof ctx.roundRect === "function") {{
        ctx.roundRect(x, y, w, h, r);
      }} else {{
        ctx.moveTo(x + r, y);
        ctx.lineTo(x + w - r, y);
        ctx.quadraticCurveTo(x + w, y, x + w, y + r);
        ctx.lineTo(x + w, y + h - r);
        ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
        ctx.lineTo(x + r, y + h);
        ctx.quadraticCurveTo(x, y + h, x, y + h - r);
        ctx.lineTo(x, y + r);
        ctx.quadraticCurveTo(x, y, x + r, y);
      }}
    }}

    function prepareGraphData(mode) {{
      let nodes = RAW.nodes;
      let edges = RAW.edges;
      if (mode === "clauses") {{
        nodes = RAW.nodes.filter((n) => n.type === "Document" || n.type === "Clause");
        const ids = new Set(nodes.map((n) => n.id));
        edges = RAW.edges.filter((e) => ids.has(e.source) && ids.has(e.target));
      }} else if (mode === "overrides") {{
        edges = RAW.edges.filter((e) => e.type === "OVERRIDES" || e.type === "CONFLICTS_WITH");
        const ids = new Set();
        edges.forEach((e) => {{ ids.add(e.source); ids.add(e.target); }});
        nodes = RAW.nodes.filter((n) => ids.has(n.id));
      }}

      const highSignalIds = new Set(
        nodes
          .filter((n) => n.type === "Document" || n.type === "Actor" || (n.type === "Clause" && n.effect === "DENY"))
          .map((n) => n.id)
      );
      edges.forEach((e) => {{
        if (e.type === "OVERRIDES" || e.type === "CONFLICTS_WITH") {{
          highSignalIds.add(e.source);
          highSignalIds.add(e.target);
        }}
      }});

      const clonedNodes = nodes.map((n, idx) => {{
        const angle = (2 * Math.PI * idx) / Math.max(1, nodes.length);
        return {{
          ...n,
          isHighSignal: highSignalIds.has(n.id),
          x: Math.cos(angle) * 160,
          y: Math.sin(angle) * 160,
        }};
      }});

      return {{
        nodes: clonedNodes,
        links: edges.map((e) => ({{ source: e.source, target: e.target, type: e.type || "FLOW" }})),
      }};
    }}

    const wrap = document.getElementById("graph-wrap");
    const dwellCard = document.getElementById("dwell-card");
    let hoverNode = null;
    let hoverLink = null;
    let selectedNode = null;
    let dwellNode = null;
    let lastMouse = {{ x: window.innerWidth / 2, y: window.innerHeight / 2 }};
    const neighbors = new Set();
    const highlightLinks = new Set();
    let Graph = null;

    wrap.addEventListener("mousemove", (e) => {{
      lastMouse = {{ x: e.clientX, y: e.clientY }};
    }});

    function escapeHtml(str) {{
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }}

    function hideDwellCard() {{
      dwellNode = null;
      dwellCard.classList.add("hidden");
    }}

    function showDwellCard(node) {{
      if (!node) return;
      dwellNode = node;
      const color = getNodeColor(node);
      const title = node.type === "Document" ? (node.file_name || node.id) : node.id;
      const badge = node.type === "Clause" ? (node.effect || "RULE") : node.type.toUpperCase();

      const metaParts = [];
      if (node.title && node.title !== title) metaParts.push(escapeHtml(node.title));
      if (node.file_name) {{
        metaParts.push(escapeHtml(node.file_name + (node.line_ref ? ":" + node.line_ref : "")));
      }} else if (node.label && node.label !== title) {{
        metaParts.push(escapeHtml(node.label));
      }}
      if (node.priority != null) metaParts.push("priority: " + escapeHtml(node.priority));

      const relRows = [];
      RAW.edges.forEach((e) => {{
        const s = typeof e.source === "object" ? e.source.id : e.source;
        const t = typeof e.target === "object" ? e.target.id : e.target;
        if (s === node.id) {{
          relRows.push({{ rel: e.type + " →", peer: t, type: e.type }});
        }} else if (t === node.id) {{
          relRows.push({{ rel: "← " + e.type, peer: s, type: e.type }});
        }}
      }});

      const edgesHtml = relRows.slice(0, 12).map((r) => {{
        const relColor = r.type === "OVERRIDES" ? "#fbbf24" : r.type === "CONFLICTS_WITH" ? "#f87171" : "#f8fafc";
        return "<div class='dwell-edge-row'><span class='dwell-edge-rel' style='color:" + relColor + "'>" + escapeHtml(r.rel) + "</span><span>" + escapeHtml(r.peer) + "</span></div>";
      }}).join("");

      const moreCount = relRows.length > 12 ? "<div class='dwell-meta'>+" + (relRows.length - 12) + " more connections</div>" : "";
      const bodyText = node.text
        ? "<div class='dwell-text'>" + escapeHtml(node.text) + "</div>"
        : (node.description ? "<div class='dwell-text'>" + escapeHtml(node.description) + "</div>" : "");

      dwellCard.innerHTML =
        "<div class='dwell-head'>" +
          "<div class='dwell-title-wrap'>" +
            "<span class='dwell-dot' style='background:" + color + "'></span>" +
            "<span class='dwell-id'>" + escapeHtml(title) + "</span>" +
          "</div>" +
          "<div class='dwell-head-right'>" +
            "<span class='dwell-badge' style='color:" + color + "'>" + escapeHtml(badge) + "</span>" +
            "<button class='dwell-close' id='dwell-close-btn' title='Close'>×</button>" +
          "</div>" +
        "</div>" +
        "<div class='dwell-body'>" +
          (metaParts.length ? "<div class='dwell-meta'>" + metaParts.join(" · ") + "</div>" : "") +
          bodyText +
          (edgesHtml ? "<div class='dwell-edges'>" + edgesHtml + "</div>" : "") +
          moreCount +
        "</div>";

      const closeBtn = document.getElementById("dwell-close-btn");
      if (closeBtn) closeBtn.addEventListener("click", hideDwellCard);

      dwellCard.classList.remove("hidden");

      let sx = lastMouse.x + 18;
      let sy = lastMouse.y + 18;
      if (Graph && Number.isFinite(node.x) && Number.isFinite(node.y)) {{
        const sc = Graph.graph2ScreenCoords(node.x, node.y);
        if (sc && Number.isFinite(sc.x) && Number.isFinite(sc.y)) {{
          sx = sc.x + 24;
          sy = sc.y - 20;
        }}
      }}
      const cw = dwellCard.offsetWidth || 380;
      const ch = dwellCard.offsetHeight || 220;
      if (sx + cw > window.innerWidth - 16) sx = Math.max(16, (sx - 48) - cw);
      if (sy + ch > window.innerHeight - 16) sy = window.innerHeight - ch - 16;
      if (sy < 64) sy = 64;
      dwellCard.style.left = Math.round(sx) + "px";
      dwellCard.style.top = Math.round(sy) + "px";
    }}

    function updateProvenance(node) {{
      const box = document.getElementById("inspector");
      if (!node) {{
        box.textContent = "Hover any node to spotlight its connected lineage; click to glide smoothly and inspect provenance.";
        return;
      }}
      if (node.type === "Clause") {{
        box.innerHTML =
          "<code>" + node.id + " · " + (node.effect || "") + " · " + (node.file_name || "") + ":" + (node.line_ref || "") + "</code><br>" +
          (node.text || "");
      }} else {{
        const extra = node.file_name ? " (" + node.file_name + ")" : (node.label && node.label !== node.id ? " (" + node.label + ")" : "");
        box.innerHTML = "<code>" + node.type + ": " + node.id + "</code>" + extra;
      }}
    }}

    function refreshHighlights(focusNode) {{
      hoverNode = focusNode || null;
      neighbors.clear();
      highlightLinks.clear();
      if (hoverNode && Graph) {{
        Graph.graphData().links.forEach((link) => {{
          const s = typeof link.source === "object" ? link.source.id : link.source;
          const t = typeof link.target === "object" ? link.target.id : link.target;
          if (s === hoverNode.id || t === hoverNode.id) {{
            highlightLinks.add(link);
            neighbors.add(s);
            neighbors.add(t);
          }}
        }});
      }}
    }}

    let nodeStyleMode = "cards";
    function createCollisionForce() {{
      let forceNodes = [];
      function force(alpha) {{
        const strength = 0.8 * alpha;
        const isCards = nodeStyleMode === "cards";
        for (let i = 0; i < forceNodes.length; i++) {{
          const a = forceNodes[i];
          const rxA = isCards ? 82 : (a.type === "Document" ? 68 : 48);
          const ryA = isCards ? 31 : 25;
          for (let j = i + 1; j < forceNodes.length; j++) {{
            const b = forceNodes[j];
            const rxB = isCards ? 82 : (b.type === "Document" ? 68 : 48);
            const ryB = isCards ? 31 : 25;
            const minX = rxA + rxB;
            const minY = ryA + ryB;
            let dx = (b.x || 0) - (a.x || 0);
            let dy = (b.y || 0) - (a.y || 0);
            if (Math.abs(dx) < minX && Math.abs(dy) < minY) {{
              const overlapX = (minX - Math.abs(dx)) / minX;
              const overlapY = (minY - Math.abs(dy)) / minY;
              if (overlapX < overlapY) {{
                const pushX = (dx >= 0 ? 1 : -1) * (minX - Math.abs(dx)) * strength * 0.5;
                a.vx = (a.vx || 0) - pushX;
                b.vx = (b.vx || 0) + pushX;
              }} else {{
                const pushY = (dy >= 0 ? 1 : -1) * (minY - Math.abs(dy)) * strength * 0.5;
                a.vy = (a.vy || 0) - pushY;
                b.vy = (b.vy || 0) + pushY;
              }}
            }}
          }}
        }}
      }}
      force.initialize = (n) => {{ forceNodes = n || []; }};
      return force;
    }}

    function createPullCenterForce(strength = 0.045) {{
      let forceNodes = [];
      function force(alpha) {{
        const k = strength * alpha;
        for (let i = 0; i < forceNodes.length; i++) {{
          const n = forceNodes[i];
          if (n.fx != null || n.fy != null) continue;
          n.vx = (n.vx || 0) - (n.x || 0) * k;
          n.vy = (n.vy || 0) - (n.y || 0) * k;
        }}
      }}
      force.initialize = (n) => {{ forceNodes = n || []; }};
      return force;
    }}

    let didInitialFit = false;
    function scheduleFit(delayMs = 550) {{
      didInitialFit = false;
      setTimeout(() => {{
        if (!didInitialFit && Graph) {{
          didInitialFit = true;
          Graph.zoomToFit(480, 88);
        }}
      }}, delayMs);
    }}
    if (typeof ForceGraph !== "undefined") {{
      const initData = prepareGraphData("all");
      document.getElementById("stats").textContent = initData.nodes.length + " nodes · " + initData.links.length + " edges";
      Graph = ForceGraph()(wrap)
        .backgroundColor("#08090c")
        .graphData(initData)
        .nodeRelSize(6)
        .d3AlphaDecay(0.035)
        .d3VelocityDecay(0.4)
        .cooldownTicks(150)
        .nodeCanvasObject((node, ctx, globalScale) => {{
          if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return;
          const isHub = node.type === "Document" || node.type === "Actor";
          const active = hoverNode || selectedNode;
          const isNeighbor = active ? (active.id === node.id || neighbors.has(node.id)) : false;
          const isFocused = active && active.id === node.id;
          const isDimmed = active && !isNeighbor;
          const color = getNodeColor(node);

          ctx.save();
          ctx.globalAlpha = isDimmed ? 0.16 : 1;

          if (nodeStyleMode === "cards") {{
            const w = node.type === "Document" ? 136 : 124;
            const h = 42;
            const x = node.x - w / 2;
            const y = node.y - h / 2;
            const rad = 7;

            // Card outer shell
            ctx.fillStyle = isFocused ? "#12141b" : "#0b0c10";
            ctx.strokeStyle = isFocused ? "#ffffff" : (isNeighbor ? color : "#262936");
            ctx.lineWidth = (isFocused ? 1.7 : 1.0) / Math.max(0.6, globalScale);
            drawRoundRect(ctx, x, y, w, h, rad);
            ctx.fill();
            ctx.stroke();

            // Header bar
            ctx.fillStyle = "#14161e";
            drawRoundRect(ctx, x + 0.5, y + 0.5, w - 1, 18, rad);
            ctx.fill();
            ctx.fillRect(x + 0.5, y + 11, w - 1, 7.5);

            // Header divider
            ctx.strokeStyle = "#222531";
            ctx.lineWidth = 0.8 / Math.max(0.6, globalScale);
            ctx.beginPath();
            ctx.moveTo(x, y + 18.5);
            ctx.lineTo(x + w, y + 18.5);
            ctx.stroke();

            // Left status dot
            ctx.beginPath();
            ctx.arc(x + 9, y + 9.5, 2.6, 0, 2 * Math.PI);
            ctx.fillStyle = color;
            ctx.fill();

            // Node ID in header
            const rawId = node.type === "Document" ? (node.file_name || node.id) : node.id;
            const idTxt = rawId.length > 13 ? rawId.slice(0, 12) + "…" : rawId;
            ctx.font = "600 7.2px 'Geist Mono', monospace";
            ctx.fillStyle = "#f4f4f5";
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(idTxt, x + 15, y + 9.8);

            // Right micro-badge
            const tag = node.type === "Clause" ? (node.effect || "REQ").slice(0, 5) : node.type.slice(0, 4).toUpperCase();
            ctx.font = "700 5.6px 'Geist Mono', monospace";
            ctx.fillStyle = color;
            ctx.textAlign = "right";
            ctx.fillText(tag, x + w - 7, y + 9.8);

            // Body tray subtitle
            const sub = node.type === "Clause"
              ? ((node.file_name || "").replace(/\\.(md|pdf|txt)$/i, "") + (node.line_ref ? ":" + node.line_ref : ""))
              : (node.type + " Node");
            const subTxt = sub.length > 21 ? sub.slice(0, 19) + "…" : sub;
            ctx.font = "500 6.3px 'Geist Mono', monospace";
            ctx.fillStyle = "#8e93a2";
            ctx.textAlign = "left";
            ctx.fillText(subTxt, x + 8, y + 30.5);

            ctx.restore();
            return;
          }}

          const dotRadius = node.type === "Document" ? 8 : isHub ? 6.5 : 5.5;

          // Sharp, zero-blur node core
          ctx.beginPath();
          ctx.arc(node.x, node.y, dotRadius, 0, 2 * Math.PI);
          ctx.fillStyle = color;
          ctx.fill();
          if (isFocused) {{
            ctx.beginPath();
            ctx.arc(node.x, node.y, dotRadius + 2.5, 0, 2 * Math.PI);
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 1.4 / Math.max(0.65, globalScale);
            ctx.stroke();
          }}

          // Sharp, high-contrast pill label
          const rawLabel = node.type === "Document" ? (node.file_name || node.id) : node.id;
          const label = rawLabel.length > 20 ? rawLabel.slice(0, 18) + "…" : rawLabel;
          const scaleNorm = Math.max(0.6, Math.sqrt(globalScale));
          const fontSize = Math.max(6.5, (isHub ? 11.5 : 10.2) / scaleNorm);

          ctx.font = (isHub ? "700 " : "600 ") + fontSize + "px 'Geist Mono', monospace";
          const textWidth = ctx.measureText(label).width;
          const padX = 5.5 / scaleNorm;
          const padY = 2.6 / scaleNorm;
          const boxW = textWidth + padX * 2;
          const boxH = fontSize + padY * 2;
          const boxY = node.y + dotRadius + 4.5 / scaleNorm;

          ctx.fillStyle = isFocused ? "#161820" : "#0b0c10";
          ctx.strokeStyle = isFocused ? "#ffffff" : color;
          ctx.lineWidth = (isFocused ? 1.8 : 1.2) / Math.max(0.65, globalScale);
          drawRoundRect(ctx, node.x - boxW / 2, boxY, boxW, boxH, 4.5 / scaleNorm);
          ctx.fill();
          ctx.stroke();

          ctx.fillStyle = "#f8fafc";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(label, node.x, boxY + boxH / 2);

          ctx.restore();
        }})
        .nodePointerAreaPaint((node, color, ctx) => {{
          if (!Number.isFinite(node.x) || !Number.isFinite(node.y)) return;
          ctx.fillStyle = color;
          if (nodeStyleMode === "cards") {{
            const w = node.type === "Document" ? 136 : 124;
            const h = 42;
            ctx.fillRect(node.x - w / 2, node.y - h / 2, w, h);
          }} else {{
            ctx.beginPath();
            ctx.arc(node.x, node.y, 15, 0, 2 * Math.PI);
            ctx.fill();
          }}
        }})
        .linkCurvature(0.22)
        .linkColor((link) => {{
          const active = hoverNode || selectedNode;
          if (active && !highlightLinks.has(link)) return "rgba(148, 163, 184, 0.04)";
          if (link.type === "OVERRIDES") return "#f59e0b";
          if (link.type === "CONFLICTS_WITH") return "#ef4444";
          if (link.type === "SATISFIES") return "rgba(6, 182, 212, 0.45)";
          return highlightLinks.has(link) ? "rgba(248, 250, 252, 0.72)" : "rgba(148, 163, 184, 0.16)";
        }})
        .linkWidth((link) => (highlightLinks.has(link) ? 2.3 : (link.type === "OVERRIDES" || link.type === "CONFLICTS_WITH") ? 1.8 : 0.8))
        .linkDirectionalParticles(0)
        .linkCanvasObjectMode((link) => (highlightLinks.has(link) || hoverLink === link || link.type === "OVERRIDES" || link.type === "CONFLICTS_WITH" ? "after" : undefined))
        .linkCanvasObject((link, ctx, globalScale) => {{
          const active = hoverNode || selectedNode;
          const isImportant = link.type === "OVERRIDES" || link.type === "CONFLICTS_WITH";
          if (!highlightLinks.has(link) && hoverLink !== link && (active || !isImportant)) return;
          const s = link.source;
          const t = link.target;
          if (!s || !t || s.x == null || t.x == null) return;
          const dx = t.x - s.x;
          const dy = t.y - s.y;
          const len = Math.hypot(dx, dy) || 1;
          // Draw crisp sleek directional chevron along link toward target (accounting for curvature 0.22)
          const cp = link.__controlPoints;
          const mx = cp && cp.length >= 2
            ? 0.25 * s.x + 0.5 * cp[0] + 0.25 * t.x
            : (s.x + t.x) / 2;
          const my = cp && cp.length >= 2
            ? 0.25 * s.y + 0.5 * cp[1] + 0.25 * t.y
            : (s.y + t.y) / 2;
          const angle = Math.atan2(dy, dx);
          const sz = Math.max(3.8, Math.min(7, 6.2 / Math.sqrt(globalScale)));
          const chevCol = link.type === "OVERRIDES" ? "#fbbf24" : link.type === "CONFLICTS_WITH" ? "#f87171" : "#ffffff";

          ctx.save();
          ctx.translate(mx, my);
          ctx.rotate(angle);
          ctx.beginPath();
          ctx.moveTo(-sz * 0.75, -sz * 0.65);
          ctx.lineTo(sz * 0.55, 0);
          ctx.lineTo(-sz * 0.75, sz * 0.65);
          ctx.strokeStyle = chevCol;
          ctx.lineWidth = Math.max(1.2, 1.8 / Math.sqrt(globalScale));
          ctx.lineCap = "round";
          ctx.lineJoin = "round";
          ctx.stroke();
          ctx.restore();

          if (hoverLink === link || (highlightLinks.has(link) && (link.type === "OVERRIDES" || link.type === "CONFLICTS_WITH"))) {{
            const chordX = (s.x + t.x) / 2;
            const chordY = (s.y + t.y) / 2;
            let nx = mx - chordX;
            let ny = my - chordY;
            const nLen = Math.hypot(nx, ny);
            if (nLen > 0.5) {{
              nx /= nLen;
              ny /= nLen;
            }} else {{
              nx = -dy / len;
              ny = dx / len;
              if (ny > 0) {{ nx = -nx; ny = -ny; }}
            }}
            const offset = 14 / Math.sqrt(globalScale);
            const lx = mx + nx * offset;
            const ly = my + ny * offset;
            const fontSize = Math.max(5.5, Math.min(10, 9.2 / Math.sqrt(globalScale)));
            ctx.save();
            ctx.font = "600 " + fontSize + "px 'Geist Mono', monospace";
            const edgeLbl = link.type;
            const tw = ctx.measureText(edgeLbl).width;
            const padX = 5 / Math.sqrt(globalScale);
            const padY = 2.5 / Math.sqrt(globalScale);
            const pillW = tw + padX * 2;
            const pillH = fontSize + padY * 2;
            ctx.fillStyle = "rgba(10, 12, 18, 0.90)";
            ctx.strokeStyle = link.type === "OVERRIDES" ? "rgba(251, 191, 36, 0.45)" : "rgba(248, 113, 113, 0.45)";
            ctx.lineWidth = 1 / Math.sqrt(globalScale);
            drawRoundRect(ctx, lx - pillW / 2, ly - pillH / 2, pillW, pillH, 4 / Math.sqrt(globalScale));
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = chevCol;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(edgeLbl, lx, ly);
            ctx.restore();
          }}
        }})
        .onLinkHover((link) => {{
          hoverLink = link || null;
          wrap.style.cursor = link ? "pointer" : (hoverNode ? "pointer" : "grab");
        }})
        .onNodeHover((node) => {{
          wrap.style.cursor = node ? "pointer" : "grab";
          if (selectedNode) return;
          refreshHighlights(node);
          updateProvenance(node);
          if (Graph) Graph.zoom(Graph.zoom(), 0);
        }})
        .onNodeClick((node) => {{
          if (selectedNode && selectedNode.id === node.id) {{
            if (dwellCard.classList.contains("hidden")) {{
              showDwellCard(node);
            }} else {{
              hideDwellCard();
            }}
            return;
          }}
          hideDwellCard();
          selectedNode = node;
          refreshHighlights(node);
          updateProvenance(node);
          Graph.zoomToFit(600, 115, (n) => n.id === node.id || neighbors.has(n.id));
        }})
        .onBackgroundClick(() => {{
          hideDwellCard();
          selectedNode = null;
          refreshHighlights(null);
          updateProvenance(null);
        }})
        .onEngineStop(() => {{
          if (!didInitialFit) {{
            didInitialFit = true;
            Graph.zoomToFit(480, 88);
          }}
        }});

      Graph.d3Force("charge").strength(-420);
      Graph.d3Force("link").distance((link) => (link.type === "OVERRIDES" ? 165 : link.type === "FROM_DOC" ? 135 : 125));
      Graph.d3Force("collide", createCollisionForce());
      Graph.d3Force("pullCenter", createPullCenterForce(0.025));
      scheduleFit(600);
    }} else {{
      document.getElementById("inspector").textContent = "ForceGraph CDN unavailable offline — open main ClauseGraph Workspace to inspect rules.";
    }}

    document.getElementById("viz-search").addEventListener("input", (e) => {{
      if (!Graph) return;
      const q = e.target.value.trim().toLowerCase();
      if (!q) {{
        selectedNode = null;
        refreshHighlights(null);
        updateProvenance(null);
        Graph.zoomToFit(450, 48);
        return;
      }}
      const nodes = Graph.graphData().nodes || [];
      const match = nodes.find((n) =>
        String(n.id || "").toLowerCase().includes(q)
        || String(n.file_name || "").toLowerCase().includes(q)
        || String(n.label || "").toLowerCase().includes(q)
      );
      if (match) {{
        selectedNode = match;
        refreshHighlights(match);
        updateProvenance(match);
        Graph.zoomToFit(550, 95, (n) => n.id === match.id || neighbors.has(n.id));
      }}
    }});

    document.querySelectorAll("[data-filter]").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        document.querySelectorAll("[data-filter]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        if (!Graph) return;
        selectedNode = null;
        refreshHighlights(null);
        updateProvenance(null);
        const nextData = prepareGraphData(btn.dataset.filter);
        document.getElementById("stats").textContent = nextData.nodes.length + " nodes · " + nextData.links.length + " edges";
        didInitialFit = false;
        Graph.graphData(nextData);
        scheduleFit(650);
      }});
    }});

    document.getElementById("btn-node-style").addEventListener("click", (e) => {{
      nodeStyleMode = nodeStyleMode === "cards" ? "dots" : "cards";
      e.currentTarget.textContent = nodeStyleMode === "cards" ? "Style: Cards" : "Style: Dots";
      e.currentTarget.classList.toggle("active", nodeStyleMode === "cards");
      if (Graph) {{
        if (selectedNode) {{
          Graph.zoomToFit(350, 95, (n) => n.id === selectedNode.id || neighbors.has(n.id));
        }} else {{
          Graph.zoom(Graph.zoom(), 0);
        }}
      }}
    }});
    document.getElementById("btn-zin").addEventListener("click", () => Graph && Graph.zoom(Graph.zoom() * 1.32, 240));
    document.getElementById("btn-zout").addEventListener("click", () => Graph && Graph.zoom(Graph.zoom() * 0.75, 240));
    document.getElementById("btn-fit").addEventListener("click", () => Graph && Graph.zoomToFit(420, 48));
  </script>
</body>
</html>"""
