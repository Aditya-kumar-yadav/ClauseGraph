# ClauseGraph

A local-first policy and contract contradiction debugger powered by **Relate by Neo4j**—exposing multi-hop exceptions, overrides, and compliance deadlocks that flat vector RAG misses.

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

Open **http://127.0.0.1:8000** in your browser. Drop a PDF / TXT / Markdown / JSON policy file, ask a rule question, or click one of the 4 preset scenarios (`EU PII Override`, `Vendor DB Conflict`, `AI Gateway Loop`, `Non-EU Fallback`) to trace the interactive node-wire graph, side-by-side Vector RAG vs. Relate Graph proof, and executed Cypher.

### 4. CLI & MCP usage

```bash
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

# Serve the committed .rl store as a read-only MCP server (copy mcp/mcp_config.example.json)
relate serve --database :memory: --load ./data/policies.rl --mcp stdio --read-only
```

---

## Honest Limits

- **Deterministic parser scope:** Structured Markdown (`### [CLAUSE-ID]` + metadata bullets) and JSON packs yield exact explicit `OVERRIDES` / `UNLESS` / `EXEMPTS` edges. Uploaded free-form `.pdf` and `.txt` documents are parsed deterministically using `pypdf` and keyword heuristics, so implicit cross-document overrides in raw prose may require explicit Markdown/JSON rules or an optional LLM pass.
- **Scenario vocabulary:** Zero-key natural-language evaluation maps common terms and negations onto the modeled `Actor`, `Action`, and `Condition` identifiers; custom phrasing outside those aliases works best with an optional BYO API key.
- **Single-process `.rl` write lock:** Relate single-file `.rl` stores allow one writer at a time (`ADR-0136`), so `clausegraph serve` opens `data/policies.rl` `read_only=True` and MCP uses `--database :memory: --load ./data/policies.rl --read-only`.

### 5. Optional BYO API Key (AI Policy Reviewer)

ClauseGraph runs all core graph queries, conflict audits, vector comparisons, PDF/Markdown ingestion, and UI views **with zero API keys**. To test natural-language AI question parsing + quote-verified synthesis:

1. Copy `.env.example` to `.env` and set one provider key, **or** paste your key directly into the **Optional API key** section in the UI (keys are never saved or logged):

| Provider | Env Variable | Default Model |
| :--- | :--- | :--- |
| OpenAI (or `OPENAI_BASE_URL` compatible) | `OPENAI_API_KEY` | `gpt-4o-mini` |
| Google Gemini | `GEMINI_API_KEY` | `gemini-2.5-flash` |
| Anthropic | `ANTHROPIC_API_KEY` | `claude-3-5-sonnet-latest` |

Python verifies in code that every cited clause ID and verbatim quote returned by the model exists in `data/policies.rl`.

---

## Where the data lives

- **Persistent Relate Store:** [`data/policies.rl`](data/policies.rl) (committed directly in this repo: 4 documents, 25 clauses, 68 nodes, 176 relationships, plus a 384-dim `clause_vec` `VECTOR INDEX`).
- **Source Policy Packs:** [`data/sample_packs/`](data/sample_packs) (`InfoSec_Policy.md`, `Privacy_Addendum.md`, `Vendor_SLA.md`, `AI_Remote_Policy.md`). Run `clausegraph ingest` to regenerate `data/policies.rl` at any time.

---

## Tools, AI use, and License

- **License:** [MIT](LICENSE)
- **Third-party libraries:** `relate-db` (1.6.0), `fastapi`, `uvicorn`, `fastembed` (`BAAI/bge-small-en-v1.5`), `neo4j-viz`, `pypdf`, `python-multipart`, `pytest`, plus a zero-dependency HTML/SVG interactive node-wire canvas.
- **AI disclosure:** All policy packs, graph schema, Cypher queries, tests, and UI were designed and implemented during the Relate by Neo4j Hackathon contest period with AI coding assistance (Antigravity) and verified through automated tests and benchmark runs.
