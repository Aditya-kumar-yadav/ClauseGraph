# ClauseGraph

A local-first policy and contract contradiction debugger powered by **Relate by Neo4j**—exposing multi-hop exceptions, overrides, and compliance deadlocks that flat vector RAG misses.

> **Demo Video:** [Watch ClauseGraph Walkthrough (~3 min)](https://drive.google.com/file/d/15z7HWB8jYMQkHDJ3m5NwGvDaPgxi3h2M/view?usp=drivesdk)

![ClauseGraph Start & Floating Solver](docs/screenshots/clausegraph-home.png)
![ClauseGraph Interactive Node-Wire Canvas](docs/screenshots/clausegraph-canvas.png)

---

## Use case

Compliance teams, legal reviewers, and AI agents routinely misread multi-document rules because flat keyword or vector search retrieves isolated paragraphs while missing exceptions several hops away. For example, an engineering handbook may allow contractors to export analytics data with manager approval (`SEC-2.4`), while a Privacy Addendum (`PRIV-9.1`, `PRIV-9.3`) overrides that permission for EU customer PII unless anonymization and CISO/DPA controls are satisfied.

At the same time, security policies, vendor SLAs, and customer privacy addenda are confidential—teams do not want to upload them to external cloud databases.

**ClauseGraph** compiles policy packs into one portable, local `.rl` graph bundle where every hop carries its exact source document, section, line range, and verbatim quote:
- **Deterministic verdict resolution** across multi-hop `OVERRIDES`, `TRIGGERED_BY`, `UNLESS`, `REQUIRES`, and `EXEMPTS` relationships.
- **Graph-wide conflict & deadlock auditing** (cross-document contradictions with no precedence edge, circular `OVERRIDES` loops, and unguarded exemption loopholes).
- **Side-by-side Vector RAG vs. Relate Graph proof** running **both** methods inside the same `.rl` store.
- **Zero API key required** for all core graph reasoning, UI visualization, CLI, MCP server, and tests (with optional **BYO API key** AI synthesis + verbatim quote verification).

---

## How it uses Relate

- **Mode:** `single file` (`data/policies.rl`)
- **Why this mode:** Confidential contracts and internal security policies should stay on-device as a portable artifact that moves with the codebase or review team—with zero server or cloud setup. One committed `.rl` file powers:
  1. **Embedded Python (`relate-db` 1.6.0)** via `relate.Database(..., read_only=True)` for deterministic Cypher evaluation and `db.index.vector.queryNodes` baseline comparison.
  2. **Native Relate MCP Server (`relate serve --mcp stdio`)** loading `data/policies.rl` read-only into memory (`--database :memory: --load ./data/policies.rl --read-only`) so AI coding agents can query policies without locking the file.
  3. **Interactive Visual Graph UI + `neo4j-viz` HTML Export** showing highlighted multi-hop paths and exact contract quotes.
- **What the graph models:**

```mermaid
flowchart LR
    D["Document"] -->|CONTAINS| C["Clause"]
    C -->|APPLIES_TO| A["Actor"]
    C -->|GOVERNS| ACT["Action"]
    C -->|REQUIRES| COND["Condition"]
    C -->|TRIGGERED_BY| COND
    C -->|UNLESS| COND
    C -->|EXEMPTS| A
    C -->|SATISFIES| CTRL["Control"]
    C -->|OVERRIDES| C
```

**Relate capabilities used:**
- Single-file `.rl` storage (`relate.Database`) with `read_only=True` serving
- Parameterized Cypher 25 (`MATCH`, `OPTIONAL MATCH`, variable-length `[:OVERRIDES*1..5]`, cycle detection `[:OVERRIDES*2..6]`, `NOT EXISTS { MATCH ... }`, `ALL(n IN nodes(p) ...)`)
- Native Relate Vector Index (`vector($vec, 384, FLOAT32)`, `CREATE VECTOR INDEX`, `CALL db.index.vector.queryNodes(...)`)
- Native Relate MCP server (`relate serve --database :memory: --load ./data/policies.rl --mcp stdio --read-only`)

---

## Measured Accuracy: Vector-Only RAG vs. Relate Graph

Running `python tests/eval_benchmark.py` against `data/policies.rl` evaluates **24 scenarios** comparing Relate's native vector similarity baseline (`BAAI/bge-small-en-v1.5` via `fastembed` + `db.index.vector.queryNodes`) against multi-hop Cypher traversal on the exact same store:

| Category | Scenarios | Relate Vector-Only RAG | Relate Multi-Hop Graph |
| :--- | :---: | :---: | :---: |
| Direct Single-Clause Rules | 6 | 5/6 (83.3%) | **6/6 (100.0%)** |
| Multi-Hop Overrides & Exceptions | 8 | 6/8 (75.0%) | **8/8 (100.0%)** |
| Cross-Document Unresolved Conflicts | 6 | 0/6 (0.0%) | **6/6 (100.0%)** |
| Circular Override Deadlocks | 4 | 0/4 (0.0%) | **4/4 (100.0%)** |
| **Total** | **24** | **11/24 (45.8%)** | **24/24 (100.0%)** |

---

## Setup and run

**Prerequisites:** Python 3.11+ (optional: [Relate CLI](https://relatedb.ai/docs/get-started/install/) v1.6.0 for MCP serving).

### 1. Clone and install (under 2 minutes, no API key needed)

```bash
git clone https://github.com/Aditya-kumar-yadav/ClauseGraph.git
cd ClauseGraph
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
pip install -e . --no-deps
```

### 2. Run tests and benchmark

```bash
pytest -v
python tests/eval_benchmark.py
```

### 3. Launch the interactive Graph UI

```bash
clausegraph serve
```

Open **http://127.0.0.1:8000** in your browser:
- **Multi-File Upload & SHA-256 Cache:** Drop multiple `.pdf`, `.png/.jpg/.webp`, `.md`, `.txt`, or `.json` files at once. Fast offline pre-scan runs immediately (`PyMuPDF` + `RapidOCR` / Windows OCR), and re-uploading a cached file triggers the centered **ClauseGraph Solver** bot (`"Oh, I have seen this before!"` with `0` LLM calls).
- **4-Column Interactive Node Canvas:** Inspect Scenario Request → Precedence Tiers (`OVERRIDES` dashed amber wires) → Live Guard Toggles (`REQUIRES` / `UNLESS`) → Relate Graph Output (`ALLOWED` / `DENIED` in `<10 ms`), or click **•••** on any card for a What-If Diff or Evidence spotlight.
- **ClauseGraph Lineage (`/api/viz-html`):** Explore all 68 nodes & 176 edges in Cards or Dots mode (`All Nodes`, `Docs & Clauses`, `Overrides Only`); click once to isolate a node's lineage and click again to inspect full verbatim provenance.
- **ClauseGraph Solver & Workspace (`⌘K`):** Ask natural-language questions, run side-by-side actor comparisons (`Compare Contractor vs FullTimeEmployee`), click **Simulate Minimal Fix** to toggle required safeguards directly on the canvas, inspect the **Split-Screen RAG vs. Relate** proof, or export a Markdown Audit Memo.

### 4. CLI & MCP usage

```bash
# 1-command terminal audit (24/24 benchmark + conflicts + cycles)
python -m clausegraph audit

# Scan the entire graph for cross-document conflicts, cycles, and loopholes
clausegraph scan

# Compare Vector RAG vs. Relate Graph from terminal
clausegraph compare \
  --question "Can a contractor export EU customer PII with manager approval?" \
  --actor Contractor \
  --action ExportCustomerPII \
  --conditions RegionIsEU ManagerApproval

# Trace compliance control blast radius
clausegraph blast --control GDPR-Art28

# Rebuild data/policies.rl from data/sample_packs/ (both `build` and `ingest` work)
python -m clausegraph build

# Serve the committed .rl store as a read-only MCP server (verified with Relate v1.6.0)
relate serve --database :memory: --load ./data/policies.rl --mcp stdio --read-only
```

Ready-to-copy MCP configuration ([`mcp/mcp_config.example.json`](mcp/mcp_config.example.json)) for Cursor or Claude Desktop:

```json
{
  "mcpServers": {
    "clausegraph-relate": {
      "command": "relate",
      "args": [
        "serve",
        "--database",
        ":memory:",
        "--load",
        "./data/policies.rl",
        "--mcp",
        "stdio",
        "--read-only"
      ]
    }
  }
}
```

---

## Honest Limits

- **Deterministic parser scope:** Structured Markdown (`### [CLAUSE-ID]` + metadata bullets) and JSON packs yield exact explicit `OVERRIDES` / `UNLESS` / `EXEMPTS` edges. Uploaded free-form `.pdf`, `.txt`, and image documents are parsed deterministically using `PyMuPDF` / `pypdf`, `RapidOCR` (cross-platform ONNX), and section-aware deontic chunking, so implicit cross-document overrides in raw prose may require explicit Markdown/JSON rules or an optional LLM pass.
- **Scenario vocabulary:** Zero-key natural-language evaluation maps common terms and negations onto the modeled `Actor`, `Action`, and `Condition` identifiers; custom phrasing outside those aliases works best with an optional BYO API key.
- **Single-process `.rl` write lock:** Relate single-file `.rl` stores allow one writer at a time (`ADR-0136`), so `clausegraph serve` opens `data/policies.rl` `read_only=True` and MCP uses `--database :memory: --load ./data/policies.rl --read-only`.

### 5. Optional BYO API Key (AI Solver & Vision OCR)

ClauseGraph runs all core graph queries, conflict audits, vector comparisons, PDF/image ingestion (via PyMuPDF + RapidOCR), and UI views **with zero API keys**. To enable LLM-assisted clause extraction and natural-language synthesis in **ClauseGraph Solver**:

1. **In the Web UI (Fastest):** Click the **Key icon** in the **ClauseGraph Solver** header and paste any single key (`AIza…` for Gemini, `bx-…` for DeepSeek/Covexcode, `sk-…` for OpenAI, or `sk-ant-…` for Anthropic)—the provider is auto-detected and sent per-request.
2. **Or via `.env`:** Copy `.env.example` to `.env` (or configure environment variables) and set one provider key (if DeepSeek/Covexcode fails, ClauseGraph automatically falls back to `GEMINI_API_KEY` if set):

| Provider | Env Variable | Default Model |
| :--- | :--- | :--- |
| Covexcode (`COVEXCODE_ENDPOINT`) | `COVEXCODE_API_KEY` | `deepseek-v4-flash` |
| OpenAI (or `OPENAI_BASE_URL` compatible) | `OPENAI_API_KEY` | `gpt-4o-mini` |
| Google Gemini | `GEMINI_API_KEY` | `gemini-2.5-flash` |
| Anthropic | `ANTHROPIC_API_KEY` | `claude-3-5-sonnet-latest` |

Off-topic prompts are refused in code before invoking any LLM, and every claim is grounded against the subgraph returned from `data/policies.rl`.

---

## Where the data lives

- **Persistent Relate Store:** [`data/policies.rl`](data/policies.rl) (committed directly in this repo: 4 documents, 25 clauses, 68 nodes, 176 relationships, plus a 384-dim `clause_vec` `VECTOR INDEX`).
- **Source Policy Packs:** [`data/sample_packs/`](data/sample_packs) (`InfoSec_Policy.md`, `Privacy_Addendum.md`, `Vendor_SLA.md`, `AI_Remote_Policy.md`). Run `clausegraph ingest` to regenerate `data/policies.rl` at any time.

---

## Tools, AI use, and License

- **License:** [MIT](LICENSE)
- **Third-party libraries:** `relate-db` (1.6.0), `fastapi`, `uvicorn`, `fastembed` (`BAAI/bge-small-en-v1.5`), `neo4j-viz`, `pypdf`, `pymupdf`, `rapidocr-onnxruntime`, `pillow`, `python-multipart`, `pytest`, plus a zero-dependency HTML/SVG interactive node-wire canvas.
- **AI tools used:** AI coding assistance was used during development, testing, and UI refinement. Core graph evaluation (`evaluate_scenario`, `scan_conflicts_and_cycles`, `control_blast_radius`) and the 24/24 benchmark run deterministically in Python/Relate Cypher with zero API keys; optional LLM synthesis (`COVEXCODE_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY`) is strictly grounded on the returned `.rl` subgraph.
- **AI disclosure:** All policy packs, graph schema, Cypher queries, tests, and UI were designed and implemented during the Relate by Neo4j Hackathon contest period with AI coding assistance (Antigravity) and verified through automated tests and benchmark runs.
