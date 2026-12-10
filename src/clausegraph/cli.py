"""Command-line interface for ClauseGraph."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from clausegraph.db import DEFAULT_DB_PATH
from clausegraph.graph_engine import (
    compare_vector_vs_graph,
    control_blast_radius,
    evaluate_scenario,
    export_viz_html,
    scan_conflicts_and_cycles,
)
from clausegraph.ingest import DEFAULT_PACKS_DIR, build_store


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="clausegraph", description="Local-first policy contradiction debugger on Relate")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", aliases=["build"], help="Build persistent .rl store from markdown policy packs")
    p_ingest.add_argument("--packs", type=Path, default=DEFAULT_PACKS_DIR)
    p_ingest.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)

    p_eval = sub.add_parser("evaluate", help="Evaluate an Actor + Action + Conditions scenario")
    p_eval.add_argument("--actor", required=True)
    p_eval.add_argument("--action", required=True)
    p_eval.add_argument("--conditions", nargs="*", default=[])
    p_eval.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)

    p_scan = sub.add_parser("scan", help="Scan the graph for conflicts, cycles, and loopholes")
    p_scan.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)

    p_cmp = sub.add_parser("compare", help="Compare flat Vector RAG vs. Relate Graph")
    p_cmp.add_argument("--question", required=True)
    p_cmp.add_argument("--actor", required=True)
    p_cmp.add_argument("--action", required=True)
    p_cmp.add_argument("--conditions", nargs="*", default=[])
    p_cmp.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)

    p_blast = sub.add_parser("blast", help="Trace compliance control blast radius")
    p_blast.add_argument("--control", required=True)
    p_blast.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)

    p_viz = sub.add_parser("export-viz", help="Export standalone neo4j-viz HTML graph")
    p_viz.add_argument("--out", type=Path, default=Path("clausegraph_viz.html"))
    p_viz.add_argument("--actor", default=None)
    p_viz.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)

    p_serve = sub.add_parser("serve", help="Start the ClauseGraph FastAPI + web UI server")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    p_audit = sub.add_parser("audit", help="Print 24-scenario benchmark accuracy + graph conflicts & cycles")
    p_audit.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    p_audit.add_argument("--json", action="store_true", help="Output raw JSON audit summary")

    args = parser.parse_args()

    if args.command in ("ingest", "build"):
        print(json.dumps(build_store(packs_dir=args.packs, db_path=args.db), indent=2))
    elif args.command == "evaluate":
        print(json.dumps(evaluate_scenario(args.actor, args.action, args.conditions, db_path=args.db), indent=2))
    elif args.command == "scan":
        print(json.dumps(scan_conflicts_and_cycles(db_path=args.db), indent=2))
    elif args.command == "compare":
        print(
            json.dumps(
                compare_vector_vs_graph(args.question, args.actor, args.action, args.conditions, db_path=args.db),
                indent=2,
            )
        )
    elif args.command == "blast":
        print(json.dumps(control_blast_radius(args.control, db_path=args.db), indent=2))
    elif args.command == "export-viz":
        html = export_viz_html(actor=args.actor, db_path=args.db)
        args.out.write_text(html, encoding="utf-8")
        print(f"Wrote interactive visualization to {args.out}")
    elif args.command == "serve":
        import uvicorn

        uvicorn.run("clausegraph.server:app", host=args.host, port=args.port, reload=False)
    elif args.command == "audit":
        from clausegraph.benchmark import run_benchmark

        bench = run_benchmark(args.db)
        scan = scan_conflicts_and_cycles(args.db)
        if args.json:
            print(json.dumps({"benchmark": bench, "scan": scan}, indent=2))
            return

        print(f"=== ClauseGraph Relate Audit ({args.db}) ===")
        print(
            f"Benchmark ({bench['total']} scenarios): "
            f"Vector RAG {bench['vector_correct']}/{bench['total']} ({bench['vector_accuracy']}%)  |  "
            f"Relate Graph {bench['graph_correct']}/{bench['total']} ({bench['graph_accuracy']}%)"
        )
        print("\nCategory               | Vector RAG       | Relate Graph")
        print("-" * 58)
        for cat, row in bench["by_category"].items():
            vec_s = f"{row['vec']}/{row['total']} ({row['vec_pct']}%)"
            gr_s = f"{row['graph']}/{row['total']} ({row['graph_pct']}%)"
            print(f"{cat:<22} | {vec_s:<16} | {gr_s}")

        counts = scan["counts"]
        print(
            f"\nGraph Scan ({scan['latency_ms']} ms): "
            f"{counts['conflicts']} conflicts, {counts['cycles']} override cycle(s), {counts['loopholes']} loophole(s)"
        )
        for cyc in scan["cycles"]:
            print(f"  [CYCLE] {' -> '.join(cyc['cycle_ids'])}")
        for conf in scan["conflicts"]:
            print(
                f"  [CONFLICT] {conf['actor']} · {conf['action']}: "
                f"{conf['clause_a']} ({conf['effect_a']}) vs {conf['clause_b']} ({conf['effect_b']})"
            )


if __name__ == "__main__":
    main()
