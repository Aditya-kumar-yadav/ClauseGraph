"""CLI runner for the 24-scenario Vector RAG vs. Relate Graph benchmark."""

from __future__ import annotations

from clausegraph.benchmark import run_benchmark

if __name__ == "__main__":
    summary = run_benchmark()
    print(f"Total scenarios: {summary['total']}")
    print(f"Vector-Only RAG accuracy: {summary['vector_correct']}/{summary['total']} ({summary['vector_accuracy']}%)")
    print(f"Relate Graph accuracy:    {summary['graph_correct']}/{summary['total']} ({summary['graph_accuracy']}%)")
    print("\nBreakdown by category:")
    for cat, stats in summary["by_category"].items():
        print(
            f"  {cat:<22} Vector={stats['vec']}/{stats['total']} ({stats['vec_pct']}%) | "
            f"Graph={stats['graph']}/{stats['total']} ({stats['graph_pct']}%)"
        )
