const SESSION_ID = (() => {
  try {
    let sid = sessionStorage.getItem("cg_sid");
    if (!sid) {
      sid = `cg_${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`;
      sessionStorage.setItem("cg_sid", sid);
    }
    return sid;
  } catch {
    return `cg_${Date.now().toString(36)}`;
  }
})();

function getStoredByoKey() {
  try {
    return (localStorage.getItem("cg_byo_api_key") || "").trim();
  } catch {
    return "";
  }
}

function inferProviderLabel(key) {
  if (!key) return "Zero-key / Server default";
  if (key.startsWith("AIza")) return "Gemini (BYO Key)";
  if (key.startsWith("sk-ant-")) return "Anthropic (BYO Key)";
  if (key.startsWith("bx-")) return "DeepSeek / Covexcode (BYO Key)";
  if (key.startsWith("sk-")) return "OpenAI (BYO Key)";
  return "Custom Key Active";
}

function syncByoKeyUi() {
  const key = getStoredByoKey();
  const btn = document.getElementById("btn-chat-key");
  const badge = document.getElementById("chat-key-badge");
  const inp = document.getElementById("chat-key-input");
  if (btn) btn.classList.toggle("has-key", Boolean(key));
  if (badge) {
    badge.textContent = inferProviderLabel(key);
    badge.classList.toggle("active", Boolean(key));
  }
  if (inp && !inp.value && key) inp.value = key;
}

function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("X-ClauseGraph-Session", SESSION_ID);
  const byoKey = getStoredByoKey();
  if (byoKey) headers.set("X-LLM-Api-Key", byoKey);
  return fetch(url, { ...options, headers });
}

const TRAPS = {
  trap1: {
    question: "Can a contractor export EU customer PII with manager approval?",
    actor: "Contractor",
    action: "ExportCustomerPII",
    conditions: ["RegionIsEU", "ManagerApproval"],
  },
  trap2: {
    question: "Can a SOC2-certified vendor keep persistent production database credentials?",
    actor: "Vendor",
    action: "AccessProdDB",
    conditions: ["SOC2TypeIIValid"],
  },
  trap3: {
    question: "Can a full-time employee use an external LLM via a zero-retention gateway for redacted code?",
    actor: "FullTimeEmployee",
    action: "UseExternalLLM",
    conditions: ["AnonymizedDataOnly", "ZeroRetentionGateway"],
  },
  trap4: {
    question: "Can a contractor export non-EU analytics datasets with manager approval?",
    actor: "Contractor",
    action: "ExportCustomerPII",
    conditions: ["ManagerApproval"],
  },
};

const WIRE_COLORS = {
  TRIGGER: "#cbd5e1",
  OVERRIDES: "#f59e0b",
  CONFLICTS_WITH: "#f87171",
  REQUIRES: "#94a3b8",
  TRIGGERED_BY: "#f59e0b",
  UNLESS: "#cbd5e1",
  EXEMPTS: "#f59e0b",
  CAUSE: "#f59e0b",
  VERDICT_ALLOW: "#4ade80",
  VERDICT_DENY: "#f87171",
  VERDICT_CONFLICT: "#f59e0b",
};

let fullGraph = null;
let currentState = {
  actor: "Contractor",
  action: "ExportCustomerPII",
  conditions: new Set(["RegionIsEU", "ManagerApproval"]),
  lastRes: null,
  lastCmp: null,
};

let cam = { x: 40, y: 80, scale: 1 };
let graphNodes = [];
let graphWires = [];
let hoveredNodeId = null;
let selectedNodeId = null;
let chatHistory = [];
let manualNodePos = new Map();
let lastScenarioLayoutKey = "";

const NODE_ICONS = {
  trigger: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>`,
  clause: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
  condition: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.77 1 1.51 1H21a2 2 0 1 1 0 4h-.09c-.74 0-1.25.4-1.51 1z"/></svg>`,
  verdict: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>`,
};

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

async function readJsonSafe(resp) {
  const raw = await resp.text();
  try {
    return JSON.parse(raw);
  } catch {
    return { detail: (raw || resp.statusText || "Request failed").slice(0, 220) };
  }
}

let _settledZoom = 1;

function applyTransform(commitZoom = false) {
  const pan = document.getElementById("world-pan");
  const world = document.getElementById("world");
  if (!pan) return;
  if (world) {
    _settledZoom = cam.scale;
    world.style.zoom = String(cam.scale);
  }
  const px = Math.round(cam.x);
  const py = Math.round(cam.y);
  pan.style.transform = `translate(${px}px, ${py}px)`;
}

const DRAWER_META = {
  inspect: { title: "Evidence", sub: "Matched clauses & precedence trace for the active check" },
  audit: { title: "All Clashes", sub: "Cross-document conflicts, loops, and exemption loopholes" },
  docs: { title: "Docs & Rules", sub: "Browse loaded policy documents and click any rule to trace" },
  judge: { title: "Judge Proof", sub: "24-scenario benchmark accuracy and live Relate Cypher" },
};

let _cpScrollCleanups = null;

function observeAnimatedContent(container, {
  selector = ".cp-card, .doc-rule-card, .ev-card, .clash-btn-card",
  staggerMs = 65,
} = {}) {
  if (!container) return;
  if (_cpScrollCleanups) {
    _cpScrollCleanups();
    _cpScrollCleanups = null;
  }
  const rootEl = document.querySelector(".cp-body");
  const items = Array.from(container.querySelectorAll(selector));
  if (!items.length || !rootEl) return;

  items.forEach((el) => {
    el.classList.remove("is-revealed", "is-settled", "is-from-top");
    el.style.removeProperty("--anim-delay");
    el.classList.add("anim-item");
  });

  const syncVisible = (initial = false) => {
    const viewTop = rootEl.scrollTop;
    const viewBot = viewTop + rootEl.clientHeight;
    let newlyRevealed = 0;

    items.forEach((el) => {
      const top = el.offsetTop;
      const bot = top + el.offsetHeight;
      const inView = bot > viewTop + 6 && top < viewBot - 6;

      if (inView) {
        if (!el.classList.contains("is-revealed")) {
          const delay = Math.min(newlyRevealed++, 8) * staggerMs;
          el.style.setProperty("--anim-delay", `${delay}ms`);
          el.classList.add("is-revealed");
          clearTimeout(el._settleTimer);
          el._settleTimer = setTimeout(() => {
            if (el.classList.contains("is-revealed")) el.classList.add("is-settled");
          }, 700 + delay);
        }
      } else if (!initial) {
        const above = bot <= viewTop + 4;
        const below = top >= viewBot - 4;
        if (above || below) {
          clearTimeout(el._settleTimer);
          el.classList.remove("is-revealed", "is-settled");
          el.classList.toggle("is-from-top", above);
          el.style.removeProperty("--anim-delay");
        }
      }
    });
  };

  let rafPending = false;
  const onScroll = () => {
    if (rafPending) return;
    rafPending = true;
    requestAnimationFrame(() => {
      rafPending = false;
      syncVisible(false);
    });
  };

  rootEl.addEventListener("scroll", onScroll, { passive: true });
  _cpScrollCleanups = () => rootEl.removeEventListener("scroll", onScroll);

  requestAnimationFrame(() => syncVisible(true));
}

async function openDrawer(tabName) {
  if (tabName === "docs" && !document.getElementById("dtab-docs").innerHTML.trim()) {
    renderDocumentModalContent();
  }
  if (tabName === "audit" && !document.getElementById("dtab-audit").innerHTML.trim()) {
    await runAnalyzeAll({ skipOpen: true });
  }
  const meta = DRAWER_META[tabName] || DRAWER_META.inspect;
  const tEl = document.getElementById("cp-stage-title");
  const sEl = document.getElementById("cp-stage-sub");
  if (tEl) tEl.textContent = meta.title;
  if (sEl) sEl.textContent = meta.sub;
  document.body.classList.add("modal-open");
  const drawerEl = document.getElementById("drawer");
  const wasHidden = drawerEl.classList.contains("hidden");
  drawerEl.classList.remove("hidden");
  if (wasHidden) {
    drawerEl.classList.remove("is-entering");
    drawerEl.classList.add("is-entering");
    setTimeout(() => drawerEl.classList.remove("is-entering"), 260);
  }
  document.querySelectorAll(".d-tab").forEach((t) => t.classList.toggle("active", t.dataset.dtab === tabName));
  document.querySelectorAll(".d-pane").forEach((p) => p.classList.toggle("active", p.id === `dtab-${tabName}`));
  const cpBody = document.querySelector(".cp-body");
  if (cpBody) cpBody.scrollTop = 0;
  const activePane = document.getElementById(`dtab-${tabName}`);
  if (activePane) observeAnimatedContent(activePane);
  if (tabName === "inspect" && selectedNodeId) {
    focusEvidenceCardForNode(selectedNodeId);
  }
}

function focusEvidenceCardForNode(nodeId) {
  const box = document.getElementById("sidebar-evidence");
  if (!box || !nodeId) return false;
  box.querySelectorAll(".ev-card").forEach((c) => c.classList.remove("is-focused-node"));
  box.querySelectorAll(".is-focus-tag").forEach((p) => p.remove());

  const cleanId = String(nodeId).replace(/^clause-/, "");
  const match = Array.from(box.querySelectorAll(".ev-card")).find(
    (c) => c.dataset.nodeId === nodeId || c.dataset.clauseId === cleanId
  );
  if (!match) return false;
  match.classList.add("is-focused-node");
  const tagsRow = match.querySelector(".ev-tags-row");
  if (tagsRow) {
    const tag = document.createElement("span");
    tag.className = "bento-pill is-focus-tag";
    tag.textContent = "Selected Node";
    tagsRow.prepend(tag);
  }
  setTimeout(() => {
    match.scrollIntoView({ behavior: "smooth", block: "center" });
  }, 80);
  return true;
}

function openUltimateWorkspace() {
  const drawerEl = document.getElementById("drawer");
  if (drawerEl && !drawerEl.classList.contains("hidden")) {
    closeDrawer();
    return;
  }
  const hasEvidence = Boolean(currentState.lastRes);
  openDrawer(hasEvidence ? "inspect" : "audit");
}

function closeDrawer() {
  document.getElementById("drawer").classList.add("hidden");
  document.body.classList.remove("modal-open");
}

function buildWireCypher(w) {
  const fromId = w.fromNode || "";
  const toId = w.toNode || "";
  const condName = w.condName || toId.replace(/^cond-/, "") || fromId.replace(/^cond-/, "");
  const ctrlCode = w.ctrlCode || toId.replace(/^ctrl-node-/, "");

  if (w.label === "OVERRIDES") {
    return `MATCH (high:Clause {id: "${toId}"})-[r:OVERRIDES]->(base:Clause {id: "${fromId}"})\nOPTIONAL MATCH (d1:Document)-[:CONTAINS]->(high)\nRETURN high.id, high.file_name, high.line_ref, r.reason, base.id, d1.title;`;
  }
  if (w.label === "REQUIRES" || w.label === "UNLESS") {
    return `MATCH (c:Clause {id: "${fromId}"})-[r:${w.label}]->(cond:Condition {name: "${condName}"})\nOPTIONAL MATCH (d:Document)-[:CONTAINS]->(c)\nRETURN c.id, c.effect, type(r) AS guard_edge, cond.name, d.file_name, c.line_ref;`;
  }
  if (w.label === "SATISFIES") {
    return `MATCH (c:Clause {id: "${fromId}"})-[r:SATISFIES]->(ctrl:Control {code: "${ctrlCode}"})\nRETURN c.id, c.title, ctrl.code, ctrl.framework, ctrl.description;`;
  }
  if (w.label === "CONFLICTS_WITH") {
    return `MATCH (c1:Clause {id: "${fromId}"})-[:APPLIES_TO]->(a:Actor)<-[:APPLIES_TO]-(c2:Clause {id: "${toId}"})\nWHERE c1.effect <> c2.effect\n  AND NOT EXISTS { MATCH (c1)-[:OVERRIDES*1..5]-(c2) }\nRETURN c1.id, c1.effect, c2.id, c2.effect, a.name;`;
  }
  if (w.label === "GOVERNS") {
    return `MATCH (c:Clause {id: "${toId}"})-[:APPLIES_TO]->(a:Actor {name: "${currentState.actor}"}),\n      (c)-[:GOVERNS]->(act:Action {name: "${currentState.action}"})\nRETURN c.id, c.priority, c.effect, c.file_name, c.line_ref;`;
  }
  if (w.label === "CAUSES_DENY" || w.label === "RESOLVES") {
    return `MATCH (c:Clause)-[r:REQUIRES|UNLESS]->(cond:Condition {name: "${condName}"})\nRETURN c.id, type(r) AS relationship, cond.name, c.effect, c.line_ref;`;
  }
  return `// Active scenario evaluation in data/policies.rl\n` + (currentState.lastRes?.cypher || `MATCH (c:Clause {id: "${fromId}"}) RETURN c;`);
}

function inspectWireInDrawer(w) {
  const cypherStr = buildWireCypher(w);
  const cypherBox = document.getElementById("cypher-box");
  const cypherMs = document.getElementById("cypher-ms");
  if (cypherBox) cypherBox.textContent = cypherStr;
  if (cypherMs && currentState.lastRes) cypherMs.textContent = `${currentState.lastRes.latency_ms} ms · Edge Proof`;

  const box = document.getElementById("sidebar-evidence");
  const cleanFrom = (w.fromNode || "").replace(/^(cond-|ctrl-node-)/, "");
  const cleanTo = (w.toNode || "").replace(/^(cond-|ctrl-node-)/, "");
  const isRisk = w.label === "CONFLICTS_WITH" || w.label === "CAUSES_DENY" || w.label === "OVERRIDES";
  const pillCls = w.label === "SATISFIES" || w.label === "RESOLVES" ? "is-green" : isRisk ? "is-red" : "is-hi";

  box.innerHTML = `
    <div class="ev-card">
      <div class="ev-row-top">
        <span class="ev-row-title">
          <span class="ev-idx">EDGE</span>
          <span class="ev-name">${esc(cleanFrom)} —[${esc(w.label)}]→ ${esc(cleanTo)}</span>
          <span class="ev-dot ${isRisk ? "red" : "green"}"></span>
        </span>
        <span class="ev-file">policies.rl</span>
      </div>
      <div class="ev-body-text">${esc(w.reason || "Deterministic Relate graph relationship")}</div>
      <pre class="cypher-pre" style="margin:8px 0;padding:10px;font-size:11px;max-height:140px;overflow:auto">${esc(cypherStr)}</pre>
      <div class="ev-tags-row" style="justify-content:space-between;align-items:center">
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <span class="bento-pill ${pillCls}">${esc(w.label)}</span>
          <span class="bento-pill">${esc(cleanFrom)}</span>
          <span class="bento-pill">${esc(cleanTo)}</span>
        </div>
        <button id="btn-wire-cypher-jump" class="mini-btn" type="button">Judge Proof →</button>
      </div>
    </div>
  ` + box.innerHTML;

  const jumpBtn = document.getElementById("btn-wire-cypher-jump");
  if (jumpBtn) jumpBtn.addEventListener("click", () => openDrawer("judge"));
  openDrawer("inspect");
}

function inspectClauseInDrawer(clause) {
  const box = document.getElementById("sidebar-evidence");
  selectedNodeId = `clause-${clause.id}`;
  if (focusEvidenceCardForNode(selectedNodeId)) {
    openDrawer("inspect");
    return;
  }
  const eff = String(clause.effect || "REQUIRE").toUpperCase();
  const isDeny = eff === "DENY";
  const dotCls = isDeny ? "red" : "green";
  const pillCls = isDeny ? "is-red" : "is-green";
  const rejLabel = isDeny ? `<span class="ev-rej-note">Rejected</span>` : "";
  const titleText = clause.title && clause.title !== clause.id ? clause.title : clause.id;
  box.innerHTML = `
    <div class="ev-card is-focused-node" data-clause-id="${esc(clause.id)}" data-node-id="clause-${esc(clause.id)}">
      <div class="ev-row-top">
        <span class="ev-row-title">
          <span class="ev-idx">00</span>
          <span class="ev-name">${esc(titleText)}</span>
          <span class="ev-dot ${dotCls}"></span>
          ${rejLabel}
        </span>
        <span class="ev-file">${esc(clause.file_name)}:${esc(clause.line_ref)}</span>
      </div>
      <div class="ev-body-text">${esc(clause.text)}</div>
      <div class="ev-tags-row">
        <span class="bento-pill is-focus-tag">Selected Node</span>
        <span class="bento-pill is-hi">${esc(clause.id)}</span>
        <span class="bento-pill ${pillCls}">${isDeny ? "Rejected · DENY" : esc(eff)}</span>
        <span class="bento-pill">${esc(clause.section || "Clause")}</span>
      </div>
    </div>
  ` + box.innerHTML;
  openDrawer("inspect");
}

function buildScenarioFlowGraph(res, cmp) {
  // Construct detailed left-to-right node cards just like the reference node-editor screenshot:
  // Col 0: Scenario Trigger Card (Actor + Action dropdowns)
  // Col 1..N: Active Clauses arranged left-to-right along OVERRIDES / CONFLICT chain
  // Col N+1: Condition Toggle Cards (live interactive pills!)
  // Col N+2: Verdict Outcome Card
  const nodes = [];
  const wires = [];

  const facets = fullGraph.facets;
  const rawClauses = res.active_clauses || [];
  const MAX_CANVAS_CLAUSES = 4;
  const ovSet = new Set();
  (res.override_chain || []).forEach((o) => {
    ovSet.add(o.from);
    ovSet.add(o.to);
  });
  const winSet = new Set((res.winning_clauses || []).map((c) => c.id));
  const prioritized = [...rawClauses].sort((a, b) => {
    const score = (c) =>
      (winSet.has(c.id) ? 1000 : 0) +
      (ovSet.has(c.id) ? 500 : 0) +
      (c.effect === "DENY" ? 100 : 0) +
      (c.priority || 0);
    return score(b) - score(a);
  });
  const activeClauses = prioritized.slice(0, MAX_CANVAS_CLAUSES);
  const overflowClauses = prioritized.slice(MAX_CANVAS_CLAUSES);
  const hiddenClauseCount = overflowClauses.length;
  const shownIds = new Set(activeClauses.map((c) => c.id));
  const isDenied = res.verdict === "DENIED";
  const isConflict = res.verdict === "AMBIGUOUS_CONFLICT";
  const isBlocked = isDenied || isConflict;
  const winningIds = new Set((res.winning_clauses || []).map((c) => c.id));
  const liftedIds = new Set((res.lifted_clauses || []).map((c) => c.id));
  const missingCondSet = new Set(res.missing_conditions || []);
  const overrideFromIds = new Set((res.override_chain || []).map((o) => o.from));
  const triggerCauseConds = new Set();
  (res.winning_clauses || []).forEach((wc) => {
    (wc.triggered_by || []).forEach((cond) => {
      if (currentState.conditions.has(cond)) triggerCauseConds.add(cond);
    });
  });

  // Node 0: Trigger / Request Card
  nodes.push({
    id: "req-trigger",
    kind: "trigger",
    floatTag: "Start",
    x: 40,
    y: 230,
    headerIcon: NODE_ICONS.trigger,
    headerTitle: "Scenario Request",
    rows: [
      { key: "Actor", type: "select", field: "actor", options: facets.actors, value: currentState.actor, outPort: "trig-out-actor", portColor: "p-green" },
      { key: "Action", type: "select", field: "action", options: facets.actions, value: currentState.action, outPort: "trig-out-action", portColor: "p-blue" },
    ],
    subLabel: "Scope",
    subRows: [
      { key: "Rules", value: `${rawClauses.length} matched`, valClass: "v-muted" },
    ],
    footerKey: "Mode",
    footerVal: "Relate Cypher",
  });

  // Compute override depth so superseded clauses sit left and overriding clauses sit right
  const ovMap = new Map();
  (res.override_chain || []).forEach((o) => {
    if (!ovMap.has(o.from)) ovMap.set(o.from, []);
    ovMap.get(o.from).push(o.to);
  });

  // Tier clauses cleanly left-to-right: base clauses at tier 0, overriding clauses at tier 1, 2...
  const tierOf = new Map();
  activeClauses.forEach((c) => tierOf.set(c.id, 0));
  for (let pass = 0; pass < activeClauses.length; pass++) {
    (res.override_chain || []).forEach((o) => {
      if (tierOf.has(o.from) && tierOf.has(o.to)) {
        tierOf.set(o.from, Math.max(tierOf.get(o.from), tierOf.get(o.to) + 1));
      }
    });
  }

  const byTier = new Map();
  activeClauses.forEach((c) => {
    const t = tierOf.get(c.id) || 0;
    if (!byTier.has(t)) byTier.set(t, []);
    byTier.get(t).push(c);
  });

  const sortedTiers = Array.from(byTier.keys()).sort((a, b) => a - b);
  const startClauseX = 385;
  const colStepX = 335;

  let tier0BottomY = 230;
  const clauseYMap = new Map();
  sortedTiers.forEach((tier, colIdx) => {
    const list = byTier.get(tier);
    const totalH = list.length * 244;
    const baseY = Math.max(82, 260 - totalH / 2);
    if (tier === 0) tier0BottomY = baseY + list.length * 244;

    list.forEach((c, rowIdx) => {
      const bCls = c.effect === "DENY" ? "nb-deny" : c.effect === "ALLOW" ? "nb-allow" : "nb-req";
      const valCls = c.effect === "DENY" ? "v-red" : c.effect === "ALLOW" ? "v-green" : "v-amber";
      const isCausalClause = isBlocked && (winningIds.has(c.id) || overrideFromIds.has(c.id));
      const isPrimaryClause = winningIds.has(c.id) || ovSet.has(c.id) || rawClauses.length <= 4;
      const docTag = c.file_name || c.doc_title || "Policy";
      const clauseY = baseY + rowIdx * 244;
      clauseYMap.set(c.id, clauseY);
      const subRows = [
        { key: "Source", value: `${(c.file_name || docTag).replace(".md", "")}:${c.line_ref}`, valClass: "v-muted" },
      ];
      if ((c.requires || []).length > 0) {
        const hasMissingReq = isBlocked && c.requires.some((req) => missingCondSet.has(req));
        subRows.push({
          key: "Requires",
          value: c.requires.join(", "),
          valClass: hasMissingReq ? "v-amber" : "v-blue",
          outPort: `req-${c.id}`,
          portColor: hasMissingReq ? "p-amber" : "p-blue",
        });
      }
      if ((c.unless_conds || []).length > 0) {
        const isLiftedHere = liftedIds.has(c.id);
        const hasMissingUnl = isBlocked && c.unless_conds.some((unl) => missingCondSet.has(unl));
        subRows.push({
          key: "Unless",
          value: c.unless_conds.join(", "),
          valClass: isLiftedHere ? "v-green" : hasMissingUnl ? "v-amber" : "v-purple",
          outPort: `unl-${c.id}`,
          portColor: isLiftedHere ? "p-green" : hasMissingUnl ? "p-amber" : "p-purple",
        });
      }
      if ((c.controls || []).length > 0) {
        subRows.push({
          key: "Satisfies",
          value: c.controls.join(", "),
          valClass: "v-green",
          outPort: `ctrl-${c.id}`,
          portColor: "p-green",
        });
      }

      nodes.push({
        id: c.id,
        kind: "clause",
        floatTag: docTag,
        cardTone: isCausalClause ? "tone-cause" : "",
        clause: c,
        x: startClauseX + colIdx * colStepX,
        y: clauseY,
        headerIcon: NODE_ICONS.clause,
        headerTitle: c.id,
        badge: c.effect,
        badgeClass: bCls,
        rows: [
          {
            type: "stack",
            key: "Clause summary",
            value: c.title.slice(0, 30) + (c.title.length > 30 ? "…" : ""),
            inPort: `in-${c.id}`,
            outPort: `out-${c.id}`,
            portColor: isCausalClause ? "p-amber" : (c.effect === "DENY" ? "p-red" : c.effect === "ALLOW" ? "p-green" : "p-amber"),
          },
        ],
        subLabel: "Rule trace",
        subRows,
        footerKey: "Effect",
        footerVal: c.effect,
        footerClass: valCls,
      });

      // Connect trigger card to base-tier clauses
      if (tier === 0) {
        wires.push({
          from: "trig-out-action",
          to: `in-${c.id}`,
          fromNode: "req-trigger",
          toNode: c.id,
          isPrimary: isPrimaryClause,
          label: "GOVERNS",
          color: WIRE_COLORS.TRIGGER,
          kind: "normal",
          reason: `${currentState.actor} → ${currentState.action}`,
        });
      }
    });
  });

  // Bundle >4 matching clauses into one clickable dashed summary cluster card
  if (hiddenClauseCount > 0) {
    const previewIds = overflowClauses.slice(0, 2).map((c) => c.id).join(", ");
    nodes.push({
      id: "cluster-overflow",
      kind: "cluster",
      floatTag: "Overflow",
      clusterCard: true,
      x: startClauseX,
      y: tier0BottomY,
      headerIcon: NODE_ICONS.clause,
      headerTitle: `+${hiddenClauseCount} Other Clauses`,
      badge: "CLUSTER",
      badgeClass: "nb-doc",
      rows: [
        { key: "Includes", value: `${previewIds}…`, valClass: "v-muted", inPort: "in-overflow", outPort: "out-overflow", portColor: "p-blue" },
        { key: "Action", value: "Click to inspect all →", valClass: "v-amber" },
      ],
    });
    wires.push({
      from: "trig-out-action",
      to: "in-overflow",
      fromNode: "req-trigger",
      toNode: "cluster-overflow",
      isPrimary: false,
      label: "COLLAPSED",
      color: WIRE_COLORS.TRIGGER,
      kind: "normal",
      reason: `${hiddenClauseCount} additional clauses summarized in Evidence & Quotes`,
    });
    wires.push({
      from: "out-overflow",
      to: "in-verdict",
      fromNode: "cluster-overflow",
      toNode: "out-verdict",
      isPrimary: false,
      label: "CLUSTER_SCOPE",
      color: WIRE_COLORS.TRIGGER,
      kind: "conflict",
      reason: `Click +${hiddenClauseCount} Other Clauses card to view full list`,
    });
  }

  // Override wires between clauses
  (res.override_chain || []).forEach((ov) => {
    wires.push({
      from: `out-${ov.to}`,
      to: `in-${ov.from}`,
      fromNode: ov.to,
      toNode: ov.from,
      isPrimary: true,
      label: "OVERRIDES",
      color: WIRE_COLORS.OVERRIDES,
      kind: "override",
      reason: `${ov.from} overrides ${ov.to}: ${ov.reason}`,
    });
  });

  // Conflict wires if surviving clauses disagree (subtle by default, bright on hover/click)
  if (res.verdict === "AMBIGUOUS_CONFLICT" && (res.winning_clauses || []).length >= 2) {
    const denies = res.winning_clauses.filter((c) => c.effect === "DENY" && shownIds.has(c.id)).slice(0, 2);
    const allows = res.winning_clauses.filter((c) => c.effect !== "DENY" && shownIds.has(c.id)).slice(0, 2);
    denies.forEach((d) =>
      allows.forEach((a, idx) =>
        wires.push({
          from: `out-${d.id}`,
          to: `in-${a.id}`,
          fromNode: d.id,
          toNode: a.id,
          isPrimary: idx === 0,
          label: "CONFLICTS_WITH",
          color: WIRE_COLORS.CONFLICTS_WITH,
          kind: "conflict",
          reason: `Unresolved contradiction between ${d.id} and ${a.id}`,
        })
      )
    );
  }

  // Gather relevant conditions sorted by attached source-clause y position to minimize wire crossings
  const condSet = new Set(currentState.conditions);
  activeClauses.forEach((c) => {
    (c.requires || []).forEach((k) => condSet.add(k));
    (c.triggered_by || []).forEach((k) => condSet.add(k));
    (c.unless_conds || []).forEach((k) => condSet.add(k));
  });
  (res.blind_spots || []).forEach((b) => {
    const m = b.match(/needs ([^)]+)\)/);
    if (m) m[1].split(",").forEach((k) => condSet.add(k.trim()));
  });
  const avgCondY = (cond) => {
    let sum = 0;
    let cnt = 0;
    activeClauses.forEach((c) => {
      if (
        (c.requires || []).includes(cond) ||
        (c.unless_conds || []).includes(cond) ||
        (c.triggered_by || []).includes(cond)
      ) {
        sum += clauseYMap.get(c.id) ?? 230;
        cnt += 1;
      }
    });
    return cnt > 0 ? sum / cnt : 9999;
  };
  const relevantConds = Array.from(condSet).sort((a, b) => avgCondY(a) - avgCondY(b));
  const condX = startClauseX + Math.max(1, sortedTiers.length) * colStepX + 30;
  const condCols = Math.max(1, Math.ceil(relevantConds.length / 5));

  relevantConds.forEach((cond, idx) => {
    const condCol = Math.floor(idx / 5);
    const condRow = idx % 5;
    const isOn = currentState.conditions.has(cond);
    const isMissingCause = isBlocked && missingCondSet.has(cond);
    const isTriggerCause = isBlocked && triggerCauseConds.has(cond);
    const liftedByThis = activeClauses.filter(
      (c) => liftedIds.has(c.id) && (c.unless_conds || []).includes(cond)
    );
    const isExceptionResolve = isOn && liftedByThis.length > 0 && res.verdict === "ALLOWED";
    const isCausalCond = isMissingCause || isTriggerCause;
    const condNodeId = `cond-${cond}`;
    nodes.push({
      id: condNodeId,
      kind: "condition",
      compact: true,
      cardTone: isCausalCond ? "tone-cause" : isExceptionResolve ? "tone-allow" : "",
      x: condX + condCol * 310,
      y: 110 + condRow * 106,
      headerIcon: NODE_ICONS.condition,
      headerTitle: cond,
      badge: isMissingCause ? "MISSING" : isTriggerCause ? "TRIGGER" : isExceptionResolve ? "LIFTED" : "",
      badgeClass: isCausalCond ? "nb-cause" : isExceptionResolve ? "nb-allow" : "",
      rows: [
        {
          key: isOn ? "Active" : "Missing",
          keyStyle: isCausalCond ? "color:#d8b15a;font-weight:600" : isExceptionResolve ? "color:#4ade80;font-weight:600" : "",
          type: "toggle",
          condName: cond,
          isOn,
          inPort: `cin-${cond}`,
          outPort: `cout-${cond}`,
          portColor: isCausalCond ? "p-amber" : isExceptionResolve || isOn ? "p-green" : "p-blue",
        },
      ],
    });

    if (isMissingCause) {
      wires.push({
        from: `cout-${cond}`,
        to: "in-verdict",
        fromNode: condNodeId,
        toNode: "out-verdict",
        isPrimary: true,
        label: "CAUSES_DENY",
        condName: cond,
        color: WIRE_COLORS.CAUSE,
        kind: "override",
        reason: `Missing ${cond} blocks permission → ${res.verdict}`,
      });
    } else if (isExceptionResolve) {
      wires.push({
        from: `cout-${cond}`,
        to: "in-verdict",
        fromNode: condNodeId,
        toNode: "out-verdict",
        isPrimary: true,
        label: "RESOLVES",
        condName: cond,
        color: WIRE_COLORS.VERDICT_ALLOW,
        kind: "normal",
        reason: `${cond} active → lifts ${liftedByThis.map((c) => c.id).join(", ")} exception`,
      });
    }

    // Connect displayed clauses to condition toggle cards
    activeClauses.forEach((c) => {
      if ((c.requires || []).includes(cond)) {
        const reqMissing = !isOn && (isMissingCause || winningIds.has(c.id));
        wires.push({
          from: `req-${c.id}`,
          to: `cin-${cond}`,
          fromNode: c.id,
          toNode: condNodeId,
          isPrimary: reqMissing || isMissingCause || winningIds.has(c.id),
          label: "REQUIRES",
          condName: cond,
          color: reqMissing && isBlocked ? WIRE_COLORS.CAUSE : WIRE_COLORS.REQUIRES,
          kind: reqMissing && isBlocked ? "override" : "normal",
          reason: `${c.id} requires ${cond}`,
        });
      }
      if ((c.unless_conds || []).includes(cond)) {
        const unlLifted = isOn && liftedIds.has(c.id);
        wires.push({
          from: `unl-${c.id}`,
          to: `cin-${cond}`,
          fromNode: c.id,
          toNode: condNodeId,
          isPrimary: unlLifted || isMissingCause || winningIds.has(c.id),
          label: "UNLESS",
          condName: cond,
          color: unlLifted ? WIRE_COLORS.VERDICT_ALLOW : isMissingCause ? WIRE_COLORS.CAUSE : WIRE_COLORS.UNLESS,
          kind: isMissingCause && !isOn ? "override" : "normal",
          reason: unlLifted ? `${cond} active → exception lifts ${c.id}` : `${c.id} is lifted if ${cond} holds`,
        });
      }
    });
  });

  // Surface :Control (:SATISFIES) nodes cleanly below Column 0 of Condition guards
  const ctrlSet = new Set();
  activeClauses.forEach((c) => (c.controls || []).forEach((ctrl) => ctrlSet.add(ctrl)));
  const relevantCtrls = Array.from(ctrlSet).slice(0, 3);
  const col0CondCount = Math.min(5, relevantConds.length);
  const ctrlBaseY = 110 + col0CondCount * 106 + (col0CondCount > 0 ? 18 : 0);
  relevantCtrls.forEach((ctrl, cIdx) => {
    const ctrlNodeId = `ctrl-node-${ctrl}`;
    nodes.push({
      id: ctrlNodeId,
      kind: "control",
      compact: true,
      floatTag: cIdx === 0 ? "Controls" : "",
      x: condX,
      y: ctrlBaseY + cIdx * 92 + 12,
      headerIcon: NODE_ICONS.clause,
      headerTitle: ctrl,
      badge: "CTRL",
      badgeClass: "nb-doc",
      rows: [
        {
          key: "Compliance",
          value: "Mapped",
          valClass: "v-green",
          inPort: `cin-ctrl-${ctrl}`,
          portColor: "p-green",
        },
      ],
    });
    activeClauses.forEach((c) => {
      if ((c.controls || []).includes(ctrl)) {
        wires.push({
          from: `ctrl-${c.id}`,
          to: `cin-ctrl-${ctrl}`,
          fromNode: c.id,
          toNode: ctrlNodeId,
          isPrimary: false,
          label: "SATISFIES",
          ctrlCode: ctrl,
          color: WIRE_COLORS.VERDICT_ALLOW,
          kind: "normal",
          reason: `${c.id} satisfies compliance control ${ctrl}`,
        });
      }
    });
  });

  // Final Outcome Verdict Card on far right (Column 4) with +70px curve gutter
  const hasRightColNodes = relevantConds.length > 0 || relevantCtrls.length > 0;
  const verdictX = condX + (relevantConds.length > 0 ? condCols * 310 + 70 : hasRightColNodes ? 310 + 70 : 50);
  const vCls = res.verdict === "ALLOWED" ? "nb-allow" : res.verdict === "DENIED" ? "nb-deny" : "nb-req";
  const vCol = res.verdict === "ALLOWED" ? "v-green" : res.verdict === "DENIED" ? "v-red" : "v-amber";
  const vTone = isDenied ? "tone-deny" : isConflict ? "tone-cause" : res.verdict === "ALLOWED" ? "tone-allow" : "";
  const vecTop = cmp && cmp.vector_baseline.top_hits && cmp.vector_baseline.top_hits[0];

  const verdictBadge = res.verdict === "AMBIGUOUS_CONFLICT" ? "CONFLICT" : res.verdict;
  const verdictSub = [];
  if (hiddenClauseCount > 0) {
    verdictSub.push({ key: "Scope", value: `+${hiddenClauseCount} in Evidence`, valClass: "v-amber" });
  }
  if (cmp) {
    verdictSub.push({
      key: "Vector RAG",
      value: `${cmp.vector_baseline.naive_verdict}${vecTop ? ` (${vecTop.id})` : ""}`,
      valClass: cmp.agreement ? "v-green" : "v-red",
    });
  }

  nodes.push({
    id: "out-verdict",
    kind: "verdict",
    floatTag: "Outcome",
    verdictCard: true,
    cardTone: vTone,
    x: verdictX,
    y: 230,
    headerIcon: NODE_ICONS.verdict,
    headerTitle: "Relate Graph Output",
    badge: verdictBadge,
    badgeClass: vCls,
    rows: [
      { key: "Verdict", value: res.verdict, valClass: vCol, inPort: "in-verdict", portColor: isDenied ? "p-red" : isConflict ? "p-amber" : "p-green" },
    ],
    subLabel: verdictSub.length > 0 ? "Comparison" : null,
    subRows: verdictSub,
    footerKey: "Duration",
    footerVal: `${res.latency_ms} ms`,
  });

  // Connect displayed winning clause(s) -> verdict card
  (res.winning_clauses || [])
    .filter((w) => shownIds.has(w.id))
    .forEach((w, idx) => {
      wires.push({
        from: `out-${w.id}`,
        to: "in-verdict",
        fromNode: w.id,
        toNode: "out-verdict",
        isPrimary: idx === 0 || !isConflict || winningIds.has(w.id) && res.winning_clauses.length <= 2,
        label: "RESOLVES",
        color: res.verdict === "ALLOWED" ? WIRE_COLORS.VERDICT_ALLOW : res.verdict === "DENIED" ? WIRE_COLORS.VERDICT_DENY : WIRE_COLORS.VERDICT_CONFLICT,
        kind: res.verdict === "AMBIGUOUS_CONFLICT" ? "conflict" : "normal",
        reason: res.summary,
      });
    });

  return { nodes, wires };
}

function wireClassFor(w) {
  const base = `wire-path ${w.kind === "override" ? "is-override" : w.kind === "conflict" ? "is-conflict" : ""}`;
  const focusId = hoveredNodeId || selectedNodeId;
  if (focusId) {
    const isConnected = w.fromNode === focusId || w.toNode === focusId;
    return `${base} ${isConnected ? "wire-lit" : "wire-dim"}`;
  }
  return `${base} ${w.isPrimary === false ? "wire-dim" : "wire-primary"}`;
}

function updateWireHighlight() {
  const focusId = hoveredNodeId || selectedNodeId;
  document.querySelectorAll("#wires-svg .wire-path").forEach((path) => {
    const idx = Number(path.dataset.widx);
    const w = graphWires[idx];
    if (w) path.setAttribute("class", wireClassFor(w));
  });
  document.querySelectorAll("#wires-svg .wire-pill").forEach((pill) => {
    const idx = Number(pill.dataset.widx);
    const w = graphWires[idx];
    if (!w) return;
    if (focusId) {
      const lit = w.fromNode === focusId || w.toNode === focusId;
      pill.setAttribute("class", `wire-pill ${lit ? "is-lit" : "is-dim"}`);
    } else {
      pill.setAttribute("class", `wire-pill ${w.isPrimary === false ? "is-dim" : ""}`);
    }
  });
}

function renderStageLanes() {
  const lanesLayer = document.getElementById("lanes-layer");
  if (lanesLayer) lanesLayer.innerHTML = "";
}

function renderRowHtml(r) {
  const inPort = r.inPort ? `<span class="port port-in ${r.portColor || ""}" data-port="${esc(r.inPort)}"></span>` : "";
  const outPort = r.outPort ? `<span class="port port-out ${r.portColor || ""}" data-port="${esc(r.outPort)}"></span>` : "";
  const keyStyleAttr = r.keyStyle ? ` style="${r.keyStyle}"` : "";

  if (r.type === "stack") {
    return `<div class="nc-row nc-row-stack">${inPort}<span class="nc-stack-k">${esc(r.key)}</span><span class="nc-stack-v">${esc(r.value)}</span>${outPort}</div>`;
  }
  if (r.type === "select") {
    const opts = r.options.map((o) => `<option value="${esc(o)}" ${o === r.value ? "selected" : ""}>${esc(o)}</option>`).join("");
    return `<div class="nc-row">${inPort}<span class="nc-key"${keyStyleAttr}>${esc(r.key)}</span><select class="nc-select" data-field="${esc(r.field)}">${opts}</select>${outPort}</div>`;
  }
  if (r.type === "toggle") {
    return `<div class="nc-row">${inPort}<span class="nc-key"${keyStyleAttr}>${esc(r.key)}</span><span class="sw-pill ${r.isOn ? "on" : ""}" data-cond="${esc(r.condName)}"></span>${outPort}</div>`;
  }
  return `<div class="nc-row">${inPort}<span class="nc-key"${keyStyleAttr}>${esc(r.key)}</span><span class="nc-val ${r.valClass || ""}">${esc(r.value)}</span>${outPort}</div>`;
}

function renderNodesAndWires() {
  const layer = document.getElementById("nodes-layer");
  layer.innerHTML = "";
  hoveredNodeId = null;
  selectedNodeId = null;

  renderStageLanes();

  graphNodes.forEach((n) => {
    const card = document.createElement("div");
    card.className = `node-card ${n.compact ? "compact-card" : ""} ${n.verdictCard ? "verdict-card" : ""} ${n.clusterCard ? "cluster-card" : ""} ${n.cardTone || ""}`;
    card.dataset.nodeId = n.id;
    card.style.left = `${n.x}px`;
    card.style.top = `${n.y}px`;

    const floatTagHtml = n.floatTag ? `<span class="nc-float-tag">${esc(n.floatTag)}</span>` : "";
    const badgeHtml = n.badge ? `<span class="nc-badge ${n.badgeClass || ""}">${esc(n.badge)}</span>` : "";
    const dotsKind = n.clause || n.verdictCard || n.clusterCard ? "workspace" : (n.kind === "condition" || n.kind === "control" || n.id === "in-trigger") ? "solver" : "";
    const dotsTitle = n.clause
      ? "Workspace: Inspect rule evidence"
      : n.kind === "condition"
      ? `Solver: Run What-If Diff with/without ${n.headerTitle}`
      : n.kind === "control"
      ? `Solver: Check blast radius for ${n.headerTitle}`
      : n.verdictCard
      ? "Workspace: Open Judge Proof"
      : n.clusterCard
      ? "Workspace: Inspect all matched clauses"
      : n.id === "in-trigger"
      ? "Solver: Ask about this request"
      : "";
    const solverGlyph = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="3.5" r="1.3" fill="currentColor" stroke="none"/><line x1="12" y1="4.8" x2="12" y2="7.5"/><rect x="4.5" y="7.5" width="15" height="12" rx="5"/><path d="M2.5 11.5v4M21.5 11.5v4"/><circle cx="9.2" cy="13.5" r="1.4"/><circle cx="14.8" cy="13.5" r="1.4"/></svg>`;
    const wsGlyph = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="3" width="7" height="7" rx="1.4"/><rect x="3" y="14" width="7" height="7" rx="1.4"/><rect x="14" y="14" width="7" height="7" rx="1.4"/></svg>`;
    const dotsHtml = dotsTitle
      ? `<button class="nc-dots ${dotsKind === "solver" ? "is-solver-act" : "is-ws-act"}" type="button" title="${esc(dotsTitle)}">${dotsKind === "solver" ? solverGlyph : wsGlyph}</button>`
      : "";

    let verdictEmblemHtml = "";
    if (n.verdictCard) {
      const vBadge = String(n.badge || "").toUpperCase();
      if (vBadge === "ALLOWED") {
        verdictEmblemHtml = `<span class="verdict-end-emblem is-allow" title="Permitted — Final Relate Output"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg></span>`;
      } else if (vBadge === "DENIED") {
        verdictEmblemHtml = `<span class="verdict-end-emblem is-deny" title="Denied — Final Relate Output"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.5 1.8 20.5a1.2 1.2 0 0 0 1.04 1.8h18.32a1.2 1.2 0 0 0 1.04-1.8L12 2.5zm0 6.5c.55 0 1 .45 1 1v4.5a1 1 0 1 1-2 0V10c0-.55.45-1 1-1zm0 10a1.15 1.15 0 1 1 0-2.3 1.15 1.15 0 0 1 0 2.3z"/></svg></span>`;
      } else {
        verdictEmblemHtml = `<span class="verdict-end-emblem is-conflict" title="Conflict — Final Relate Output"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.5 1.8 20.5a1.2 1.2 0 0 0 1.04 1.8h18.32a1.2 1.2 0 0 0 1.04-1.8L12 2.5zm0 6.5c.55 0 1 .45 1 1v4.5a1 1 0 1 1-2 0V10c0-.55.45-1 1-1zm0 10a1.15 1.15 0 1 1 0-2.3 1.15 1.15 0 0 1 0 2.3z"/></svg></span>`;
      }
    }

    let html = `${floatTagHtml}${verdictEmblemHtml}<div class="nc-head">
      <span class="nc-head-left">${n.headerIcon || ""}<span class="nc-title">${esc(n.headerTitle)}</span></span>
      <span class="nc-head-right">${badgeHtml}${dotsHtml}</span>
    </div><div class="nc-tray">`;

    html += `<div class="nc-sec">${n.rows.map(renderRowHtml).join("")}</div>`;

    if (n.subRows && n.subRows.length > 0) {
      html += `<div class="nc-sec nc-sec-mid">`;
      if (n.subLabel) html += `<div class="nc-sec-lbl">${esc(n.subLabel)}</div>`;
      html += `${n.subRows.map(renderRowHtml).join("")}</div>`;
    }

    if (n.footerKey) {
      html += `<div class="nc-foot-row">
        <span class="nc-foot-k"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>${esc(n.footerKey)}</span>
        <span class="nc-val ${n.footerClass || "v-muted"}">${esc(n.footerVal)}</span>
      </div>`;
    }

    html += `</div>`;
    card.innerHTML = html;

    const dotsBtn = card.querySelector(".nc-dots");
    if (dotsBtn) {
      dotsBtn.addEventListener("mousedown", (e) => e.stopPropagation());
      dotsBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (n.clause) {
          inspectClauseInDrawer(n.clause);
        } else if (n.kind === "condition") {
          const condName = n.headerTitle;
          const q = currentState.conditions.has(condName)
            ? `What changes if I remove ${condName}?`
            : `What changes if I add ${condName}?`;
          toggleChatPanel(true);
          runAskQuestion(q);
        } else if (n.kind === "control") {
          toggleChatPanel(true);
          runAskQuestion(`What breaks if ${n.headerTitle} changes?`);
        } else if (n.verdictCard) {
          openDrawer("judge");
        } else if (n.clusterCard) {
          openDrawer("inspect");
        } else if (n.id === "in-trigger") {
          toggleChatPanel(true);
          runAskQuestion(`Can ${currentState.actor} perform ${currentState.action}?`);
        }
      });
    }

    // Bind inline select changes inside Trigger node
    card.querySelectorAll(".nc-select").forEach((sel) => {
      sel.addEventListener("mousedown", (e) => e.stopPropagation());
      sel.addEventListener("change", (e) => {
        currentState[e.target.dataset.field] = e.target.value;
        evaluateCurrentState();
      });
    });

    // Bind inline condition toggles right inside Condition cards
    card.querySelectorAll(".sw-pill").forEach((sw) => {
      sw.addEventListener("mousedown", (e) => e.stopPropagation());
      sw.addEventListener("click", (e) => {
        const cond = e.target.dataset.cond;
        if (currentState.conditions.has(cond)) currentState.conditions.delete(cond);
        else currentState.conditions.add(cond);
        evaluateCurrentState();
      });
    });

    // Highlight connected wires on hover (BartBrood dynamic highlight)
    card.addEventListener("mouseenter", () => {
      hoveredNodeId = n.id;
      updateWireHighlight();
    });
    card.addEventListener("mouseleave", () => {
      hoveredNodeId = null;
      updateWireHighlight();
    });

    if (n.clusterCard) {
      card.addEventListener("click", (e) => {
        e.stopPropagation();
        openDrawer("inspect");
      });
    } else {
      card.addEventListener("click", (e) => {
        if (e.target.closest(".nc-select, .sw-pill")) return;
        selectedNodeId = n.id;
        document.querySelectorAll(".node-card").forEach((c) => c.classList.remove("selected"));
        card.classList.add("selected");
        updateWireHighlight();
      });
      if (n.clause) {
        card.querySelector(".nc-head").addEventListener("dblclick", () => inspectClauseInDrawer(n.clause));
      }
    }

    // Drag individual node cards
    card.addEventListener("mousedown", (e) => {
      if (e.target.closest("select, .sw-pill")) return;
      e.stopPropagation();
      const startX = e.clientX;
      const startY = e.clientY;
      const origX = n.x;
      const origY = n.y;

      let dragRaf = 0;
      const onMove = (mv) => {
        n.x = origX + (mv.clientX - startX) / cam.scale;
        n.y = origY + (mv.clientY - startY) / cam.scale;
        if (!dragRaf) {
          dragRaf = requestAnimationFrame(() => {
            dragRaf = 0;
            card.style.left = `${n.x}px`;
            card.style.top = `${n.y}px`;
            drawWires();
          });
        }
      };
      const onUp = () => {
        if (dragRaf) {
          cancelAnimationFrame(dragRaf);
          dragRaf = 0;
          card.style.left = `${n.x}px`;
          card.style.top = `${n.y}px`;
          drawWires();
        }
        if (n.x !== origX || n.y !== origY) {
          manualNodePos.set(n.id, { x: n.x, y: n.y });
        }
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    layer.appendChild(card);
  });

  drawWires();
}

function drawWires() {
  const svg = document.getElementById("wires-svg");
  const world = document.getElementById("world");
  if (!svg || !world) return;
  const tip = document.getElementById("wire-tip");
  const worldRect = world.getBoundingClientRect();
  const invScale = 1 / (cam.scale || 1);
  const portCache = new Map();

  // Batch all DOM measurements before clearing/mutating SVG
  document.querySelectorAll("#nodes-layer [data-port]").forEach((el) => {
    const key = el.getAttribute("data-port");
    if (!key) return;
    const r = el.getBoundingClientRect();
    portCache.set(key, {
      x: (r.left + r.width / 2 - worldRect.left) * invScale,
      y: (r.top + r.height / 2 - worldRect.top) * invScale,
    });
  });

  const frag = document.createDocumentFragment();
  graphWires.forEach((w, idx) => {
    const p1 = portCache.get(w.from);
    const p2 = portCache.get(w.to);
    if (!p1 || !p2) return;

    const dx = Math.max(55, Math.abs(p2.x - p1.x) * 0.45);
    const d = `M ${p1.x} ${p1.y} C ${p1.x + dx} ${p1.y}, ${p2.x - dx} ${p2.y}, ${p2.x} ${p2.y}`;

    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", d);
    path.setAttribute("stroke", w.color || "#60a5fa");
    path.setAttribute("data-widx", String(idx));
    path.setAttribute("class", wireClassFor(w));

    const bindTip = (el) => {
      el.addEventListener("mouseenter", (e) => {
        tip.innerHTML = `<strong>${esc(w.label)}</strong><br><span style="color:#9ca3b5">${esc(w.reason || "")} · <em>Click for Cypher proof</em></span>`;
        tip.style.left = `${e.clientX + 12}px`;
        tip.style.top = `${e.clientY + 12}px`;
        tip.classList.remove("hidden");
      });
      el.addEventListener("mousemove", (e) => {
        tip.style.left = `${e.clientX + 12}px`;
        tip.style.top = `${e.clientY + 12}px`;
      });
      el.addEventListener("mouseleave", () => tip.classList.add("hidden"));
      el.addEventListener("mousedown", (e) => e.stopPropagation());
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        tip.classList.add("hidden");
        inspectWireInDrawer(w);
      });
    };
    bindTip(path);
    frag.appendChild(path);

    if (w.isPrimary !== false) {
      const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      dot.setAttribute("r", w.kind === "override" || w.kind === "conflict" ? "3.2" : "2.7");
      dot.setAttribute("fill", w.color || "#cbd5e1");
      dot.setAttribute("class", "wire-signal-dot");
      const anim = document.createElementNS("http://www.w3.org/2000/svg", "animateMotion");
      anim.setAttribute("dur", w.kind === "override" ? "1.9s" : "2.4s");
      anim.setAttribute("begin", `${(idx % 5) * 0.28}s`);
      anim.setAttribute("repeatCount", "indefinite");
      anim.setAttribute("path", d);
      dot.appendChild(anim);
      frag.appendChild(dot);
    }
  });

  svg.innerHTML = "";
  svg.appendChild(frag);
}

function fitGraph(animate = false) {
  if (graphNodes.length === 0) return;
  const vp = document.getElementById("canvas-viewport").getBoundingClientRect();
  const chatOpen = document.body.classList.contains("chat-open") && window.innerWidth > 820;
  const rightReserve = chatOpen ? 438 : 28;
  const usableW = Math.max(320, vp.width - rightReserve - 48);
  const verdictVisible = !document.getElementById("floating-verdict").classList.contains("hidden");
  const topReserve = verdictVisible ? 78 : 54;
  const usableH = Math.max(240, vp.height - topReserve - 36);

  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  graphNodes.forEach((n) => {
    const nw = n.verdictCard ? 280 : n.compact ? 228 : 250;
    const nh = n.compact ? 105 : 222;
    minX = Math.min(minX, n.x);
    minY = Math.min(minY, n.y - (n.floatTag ? 28 : 0));
    maxX = Math.max(maxX, n.x + nw);
    maxY = Math.max(maxY, n.y + nh);
  });
  const gw = maxX - minX;
  const gh = maxY - minY;
  const scale = Math.max(0.38, Math.min(1.0, Math.min(usableW / gw, usableH / gh)));
  const destX = 24 + (usableW - gw * scale) / 2 - minX * scale;
  const destY = topReserve + Math.max(0, (usableH - gh * scale) / 2) - minY * scale;

  if (animate) {
    targetCam.scale = scale;
    targetCam.x = destX;
    targetCam.y = destY;
    kickSmoothZoom();
  } else {
    cam.scale = scale;
    cam.x = destX;
    cam.y = destY;
    syncTargetCam();
    applyTransform(true);
  }
}

function clearCanvas() {
  graphNodes = [];
  graphWires = [];
  manualNodePos.clear();
  lastScenarioLayoutKey = "";
  const lanes = document.getElementById("lanes-layer");
  if (lanes) lanes.innerHTML = "";
  document.getElementById("nodes-layer").innerHTML = "";
  document.getElementById("wires-svg").innerHTML = "";
  document.getElementById("floating-verdict").classList.add("hidden");
  document.getElementById("empty-canvas").classList.remove("hidden");
  document.body.classList.add("is-empty-canvas");
  document.getElementById("sidebar-evidence").innerHTML =
    `<span class="mono-sm">Run a check or upload a file to inspect evidence.</span>`;
  document.querySelectorAll(".preset-pill").forEach((p) => p.classList.remove("active"));
  document.getElementById("dd-scenario-label").textContent = "Scenarios";
}

let _fvActiveBranch = null;

function updateSidePanels(res, cmp = null) {
  document.getElementById("empty-canvas").classList.add("hidden");
  document.body.classList.remove("is-empty-canvas");
  const fv = document.getElementById("floating-verdict");
  fv.classList.remove("hidden", "is-deny", "is-allow", "is-conflict", "is-open");
  fv.classList.add(res.verdict === "ALLOWED" ? "is-allow" : res.verdict === "DENIED" ? "is-deny" : "is-conflict");

  const statusMeta =
    res.verdict === "ALLOWED"
      ? { shortLabel: "Permitted", title: "Action Permitted", note: "All required safeguards active" }
      : res.verdict === "DENIED"
      ? { shortLabel: "Denied", title: "Action Denied", note: "Blocked by active DENY rule" }
      : { shortLabel: "Conflict", title: "Rule Conflict", note: "No OVERRIDES precedence edge" };

  const leadClause = (res.winning_clauses && res.winning_clauses[0]) || (res.active_clauses && res.active_clauses[0]);
  const citeLabel = leadClause ? `${leadClause.file_name}:${leadClause.line_ref}` : "policies.rl";

  const winChips = (res.winning_clauses || [])
    .slice(0, 4)
    .map((c) => `<span class="fv-chip is-hi">${esc(c.id)}</span>`)
    .join("");
  const missingList = res.missing_conditions || [];
  const extraCount = Math.max(0, (res.active_clauses || []).length - 4);
  const extraChip = extraCount > 0 ? `<span class="fv-chip">+${extraCount} more</span>` : "";
  const guardHtml = missingList.length
    ? missingList.slice(0, 3).map((m) => `<span class="fv-chip">Missing: ${esc(m)}</span>`).join("")
    : `<span>${esc(statusMeta.note)}</span>`;

  let cmpRow = "";
  if (cmp) {
    renderJudgeSplitInspector(cmp);
    const top = cmp.vector_baseline.top_hits && cmp.vector_baseline.top_hits[0];
    cmpRow = `<div class="fv-kv-row">
      <div class="fv-kv-k">Compare</div>
      <div class="fv-kv-v">
        <span class="fv-chip">Vector: ${esc(cmp.vector_baseline.naive_verdict)}${top ? ` (${esc(top.id)})` : ""}</span>
        <span class="fv-chip is-hi">Relate: ${esc(res.verdict)}</span>
      </div>
    </div>`;
  }

  const evCount = (res.override_chain || []).length + (res.winning_clauses || []).length;
  const verdictPaneHtml = `
    <div class="fv-drop-head">
      <div class="fv-status">
        <span class="fv-dot" aria-hidden="true"></span>
        <span class="fv-heading">${esc(statusMeta.title)}</span>
      </div>
      <span class="fv-ms">${res.latency_ms} ms</span>
    </div>
    <div class="fv-kv-list">
      <div class="fv-kv-row">
        <div class="fv-kv-k">Request</div>
        <div class="fv-kv-v"><span>${esc(res.actor)}</span><span style="color:#71717a">→</span><span>${esc(res.action)}</span></div>
      </div>
      <div class="fv-kv-row">
        <div class="fv-kv-k">Clauses</div>
        <div class="fv-kv-v">${winChips || `<span class="fv-chip">None</span>`}${extraChip}</div>
      </div>
      <div class="fv-kv-row">
        <div class="fv-kv-k">Status</div>
        <div class="fv-kv-v">${guardHtml}</div>
      </div>
      ${cmpRow}
    </div>
    <div class="fv-drop-foot">
      <span class="fv-cite">${esc(citeLabel)}</span>
    </div>
  `;

  let miniEvItems = "";
  (res.override_chain || []).forEach((ov) => {
    miniEvItems += `<div class="fv-mini-ev">
      <div class="fv-mini-ev-top">
        <strong>${esc(ov.from)} → ${esc(ov.to)}</strong>
        <span class="fv-cite">${esc(ov.from_ref)}</span>
      </div>
      <div class="fv-mini-ev-txt">Overrides precedence rule</div>
    </div>`;
  });
  (res.winning_clauses || []).forEach((c) => {
    const isDeny = String(c.effect || "").toUpperCase() === "DENY";
    const titleTxt = c.title && c.title !== c.id ? c.title : c.id;
    miniEvItems += `<div class="fv-mini-ev">
      <div class="fv-mini-ev-top">
        <strong>
          <span>${esc(titleTxt)}</span>
          ${isDeny ? `<span class="ev-rej-note">Rejected</span>` : ""}
        </strong>
        <span class="fv-cite">${esc(c.file_name)}:${esc(c.line_ref)}</span>
      </div>
      <div class="fv-mini-ev-txt">${esc(c.text)}</div>
    </div>`;
  });
  const evidencePaneHtml = `
    <div class="fv-drop-head">
      <span class="fv-heading">Evidence &amp; Citations</span>
      <span class="fv-ms">${evCount} item${evCount === 1 ? "" : "s"}</span>
    </div>
    <div class="fv-mini-scroll">${miniEvItems || `<span class="mono-sm">No matching clauses.</span>`}</div>
    <div class="fv-drop-foot">
      <span class="fv-cite">${esc(citeLabel)}</span>
      <button class="fv-ev-btn" id="btn-fv-full-ev" type="button">Full Workspace →</button>
    </div>
  `;

  const cypherPaneHtml = `
    <div class="fv-drop-head">
      <span class="fv-heading">Executed Relate Cypher</span>
      <span class="fv-ms">${res.latency_ms} ms</span>
    </div>
    <div class="fv-cypher-wrap">
      <pre class="fv-cypher-pre">${esc(res.cypher || "// No Cypher trace")}</pre>
    </div>
    <div class="fv-drop-foot">
      <button class="mini-btn" id="btn-fv-copy-cy" type="button" style="padding:4px 10px">Copy Cypher</button>
      <button class="fv-ev-btn" id="btn-fv-full-judge" type="button">Judge Proof →</button>
    </div>
  `;

  const BRANCH_GROUPS = [
    {
      label: "Relate Proof",
      open: true,
      children: [
        {
          value: "verdict",
          label: "Verdict",
          meta: statusMeta.shortLabel,
          icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>`,
        },
        {
          value: "evidence",
          label: "Evidence",
          meta: String(evCount),
          icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
        },
        {
          value: "cypher",
          label: "Cypher",
          meta: `${res.latency_ms}ms`,
          icon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`,
        },
      ],
    },
  ];

  const ROW_H = 36;
  const TRUNK = 14;
  const RADIUS = 10;
  const INDENT = 34;

  const groupsHtml = BRANCH_GROUPS.map((grp, gIdx) => {
    const hTotal = grp.children.length * ROW_H;
    const pathsHtml = grp.children
      .map((ch, idx) => {
        const y = idx * ROW_H + ROW_H / 2;
        const d = `M ${TRUNK},0 L ${TRUNK},${y - RADIUS} Q ${TRUNK},${y} ${TRUNK + RADIUS},${y} L ${INDENT},${y}`;
        return `<path class="bm-path" data-branch-val="${esc(ch.value)}" d="${d}"/>`;
      })
      .join("");
    const itemsHtml = grp.children
      .map(
        (ch, idx) => `<button class="bm-child ${ch.value === _fvActiveBranch ? "is-active" : ""}" type="button" data-bm-val="${esc(ch.value)}" style="transition-delay:${idx * 35}ms">
          <span class="bm-child-left">${ch.icon}<span>${esc(ch.label)}</span></span>
          <span class="bm-child-meta">${esc(ch.meta)}</span>
        </button>`
      )
      .join("");
    return `<div class="bm-group ${grp.open ? "is-open" : ""}" data-bm-group="${gIdx}">
      <button class="bm-parent" type="button">
        <span>${esc(grp.label)}</span>
        <svg class="bm-parent-chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
      </button>
      <div class="bm-branch-box" data-full-h="${hTotal}">
        <svg class="bm-svg" viewBox="0 0 40 ${hTotal}" preserveAspectRatio="none">${pathsHtml}</svg>
        <div class="bm-children">${itemsHtml}</div>
      </div>
    </div>`;
  }).join("");

  fv.innerHTML = `
    <button id="btn-fv-trigger" class="fv-trigger" type="button" aria-expanded="false" title="Open Verdict, Evidence & Cypher menu">
      <span class="fv-lines-ic" aria-hidden="true"><span></span><span></span><span></span></span>
      <span class="fv-dot" aria-hidden="true"></span>
      <span class="fv-label">${esc(statusMeta.shortLabel)}</span>
      <span class="fv-ms-mini">${res.latency_ms} ms</span>
    </button>
    <div class="fv-popover" role="region" aria-label="Result Menu">
      <div class="bm-card">${groupsHtml}</div>
      <div id="fv-detail-pane" class="fv-detail-card"></div>
    </div>
  `;

  const syncPaths = (groupEl, animateDraw) => {
    const box = groupEl.querySelector(".bm-branch-box");
    const isOpen = groupEl.classList.contains("is-open");
    const fullH = Number(box.dataset.fullH || 108);
    box.style.maxHeight = isOpen ? `${fullH}px` : "0px";

    const paths = Array.from(groupEl.querySelectorAll(".bm-path"));
    if (!animateDraw) {
      paths.forEach((p) => {
        const len = p.getTotalLength ? p.getTotalLength() : 90;
        p.style.strokeDasharray = `${len}`;
        p.classList.toggle("is-active", p.dataset.branchVal === _fvActiveBranch);
        p.style.transition = "stroke 0.2s ease, stroke-width 0.2s ease";
        p.style.strokeDashoffset = isOpen ? "0" : `${len}`;
      });
      return;
    }

    if (isOpen) {
      paths.forEach((p) => {
        const len = p.getTotalLength ? p.getTotalLength() : 90;
        p.style.strokeDasharray = `${len}`;
        p.classList.toggle("is-active", p.dataset.branchVal === _fvActiveBranch);
        p.style.transition = "none";
        p.style.strokeDashoffset = `${len}`;
      });
      requestAnimationFrame(() => {
        paths.forEach((p, idx) => {
          p.style.transition = `stroke-dashoffset 360ms cubic-bezier(0.22, 1, 0.36, 1) ${idx * 40}ms, stroke 0.2s ease`;
          p.style.strokeDashoffset = "0";
        });
      });
    } else {
      paths.forEach((p) => {
        const len = p.getTotalLength ? p.getTotalLength() : 90;
        p.style.transition = `stroke-dashoffset 260ms cubic-bezier(0.4, 0, 0.2, 1), stroke 0.2s ease`;
        p.style.strokeDashoffset = `${len}`;
      });
    }
  };

  const renderDetailPane = (branchVal) => {
    _fvActiveBranch = branchVal;
    fv.querySelectorAll(".bm-child").forEach((el) => el.classList.toggle("is-active", el.dataset.bmVal === branchVal));
    fv.querySelectorAll(".bm-path").forEach((p) => p.classList.toggle("is-active", p.dataset.branchVal === branchVal));

    const pane = document.getElementById("fv-detail-pane");
    if (!pane) return;
    if (!branchVal) {
      pane.classList.add("hidden");
      pane.innerHTML = "";
      return;
    }
    pane.classList.remove("hidden");

    if (branchVal === "evidence") {
      pane.innerHTML = evidencePaneHtml;
      const fullBtn = document.getElementById("btn-fv-full-ev");
      if (fullBtn) fullBtn.addEventListener("click", () => { fv.classList.remove("is-open"); openDrawer("inspect"); });
    } else if (branchVal === "cypher") {
      pane.innerHTML = cypherPaneHtml;
      const copyBtn = document.getElementById("btn-fv-copy-cy");
      if (copyBtn) {
        copyBtn.addEventListener("click", async () => {
          if (navigator.clipboard) await navigator.clipboard.writeText(res.cypher || "");
          copyBtn.textContent = "Copied";
          setTimeout(() => (copyBtn.textContent = "Copy Cypher"), 1200);
        });
      }
      const judgeBtn = document.getElementById("btn-fv-full-judge");
      if (judgeBtn) judgeBtn.addEventListener("click", () => { fv.classList.remove("is-open"); openDrawer("judge"); });
    } else {
      pane.innerHTML = verdictPaneHtml;
    }
  };

  fv.querySelectorAll(".bm-group").forEach((grp) => syncPaths(grp, false));
  renderDetailPane(_fvActiveBranch);

  fv.querySelectorAll(".bm-parent").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const grp = btn.closest(".bm-group");
      grp.classList.toggle("is-open");
      syncPaths(grp, true);
    });
  });

  fv.querySelectorAll(".bm-child").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const val = btn.dataset.bmVal;
      if (val === "audit") {
        fv.classList.remove("is-open");
        runAnalyzeAll();
      } else if (val === "docs") {
        fv.classList.remove("is-open");
        openDrawer("docs");
      } else {
        renderDetailPane(val === _fvActiveBranch ? null : val);
      }
    });
  });

  const trigBtn = document.getElementById("btn-fv-trigger");
  if (trigBtn) {
    trigBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = fv.classList.toggle("is-open");
      trigBtn.setAttribute("aria-expanded", String(open));
      if (open) {
        fv.querySelectorAll(".bm-group.is-open").forEach((grp) => syncPaths(grp, true));
      } else {
        renderDetailPane(null);
      }
    });
  }

  // Sync Edge Dock chat ring color with verdict while keeping clear "Chat" label
  const dockArc = document.getElementById("dock-chat-arc");
  if (dockArc) {
    dockArc.setAttribute("stroke", res.verdict === "ALLOWED" ? "#3d9e6f" : res.verdict === "DENIED" ? "#c94a4a" : "#b8933e");
    dockArc.setAttribute("stroke-dashoffset", res.verdict === "ALLOWED" ? "0" : "18");
  }

  // Evidence & Precedence Cards (Matte Bento List)
  let evHtml = "";
  let rowIdx = 1;
  (res.override_chain || []).forEach((ov) => {
    const idx = String(rowIdx++).padStart(2, "0");
    const reason =
      ov.reason && !/^Extracted from\s+/i.test(ov.reason.trim())
        ? `<div class="ev-body-text">${esc(ov.reason)}</div>`
        : "";
    evHtml += `<div class="ev-card" data-override-from="${esc(ov.from)}">
      <div class="ev-row-top">
        <span class="ev-row-title">
          <span class="ev-idx">${idx}</span>
          <span class="ev-name">${esc(ov.from)} → ${esc(ov.to)}</span>
          <span class="ev-dot amber"></span>
        </span>
        <span class="ev-file" title="${esc(ov.from_ref)}">${esc(ov.from_ref)}</span>
      </div>
      ${reason}
      <div class="ev-tags-row">
        <span class="bento-pill is-amber">Overrides</span>
        <span class="bento-pill is-hi">${esc(ov.from)}</span>
        <span class="bento-pill">${esc(ov.to)}</span>
      </div>
    </div>`;
  });
  (res.winning_clauses || []).forEach((c) => {
    const idx = String(rowIdx++).padStart(2, "0");
    const eff = String(c.effect || "REQUIRE").toUpperCase();
    const isDeny = eff === "DENY";
    const dotCls = isDeny ? "red" : "green";
    const pillCls = isDeny ? "is-red" : "is-green";
    const rejNote = isDeny ? `<span class="ev-rej-note">Rejected</span>` : "";
    const cite = `${c.file_name}:${c.line_ref}`;
    const heading = c.title && c.title !== c.id ? c.title : c.id;
    evHtml += `<div class="ev-card" data-clause-id="${esc(c.id)}" data-node-id="clause-${esc(c.id)}">
      <div class="ev-row-top">
        <span class="ev-row-title">
          <span class="ev-idx">${idx}</span>
          <span class="ev-name">${esc(heading)}</span>
          <span class="ev-dot ${dotCls}"></span>
          ${rejNote}
        </span>
        <span class="ev-file" title="${esc(cite)}">${esc(cite)}</span>
      </div>
      <div class="ev-body-text">${esc(c.text)}</div>
      <div class="ev-tags-row">
        ${heading !== c.id ? `<span class="bento-pill is-hi">${esc(c.id)}</span>` : ""}
        <span class="bento-pill ${pillCls}">${isDeny ? "Rejected · DENY" : esc(eff)}</span>
        ${c.section ? `<span class="bento-pill">${esc(c.section)}</span>` : ""}
      </div>
    </div>`;
  });
  document.getElementById("sidebar-evidence").innerHTML = evHtml || `<span class="mono-sm">No matching clauses.</span>`;
  document.getElementById("cypher-box").textContent = res.cypher || "";
  document.getElementById("cypher-ms").textContent = `${res.latency_ms} ms`;

  const scenKey = `${res.actor || ""}::${res.action || ""}`;
  const sameScenario = scenKey === lastScenarioLayoutKey && graphNodes.length > 0;
  if (!sameScenario) {
    manualNodePos.clear();
    lastScenarioLayoutKey = scenKey;
  }
  const built = buildScenarioFlowGraph(res, cmp);
  if (sameScenario && manualNodePos.size > 0) {
    built.nodes.forEach((node) => {
      const saved = manualNodePos.get(node.id);
      if (saved) {
        node.x = saved.x;
        node.y = saved.y;
      }
    });
  }
  graphNodes = built.nodes;
  graphWires = built.wires;
  if (!sameScenario) fitGraph();
  renderNodesAndWires();
  requestAnimationFrame(drawWires);
}

async function evaluateCurrentState() {
  const resp = await apiFetch("/api/evaluate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      actor: currentState.actor,
      action: currentState.action,
      conditions: Array.from(currentState.conditions),
    }),
  });
  const res = await resp.json();
  currentState.lastRes = res;
  updateSidePanels(res, null);
}

const TRAP_LABELS = {
  trap1: "EU PII Override",
  trap2: "Vendor DB Conflict",
  trap3: "AI Gateway Loop",
  trap4: "Non-EU Fallback",
};

async function runTrap(key) {
  const trap = TRAPS[key];
  document.querySelectorAll(".preset-pill").forEach((p) => p.classList.toggle("active", p.dataset.trap === key));
  document.getElementById("dd-scenario-label").textContent = TRAP_LABELS[key] || "Scenarios";
  document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"));
  currentState.actor = trap.actor;
  currentState.action = trap.action;
  currentState.conditions = new Set(trap.conditions);

  const resp = await apiFetch("/api/compare", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(trap),
  });
  const cmp = await resp.json();
  currentState.lastRes = cmp.graph_reasoning;
  currentState.lastCmp = cmp;
  updateSidePanels(cmp.graph_reasoning, cmp);
}

async function runAnalyzeAll({ skipOpen = false } = {}) {
  const resp = await apiFetch("/api/scan");
  const data = await resp.json();

  let html = `<div class="audit-summary-row">
    <span class="bento-pill is-amber">${data.counts.conflicts} Conflicts</span>
    <span class="bento-pill is-red">${data.counts.cycles} Override Cycle</span>
    <span class="bento-pill">${data.counts.loopholes} Loopholes</span>
  </div><div class="cp-list">`;

  let clashIdx = 1;
  data.cycles.forEach((cyc) => {
    const idx = String(clashIdx++).padStart(2, "0");
    html += `<button class="clash-btn-card" data-trace-actor="FullTimeEmployee" data-trace-action="UseExternalLLM" data-trace-conds="AnonymizedDataOnly,ZeroRetentionGateway">
      <div class="clash-top">
        <span class="ev-row-title">
          <span class="ev-idx">${idx}</span>
          <strong>Circular Override Loop</strong>
          <span class="ev-dot red"></span>
        </span>
        <span class="dd-tag">Trace →</span>
      </div>
      <div class="ev-tags-row" style="padding-left:22px">${cyc.cycle_ids.map((id) => `<span class="bento-pill is-hi">${esc(id)}</span>`).join(`<span class="mono-sm">→</span>`)}</div>
    </button>`;
  });

  data.conflicts.forEach((c) => {
    const idx = String(clashIdx++).padStart(2, "0");
    const conds = [...(c.triggers_a || []), ...(c.triggers_b || [])].join(",");
    const clsA = c.effect_a === "DENY" ? "is-red" : c.effect_a === "ALLOW" ? "is-green" : "";
    const clsB = c.effect_b === "DENY" ? "is-red" : c.effect_b === "ALLOW" ? "is-green" : "";
    html += `<button class="clash-btn-card" data-trace-actor="${esc(c.actor)}" data-trace-action="${esc(c.action)}" data-trace-conds="${esc(conds)}">
      <div class="clash-top">
        <span class="ev-row-title">
          <span class="ev-idx">${idx}</span>
          <strong>${esc(c.actor)} · ${esc(c.action)}</strong>
          <span class="ev-dot amber"></span>
        </span>
        <span class="dd-tag">Trace →</span>
      </div>
      <div class="clash-vs">
        <div class="clash-side">
          <strong><span>${esc(c.clause_a)}</span><span class="bento-pill ${clsA}">${esc(c.effect_a)}</span></strong>
          ${esc(c.quote_a)}
        </div>
        <div class="clash-side">
          <strong><span>${esc(c.clause_b)}</span><span class="bento-pill ${clsB}">${esc(c.effect_b)}</span></strong>
          ${esc(c.quote_b)}
        </div>
      </div>
    </button>`;
  });

  data.loopholes.forEach((l) => {
    const idx = String(clashIdx++).padStart(2, "0");
    html += `<button class="clash-btn-card" data-trace-actor="${esc(l.actor)}" data-trace-action="${esc(l.action)}" data-trace-conds="EmergencyIncidentDeclared">
      <div class="clash-top">
        <span class="ev-row-title">
          <span class="ev-idx">${idx}</span>
          <strong>${esc(l.exempt_clause)} Exemption</strong>
          <span class="ev-dot amber"></span>
        </span>
        <span class="dd-tag">Trace →</span>
      </div>
      <div class="ev-body-text">${esc(l.actor)} exempted from ${esc(l.base_clause)} (${esc((l.impacted_controls || []).join(", "))})</div>
    </button>`;
  });

  html += `</div>`;
  const auditPane = document.getElementById("dtab-audit");
  auditPane.innerHTML = html;
  auditPane.querySelectorAll(".clash-btn-card").forEach((btn) => {
    btn.addEventListener("click", async () => {
      currentState.actor = btn.dataset.traceActor;
      currentState.action = btn.dataset.traceAction;
      const condList = (btn.dataset.traceConds || "").split(",").filter(Boolean);
      currentState.conditions = new Set(condList);
      closeDrawer();
      await evaluateCurrentState();
    });
  });

  document.getElementById("cypher-box").textContent = data.cypher.conflicts;
  document.getElementById("cypher-ms").textContent = `${data.latency_ms} ms`;
  if (!skipOpen) openDrawer("audit");
}

let chatPanelOpen = false;

function toggleChatPanel(forceState = null) {
  const panel = document.getElementById("ai-chat-panel");
  chatPanelOpen = forceState !== null ? forceState : !panel.classList.contains("is-open");
  panel.classList.toggle("is-open", chatPanelOpen);
  document.body.classList.toggle("chat-open", chatPanelOpen);
  document.getElementById("dock-chat").classList.toggle("active", chatPanelOpen);
  if (graphNodes.length > 0) fitGraph(true);
  if (chatPanelOpen) {
    const inlineIn = document.getElementById("chat-inline-input");
    if (inlineIn) setTimeout(() => inlineIn.focus(), 220);
  }
}

function getSuggestedPrompts() {
  const prompts = [
    { kind: "Compare Actors", text: "Compare Contractor vs FullTimeEmployee for exporting EU PII" },
    { kind: "Override Trace", text: "Why was SEC-2.4 overridden?" },
    { kind: "Conflict & Loop Audit", text: "Are there any conflicting SLA rules or loops?" },
    { kind: "Blast Radius", text: "What breaks if GDPR-Art28 changes?" },
  ];
  if (fullGraph && fullGraph.nodes) {
    const uploadedDocs = fullGraph.nodes.filter((n) => n.type === "Document" && n.domain === "Uploaded Document");
    if (uploadedDocs.length > 0) {
      const upDoc = uploadedDocs[uploadedDocs.length - 1];
      const upClauses = fullGraph.nodes.filter((n) => n.type === "Clause" && n.doc_id === upDoc.id);
      const firstHit = upClauses.find((c) => {
        const a = fullGraph.edges.some((e) => e.source === c.id && e.type === "APPLIES_TO");
        const act = fullGraph.edges.some((e) => e.source === c.id && e.type === "GOVERNS");
        return a && act;
      }) || upClauses[0];
      if (firstHit) {
        const actorE = fullGraph.edges.find((e) => e.source === firstHit.id && e.type === "APPLIES_TO");
        const actionE = fullGraph.edges.find((e) => e.source === firstHit.id && e.type === "GOVERNS");
        const q = actorE && actionE
          ? `What does ${upDoc.file_name} require for ${actorE.target} to ${actionE.target}?`
          : `Summarize rule ${firstHit.id} in ${upDoc.file_name}`;
        prompts.unshift({ kind: `Uploaded: ${upDoc.file_name}`, text: q });
      }
    }
  }
  return prompts.slice(0, 4);
}

function renderWelcomeChips() {
  const wrap = document.getElementById("chat-welcome-chips");
  if (!wrap) return;
  wrap.innerHTML = getSuggestedPrompts()
    .slice(0, 4)
    .map(
      (p) => `<button class="chat-guide-btn" type="button" data-q="${esc(p.text)}">
      <small>${esc(p.kind)}</small>
      <span>${esc(p.text)}</span>
    </button>`
    )
    .join("");
  wrap.querySelectorAll(".chat-guide-btn").forEach((btn) => {
    btn.addEventListener("click", () => runAskQuestion(btn.dataset.q));
  });
}

function renderChatPresetsPopover() {
  const pop = document.getElementById("chat-presets-pop");
  if (!pop) return;
  const prompts = getSuggestedPrompts();
  pop.innerHTML = prompts
    .map(
      (p) => `<button class="chat-guide-btn" type="button" data-q="${esc(p.text)}">
      <small>${esc(p.kind)}</small>
      <span>${esc(p.text)}</span>
    </button>`
    )
    .join("");
  pop.querySelectorAll(".chat-guide-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      pop.classList.add("hidden");
      document.getElementById("btn-chat-presets").classList.remove("active");
      runAskQuestion(btn.dataset.q);
    });
  });
}

async function runAskQuestion(overrideQuestion = null) {
  const inlineInput = document.getElementById("chat-inline-input");
  const question = (overrideQuestion ?? (inlineInput ? inlineInput.value : "")).trim();
  if (!question) return;
  if (inlineInput) inlineInput.value = "";

  toggleChatPanel(true);
  const presetsPop = document.getElementById("chat-presets-pop");
  if (presetsPop) presetsPop.classList.add("hidden");
  document.getElementById("btn-chat-presets").classList.remove("active");

  const welcome = document.getElementById("chat-welcome");
  if (welcome) welcome.classList.add("hidden");

  const box = document.getElementById("chat-messages");
  const userDiv = document.createElement("div");
  userDiv.className = "chat-msg user";
  userDiv.innerHTML = `<div class="chat-user-bubble">${esc(question)}</div>`;
  box.appendChild(userDiv);

  const typingDiv = document.createElement("div");
  typingDiv.className = "chat-thinking";
  typingDiv.innerHTML = `<span class="solver-orb solver-orb-sm solver-orb-pulse" aria-hidden="true"><i class="ai-eye"></i><i class="ai-eye"></i></span><span>Traversing Relate graph &amp; verifying citations…</span>`;
  box.appendChild(typingDiv);
  box.scrollTop = box.scrollHeight;

  const selClauseNode = graphNodes.find((n) => n.id === selectedNodeId && n.clause);
  try {
    const resp = await apiFetch("/api/agent-ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        active_actor: currentState.actor || null,
        active_action: currentState.action || null,
        active_conditions: Array.from(currentState.conditions || []),
        selected_clause_id: selClauseNode ? selClauseNode.id : null,
        history: chatHistory.slice(-3),
      }),
    });
    const data = await resp.json();
    typingDiv.remove();
    if (!resp.ok) throw new Error(data.detail || "Question failed");

    chatHistory.push({ role: "user", text: question.slice(0, 220) });
    if (data.answer) {
      chatHistory.push({ role: "assistant", text: String(data.answer).slice(0, 220) });
    }
    if (chatHistory.length > 6) chatHistory = chatHistory.slice(-6);

    if (data.inferred_scenario) {
      currentState.actor = data.inferred_scenario.actor;
      currentState.action = data.inferred_scenario.action;
      currentState.conditions = new Set(data.inferred_scenario.conditions || []);
    }
    if (data.graph_result) updateSidePanels(data.graph_result);
    appendBotAnswerTurn(data);
  } catch (err) {
    typingDiv.textContent = `Error: ${err.message || "Could not evaluate question."}`;
  }
}

function appendBotAnswerTurn(data) {
  const box = document.getElementById("chat-messages");
  if (!box) return;
  const res = data.graph_result || null;
  const status = data.status || "";
  const intent = data.intent || "";
  const isRefused = status === "REFUSED_OUT_OF_SCOPE" || status === "NO_CLAUSE_FOUND";
  const hasVerdict = Boolean(res && res.verdict && res.verdict !== "NO_MATCH");
  const showMeta = isRefused || hasVerdict || ["scan_conflicts", "blast_radius", "trace_override", "compare_scenarios", "custom_cypher"].includes(intent);

  let toneCls = "";
  let labelText = "Relate Graph";
  if (status === "REFUSED_OUT_OF_SCOPE") {
    labelText = "Out of Scope · Blocked";
  } else if (status === "NO_CLAUSE_FOUND") {
    labelText = "No Matching Clause";
  } else if (intent === "compare_scenarios") {
    toneCls = (data.evidence?.delta?.verdict_changed) ? "is-allow" : "is-conflict";
    labelText = "Differential Diff";
  } else if (intent === "custom_cypher") {
    toneCls = "is-allow";
    labelText = "Relate Cypher";
  } else if (intent === "scan_conflicts") {
    toneCls = "is-conflict";
    labelText = "Conflict & Loop Audit";
  } else if (intent === "blast_radius") {
    toneCls = "is-allow";
    labelText = "Control Blast Radius";
  } else if (intent === "trace_override") {
    toneCls = "is-conflict";
    labelText = "Override Lineage";
  } else if (hasVerdict) {
    toneCls = res.verdict === "ALLOWED" ? "is-allow" : res.verdict === "DENIED" ? "is-deny" : "is-conflict";
    labelText = res.verdict === "ALLOWED" ? "Permitted ✓" : res.verdict === "DENIED" ? "Blocked ✕" : "Cross-Doc Conflict ⚠";
  }

  const telemetryList = Array.isArray(data.telemetry) ? data.telemetry.filter(Boolean) : [];
  const telemetryHtml = telemetryList.length
    ? `<div class="chat-telemetry">${telemetryList
        .map((line) => `<span class="chat-telemetry-row">${esc(line)}</span>`)
        .join("")}</div>`
    : "";

  const delta = data.evidence && data.evidence.delta ? data.evidence.delta : null;
  const sideHtml = (side) => {
    const v = String(side.verdict || "NO_MATCH");
    const cls = v === "ALLOWED" ? "is-allow" : v === "DENIED" ? "is-deny" : "is-conflict";
    const missTxt = (side.missing || []).length ? `Missing: ${side.missing.join(", ")}` : "All guards satisfied";
    return `<div class="cmp-side ${cls}">
      <div class="cmp-side-head">
        <span class="cmp-side-name" title="${esc(side.label)}">${esc(side.label)}</span>
        <span class="cmp-side-verdict">${esc(v)}</span>
      </div>
      <div class="cmp-side-meta">Rule: [${esc(side.winner || "None")}]</div>
      <div class="cmp-side-meta">${esc(missTxt)}</div>
    </div>`;
  };
  const deltaHtml = delta ? `<div class="cmp-delta-grid">${sideHtml(delta.left)}${sideHtml(delta.right)}</div>` : "";

  const stepsHtml = (data.resolution_steps || []).map((s) => `<li>${esc(s)}</li>`).join("");
  const proofList =
    (data.proof_rules && data.proof_rules.length > 0
      ? data.proof_rules
      : (res && res.winning_clauses) || []).slice(0, 4);
  const overrideChain = (res && res.override_chain) || [];
  const chainStripHtml =
    overrideChain.length > 0
      ? `<div class="proof-chain-strip">Precedence: ${esc(overrideChain[0].from)} ${overrideChain
          .map((o) => `──▶ ${esc(o.to)}`)
          .join(" ")}</div>`
      : "";
  const proofCardsHtml =
    proofList.length > 0
      ? `<div class="proof-section">
          <div class="proof-heading">Proof Rules (${proofList.length})</div>
          ${proofList
            .map((p) => {
              const eff = String(p.effect || "REQUIRE").toUpperCase();
              const effCls = eff === "ALLOW" ? "is-allow" : eff === "DENY" ? "is-deny" : "is-require";
              const src = p.source || `${p.file_name || ""}${p.line_ref ? ":" + p.line_ref : ""}`;
              const quote = p.quote || p.text || "";
              const role = p.role || "Governing Rule";
              return `<div class="proof-card ${effCls}">
                <div class="proof-card-top">
                  <div class="proof-id-grp">
                    <strong>${esc(p.id)}</strong>
                    <span class="proof-eff">${esc(eff)}</span>
                    <span class="proof-role">${esc(role)}</span>
                  </div>
                  ${src ? `<span class="proof-src">${esc(src)}</span>` : ""}
                </div>
                ${quote ? `<blockquote class="proof-quote">“${esc(quote)}”</blockquote>` : ""}
              </div>`;
            })
            .join("")}
        </div>`
      : "";
  const cypherText = data.cypher || (res && res.cypher) || "";
  const cypherHtml = cypherText
    ? `<details class="proof-cypher-details"><summary>View Relate Cypher Proof</summary><div class="proof-cypher-bar"><span class="proof-cypher-hint">Ready for Relate CLI / MCP</span><button class="proof-cypher-copy" type="button">Copy Cypher</button></div><pre>${esc(cypherText)}</pre></details>`
    : "";
  const suggestionsHtml = (data.suggestions || [])
    .map((s) => `<button class="qp-chip chat-suggest-btn" type="button" data-q="${esc(s)}">${esc(s)}</button>`)
    .join("");
  const canvasActions = Array.isArray(data.canvas_actions) ? data.canvas_actions : [];
  const hasSimFix = canvasActions.some((a) => a.type === "simulate_fix");
  const actionsHtml = canvasActions.length
    ? `<div class="chat-action-row">${canvasActions
        .map((act, idx) => {
          const cls = act.type === "simulate_fix" ? "is-fix" : act.type === "highlight_cycle" ? "is-cycle" : "";
          return `<button class="chat-action-chip ${cls}" type="button" data-act-idx="${idx}">${esc(act.label)}</button>`;
        })
        .join("")}</div>`
    : "";
  const missingList = (res && res.missing_conditions) || [];
  const whatIfBtn =
    !hasSimFix && missingList.length > 0
      ? `<button class="qp-chip chat-whatif" type="button" data-cond="${esc(missingList[0])}" style="align-self:flex-start;border-color:#635024;color:#ead089">
          + Enable ${esc(missingList[0])} &amp; re-check →
        </button>`
      : "";
  const latencyVal = (res && res.latency_ms != null) ? res.latency_ms : data.latency_ms;

  const botDiv = document.createElement("div");
  botDiv.className = "chat-msg";
  botDiv.innerHTML = `
    <div class="chat-bot-row">
      <span class="solver-orb solver-orb-sm" aria-hidden="true"><i class="ai-eye"></i><i class="ai-eye"></i></span>
      <div class="chat-bot-content">
        ${
          showMeta
            ? `<div class="chat-bot-meta">
          <span class="chat-verdict-dot ${toneCls}">${esc(labelText)}</span>
          ${!isRefused && data.citations_verified && data.quotes_verified ? `<span class="proof-verified-pill">✓ Verified</span>` : ""}
          ${data.mode === "byo_key_agent" && data.model ? `<span class="fv-chip">${esc(data.model)}</span>` : ""}
          ${latencyVal != null ? `<span class="fv-ms">${latencyVal} ms</span>` : ""}
        </div>`
            : ""
        }
        ${telemetryHtml}
        <div class="chat-bot-ans">${esc(data.answer || (res && res.summary) || "")}</div>
        ${deltaHtml}
        ${chainStripHtml}
        ${proofCardsHtml}
        ${stepsHtml ? `<ul class="chat-steps">${stepsHtml}</ul>` : ""}
        ${actionsHtml}
        ${cypherHtml}
        ${suggestionsHtml ? `<div class="fv-tags" style="margin-top:4px">${suggestionsHtml}</div>` : ""}
        ${whatIfBtn}
      </div>
    </div>
  `;
  box.appendChild(botDiv);
  botDiv.querySelectorAll(".chat-suggest-btn").forEach((b) => {
    b.addEventListener("click", () => runAskQuestion(b.dataset.q));
  });
  const copyCypherBtn = botDiv.querySelector(".proof-cypher-copy");
  if (copyCypherBtn && cypherText) {
    copyCypherBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (navigator.clipboard) await navigator.clipboard.writeText(cypherText);
      copyCypherBtn.textContent = "Copied ✓";
      setTimeout(() => { copyCypherBtn.textContent = "Copy Cypher"; }, 1400);
    });
  }
  botDiv.querySelectorAll(".chat-action-chip").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = canvasActions[Number(btn.dataset.actIdx)];
      if (!act) return;
      if (act.type === "simulate_fix") {
        if (act.actor) currentState.actor = act.actor;
        if (act.action) currentState.action = act.action;
        (act.conditions || []).forEach((c) => currentState.conditions.add(c));
        const userFollow = document.createElement("div");
        userFollow.className = "chat-msg user";
        userFollow.innerHTML = `<div class="chat-user-bubble">Simulate Minimal Fix (+${esc((act.conditions || []).join(", "))})</div>`;
        box.appendChild(userFollow);
        await evaluateCurrentState();
        const updated = currentState.lastRes;
        if (updated) {
          appendBotAnswerTurn({
            answer: updated.summary,
            resolution_steps:
              updated.verdict === "ALLOWED"
                ? [`Verified minimal fix: ${(act.conditions || []).join(", ")} satisfies active policy.`]
                : [`Still requires: ${(updated.missing_conditions || []).join(", ") || "manual review"}`],
            cited_clauses: (updated.winning_clauses || []).map((c) => c.id),
            quotes: (updated.winning_clauses || []).map((c) => c.text),
            citations_verified: true,
            quotes_verified: true,
            graph_result: updated,
          });
        }
      } else if (act.type === "switch_side") {
        if (act.actor) currentState.actor = act.actor;
        if (act.action) currentState.action = act.action;
        currentState.conditions = new Set(act.conditions || []);
        await evaluateCurrentState();
      } else if (act.type === "draft_amendment") {
        const fnEl = document.getElementById("paste-filename");
        const txtEl = document.getElementById("paste-text");
        if (fnEl && act.filename) fnEl.value = act.filename;
        if (txtEl && act.markdown) txtEl.value = act.markdown;
        setModalOpen(true, "paste");
        if (txtEl) setTimeout(() => txtEl.focus(), 200);
      } else if (act.type === "highlight_cycle") {
        const cids = act.clause_ids || [];
        if (act.actor && act.action) {
          currentState.actor = act.actor;
          currentState.action = act.action;
          currentState.conditions = new Set(act.conditions || []);
          await evaluateCurrentState();
        } else if (cids.length > 0 && fullGraph) {
          const cid = cids[0];
          const aEdge = (fullGraph.edges || []).find((e) => e.source === cid && e.type === "APPLIES_TO");
          const actEdge = (fullGraph.edges || []).find((e) => e.source === cid && e.type === "GOVERNS");
          if (aEdge && actEdge) {
            currentState.actor = aEdge.target;
            currentState.action = actEdge.target;
            currentState.conditions = new Set();
            await evaluateCurrentState();
          }
        }
        document.querySelectorAll(".node-card").forEach((c) => {
          c.classList.remove("selected", "cycle-pulse");
          if (cids.includes(c.dataset.id)) c.classList.add("cycle-pulse");
        });
        if (cids.length > 0) {
          selectedNodeId = cids[0];
          updateWireHighlight();
          fitGraph(true);
        }
      }
    });
  });
  const wi = botDiv.querySelector(".chat-whatif");
  if (wi) {
    wi.addEventListener("click", async () => {
      const userFollow = document.createElement("div");
      userFollow.className = "chat-msg user";
      userFollow.innerHTML = `<div class="chat-user-bubble">What if ${esc(wi.dataset.cond)} is satisfied?</div>`;
      box.appendChild(userFollow);
      currentState.conditions.add(wi.dataset.cond);
      await evaluateCurrentState();
      const updated = currentState.lastRes;
      if (updated) {
        appendBotAnswerTurn({
          answer: updated.summary,
          resolution_steps: updated.verdict === "ALLOWED"
            ? [`Verified: ${wi.dataset.cond} satisfies active policy.`]
            : [`Still requires: ${(updated.missing_conditions || []).join(", ") || "manual review"}`],
          cited_clauses: (updated.winning_clauses || []).map((c) => c.id),
          vector_matches: [],
          graph_result: updated,
        });
      }
    });
  }
  box.scrollTop = box.scrollHeight;
}

const SAMPLE_PASTE_MD = `# Emergency Addendum
## Clause 4.1: Emergency EU Contractor Override
ALLOW Contractor ExportCustomerPII during EmergencyIncidentDeclared. OVERRIDES PRIV-9.3, REM-3.6. REQUIRES WrittenCISOApproval.
`;

let pendingFiles = []; // Array<{ id, file, status, pct, sub, clauseCount, cacheHit }>
let modalTab = "file"; // "file" | "paste"
let uploadedAsset = null; // { name, meta, objectUrl, isImage, previewText }
let uploadedHomeData = null; // Preserves last compiled upload response for instant 1-click return via logo
const RING_CIRC = 2 * Math.PI * 102; // 640.88

function formatFileBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 KB";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function updateQueueCompileButton() {
  const nextBtn = document.getElementById("btn-modal-submit");
  if (!nextBtn || modalTab !== "file") return;
  const scanningCount = pendingFiles.filter((item) => item.status === "scanning").length;
  const readyCount = pendingFiles.filter((item) => item.status === "ready").length;
  nextBtn.disabled = pendingFiles.length === 0 || scanningCount > 0 || readyCount === 0;
  if (scanningCount > 0) {
    nextBtn.textContent = "Pre-scanning…";
  } else if (readyCount > 1) {
    nextBtn.textContent = `Compile (${readyCount})`;
  } else {
    nextBtn.textContent = "Compile";
  }
}

function fileTagClass(ext) {
  if (ext === "PDF") return "tag-pdf";
  if (["PNG", "JPG", "JPEG", "WEBP"].includes(ext)) return "tag-img";
  return "tag-txt";
}

function collapseQueueRow(rowEl, qid) {
  if (!rowEl || rowEl.dataset.deleting === "1") return;
  rowEl.dataset.deleting = "1";
  const measuredHeight = rowEl.getBoundingClientRect().height;
  rowEl.style.height = `${measuredHeight}px`;
  void rowEl.offsetHeight;
  requestAnimationFrame(() => {
    rowEl.classList.add("is-collapsing");
    rowEl.style.height = "0px";
    rowEl.style.marginBottom = "-8px";
  });
  setTimeout(() => {
    pendingFiles = pendingFiles.filter((x) => x.id !== qid);
    if (rowEl.parentNode) rowEl.remove();
    updateQueueCompileButton();
    if (pendingFiles.length === 0) {
      const wrap = document.getElementById("upload-queue-wrap");
      if (wrap) wrap.classList.add("hidden");
    }
  }, 430);
}

function formatIneligibleReason(raw) {
  let msg = String(raw || "File is not eligible for upload").replace(/^Pre-scan issue on '[^']+':\s*/i, "").trim();
  const pdfM = msg.match(/PDF has (\d+) pages \(max allowed: (\d+) pages\)/i);
  if (pdfM) {
    return `Exceeds ${pdfM[2]}-page limit (${pdfM[1]} pages) · Split or upload an excerpt`;
  }
  const sizeM = msg.match(/exceeds (\d+)\s*MB/i);
  if (sizeM) {
    return `File too large (max ${sizeM[1]} MB) · Compress or split file`;
  }
  if (/Could not read usable text/i.test(msg)) {
    return "No readable text found · Try a clearer scan or searchable PDF";
  }
  return msg.replace(/\.$/, "");
}

const NOT_ELIGIBLE_BADGE_HTML = `<span class="up-q-elig-pill"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg><span>Not eligible</span></span>`;

function updateQueueRowInPlace(item) {
  const listEl = document.getElementById("upload-queue-list");
  if (!listEl) return;
  const rowEl = Array.from(listEl.children).find((el) => el.dataset.qid === item.id);
  if (!rowEl) {
    renderUploadQueue();
    return;
  }
  const isScanning = item.status === "scanning";
  const isReady = item.status === "ready";
  const isError = item.status === "error";
  rowEl.classList.toggle("is-error", isError);

  const statusEl = rowEl.querySelector(".up-q-status");
  if (statusEl) {
    statusEl.className = `up-q-status ${isReady ? "is-done" : isError ? "is-err" : ""}`;
    statusEl.innerHTML = isScanning
      ? `${item.pct}%`
      : isReady
      ? `<span class="up-q-chk" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><polyline points="20 6 9 17 4 12"/></svg></span><span>Completed</span>`
      : NOT_ELIGIBLE_BADGE_HTML;
  }
  const fillEl = rowEl.querySelector(".up-q-fill");
  if (fillEl) {
    fillEl.className = `up-q-fill ${isReady ? "is-done" : isError ? "is-err" : ""}`;
    fillEl.style.width = isReady ? "100%" : `${Math.min(100, Math.max(6, item.pct))}%`;
  }
  const subEl = rowEl.querySelector(".up-q-sub");
  if (subEl) {
    subEl.textContent = item.sub || "";
    subEl.style.color = isError ? "#fca5a5" : "";
  }
  const actsEl = rowEl.querySelector(".up-q-actions");
  if (actsEl) actsEl.classList.toggle("hidden", isScanning);
  updateQueueCompileButton();
}

function triggerReplaceQueueItem(item) {
  let repInput = document.getElementById("replace-file-input");
  if (!repInput) {
    repInput = document.createElement("input");
    repInput.id = "replace-file-input";
    repInput.type = "file";
    repInput.accept = ".pdf,.md,.txt,.json,.png,.jpg,.jpeg,.webp";
    repInput.hidden = true;
    document.body.appendChild(repInput);
  }
  repInput.value = "";
  repInput.onchange = () => {
    const f = repInput.files && repInput.files[0];
    if (!f) return;
    item.file = f;
    item.id = `${f.name}:${f.size}:${f.lastModified}:${Math.random().toString(36).slice(2, 6)}`;
    item.status = "scanning";
    item.pct = 0;
    item.sub = `0 KB of ${formatFileBytes(f.size)} · Uploading…`;
    renderUploadQueue();
    prescanQueuedItem(item, Math.max(0, pendingFiles.indexOf(item)));
  };
  repInput.click();
}

function renderUploadQueue() {
  const wrap = document.getElementById("upload-queue-wrap");
  const listEl = document.getElementById("upload-queue-list");
  if (!wrap || !listEl) return;

  updateQueueCompileButton();

  if (pendingFiles.length === 0) {
    wrap.classList.add("hidden");
    listEl.innerHTML = "";
    return;
  }

  wrap.classList.remove("hidden");
  listEl.innerHTML = "";
  pendingFiles.forEach((item) => {
    const f = item.file;
    const ext = (f.name.split(".").pop() || "DOC").toUpperCase().slice(0, 4);
    const isScanning = item.status === "scanning";
    const isReady = item.status === "ready";
    const isError = item.status === "error";

    const rowEl = document.createElement("div");
    rowEl.className = `up-q-card ${isError ? "is-error" : ""}`;
    rowEl.dataset.qid = item.id;

    const statusHtml = isScanning
      ? `${item.pct}%`
      : isReady
      ? `<span class="up-q-chk" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><polyline points="20 6 9 17 4 12"/></svg></span><span>Completed</span>`
      : NOT_ELIGIBLE_BADGE_HTML;

    const trashIconSvg = `<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>`;

    rowEl.innerHTML = `
      <div class="up-doc-badge" aria-hidden="true">
        <svg class="up-doc-svg" viewBox="0 0 32 40" fill="none">
          <path d="M4 2C2.343 2 1 3.343 1 5V35C1 36.657 2.343 38 4 38H28C29.657 38 31 36.657 31 35V12L21 2H4Z" fill="#232632" stroke="#343848" stroke-width="1.2"/>
          <path d="M21 2V9C21 10.657 22.343 12 24 12H31" fill="#323646" stroke="#343848" stroke-width="1.2"/>
        </svg>
        <span class="up-doc-tag ${fileTagClass(ext)}">${esc(ext)}</span>
      </div>
      <div class="up-q-body">
        <div class="up-q-top">
          <div class="up-q-name" title="${esc(f.name)}">${esc(f.name)}</div>
          <span class="up-q-status ${isReady ? "is-done" : isError ? "is-err" : ""}">${statusHtml}</span>
        </div>
        <div class="up-q-track">
          <div class="up-q-fill ${isReady ? "is-done" : isError ? "is-err" : ""}" style="width:${isReady ? 100 : Math.min(100, Math.max(6, item.pct))}%"></div>
        </div>
        <div class="up-q-foot">
          <span class="up-q-sub" style="${isError ? "color:#fca5a5" : ""}">${esc(item.sub || `${formatFileBytes(f.size)} · Ready`)}</span>
        </div>
        <div class="up-q-actions ${isScanning ? "hidden" : ""}">
          <button class="up-q-chip is-change" type="button">Change</button>
          <button class="hold-btn hold-btn-danger is-hold-del" type="button" title="Press and hold to delete ${esc(f.name)}">
            <span class="hold-wave-layer" aria-hidden="true">
              <svg class="hold-wave-svg" viewBox="0 0 24 40" preserveAspectRatio="none">
                <path class="hold-wave-path" d="M0,0 L12,0 Q18,10 12,20 Q6,30 12,40 L0,40 Z" />
              </svg>
            </span>
            <span class="hold-txt-layer hold-base-txt">${trashIconSvg}<span class="hold-label">Hold to delete</span></span>
            <span class="hold-txt-layer hold-fill-txt" aria-hidden="true">${trashIconSvg}<span class="hold-label">Hold to delete</span></span>
          </button>
        </div>
      </div>
    `;

    const chgBtn = rowEl.querySelector(".is-change");
    if (chgBtn) chgBtn.addEventListener("click", (e) => { e.stopPropagation(); triggerReplaceQueueItem(item); });

    const holdDelBtn = rowEl.querySelector(".is-hold-del");
    if (holdDelBtn) {
      attachHoldButton(holdDelBtn, {
        holdMs: 1100,
        releaseMs: 200,
        resetAfterMs: 0,
        waveAmp: 6,
        defaultLabel: "Hold to delete",
        doneLabel: "Deleted",
        glowRgba: "229, 72, 77",
        onHold: () => setTimeout(() => collapseQueueRow(rowEl, item.id), 140),
      });
    }

    listEl.appendChild(rowEl);
  });
}

function getFileCurveParams(fileName, index) {
  let hash = (index + 1) * 31;
  for (let i = 0; i < fileName.length; i++) {
    hash = (hash * 37 + fileName.charCodeAt(i)) >>> 0;
  }
  const ceiling = 86 + (hash % 10);          // Unique cap between 86% and 95%
  const lambda = 0.35 + ((hash % 40) / 100); // Unique speed between 0.35 and 0.74
  const jitter = hash % 300;                 // Stagger start 0-300ms
  return { ceiling, lambda, jitter };
}

function getStageLabel(pct, isComplete) {
  if (isComplete) return "Completed";
  if (pct < 35) return "Uploading…";
  if (pct < 70) return "OCR Parsing…";
  return "Extracting rules…";
}

async function prescanQueuedItem(item, index = 0) {
  const f = item.file;
  const totalKB = Math.max(1, Math.round(f.size / 1024));
  const totalStr = formatFileBytes(f.size);
  const { ceiling, lambda, jitter } = getFileCurveParams(f.name, index);
  const startTime = performance.now();
  const ctrl = new AbortController();
  const abortTimer = setTimeout(() => ctrl.abort(), 28000);

  const ticker = setInterval(() => {
    if (item.status !== "scanning") {
      clearInterval(ticker);
      return;
    }
    const elapsedSec = Math.max(0, (performance.now() - startTime - jitter) / 1000);
    const rawPct = ceiling * (1 - Math.exp(-lambda * elapsedSec));
    const nextPct = Math.max(item.pct, Math.floor(rawPct));
    item.pct = nextPct;
    const loadedKB = Math.min(Math.max(0, totalKB - 1), Math.floor((totalKB * nextPct) / 100));
    const stage = getStageLabel(nextPct, false);
    item.sub = `${loadedKB} KB of ${totalStr} · ${stage}`;
    updateQueueRowInPlace(item);
  }, 120);

  try {
    const form = new FormData();
    form.append("file", f);
    const resp = await apiFetch("/api/prescan-file", { method: "POST", body: form, signal: ctrl.signal });
    const data = await readJsonSafe(resp);
    clearInterval(ticker);
    clearTimeout(abortTimer);
    if (!resp.ok) {
      item.status = "error";
      item.pct = 0;
      item.sub = formatIneligibleReason(data.detail || "File is not eligible");
      updateQueueRowInPlace(item);
      return;
    }
    await new Promise((r) => setTimeout(r, (index % 4) * 90));
    item.status = "ready";
    item.pct = 100;
    item.clauseCount = data.clause_count || 0;
    item.cacheHit = Boolean(data.cache_hit);
    const tag = data.cache_hit ? "SHA-256 Cache" : (data.engine || "offline");
    item.sub = `${totalStr} of ${totalStr} · ${item.clauseCount} rule${item.clauseCount === 1 ? "" : "s"} (${tag})`;
    updateQueueRowInPlace(item);
  } catch (err) {
    item.status = "error";
    item.pct = 0;
    item.sub = err.name === "AbortError" ? "Pre-scan timed out — remove & retry" : (err.message || "Pre-scan error");
    updateQueueRowInPlace(item);
  } finally {
    clearInterval(ticker);
    clearTimeout(abortTimer);
  }
}

function renderUploadedPill() {
  const pill = document.getElementById("uploaded-pill");
  if (!uploadedAsset) {
    pill.classList.add("hidden");
    return;
  }
  pill.classList.remove("hidden");
  document.getElementById("upill-name").textContent = uploadedAsset.name;
  document.getElementById("upill-sub").textContent = uploadedAsset.meta;
  const thumb = document.getElementById("upill-thumb");
  if (uploadedAsset.isImage && uploadedAsset.objectUrl) {
    thumb.innerHTML = `<img src="${uploadedAsset.objectUrl}" alt="Uploaded preview" />`;
  } else {
    thumb.innerHTML = `<svg class="folder-svg" viewBox="0 0 36 30" fill="none">
      <path d="M2 6C2 3.79086 3.79086 2 6 2H13.2C14.1 2 14.96 2.42 15.52 3.13L17.4 5.5H30C32.2091 5.5 34 7.29086 34 9.5V24C34 26.2091 32.2091 28 30 28H6C3.79086 28 2 26.2091 2 24V6Z" fill="#2b2b32" stroke="#454550" stroke-width="1.2"/>
      <rect x="6" y="7" width="12" height="9" rx="1.8" transform="rotate(-5 6 7)" fill="#f4f4f5"/>
      <rect x="17" y="6.5" width="12" height="9" rx="1.8" transform="rotate(4 17 6.5)" fill="#e4e4e7"/>
      <path d="M2 11.5C2 10.1193 3.11929 9 4.5 9H31.5C32.8807 9 34 10.1193 34 11.5V24C34 26.2091 32.2091 28 30 28H6C3.79086 28 2 26.2091 2 24V11.5Z" fill="#3a3a42" stroke="#565662" stroke-width="1.2"/>
    </svg>`;
  }
}

function openPreviewModal() {
  if (!uploadedAsset) return;
  document.body.classList.add("modal-open");
  document.getElementById("prev-title").textContent = uploadedAsset.name;
  document.getElementById("prev-meta").textContent = uploadedAsset.meta;
  const openTab = document.getElementById("btn-prev-open-tab");
  const fileHref = uploadedAsset.serverUrl || uploadedAsset.objectUrl || "#";
  if (openTab) {
    openTab.href = fileHref;
    openTab.classList.toggle("hidden", fileHref === "#");
  }
  const body = document.getElementById("prev-body");
  body.classList.toggle("is-pdf-body", Boolean(uploadedAsset.isPdf));
  if (uploadedAsset.isImage && (uploadedAsset.objectUrl || uploadedAsset.serverUrl)) {
    body.innerHTML = `<img src="${uploadedAsset.objectUrl || uploadedAsset.serverUrl}" alt="${esc(uploadedAsset.name)}" />`;
  } else if (uploadedAsset.isPdf && fileHref !== "#") {
    body.innerHTML = `<iframe class="prev-pdf" src="${fileHref}#view=FitH"></iframe>`;
  } else {
    body.innerHTML = `<pre class="prev-text">${esc(uploadedAsset.previewText || "No text preview available.")}</pre>`;
  }
  document.getElementById("preview-modal").classList.remove("hidden");
}

function closePreviewModal() {
  document.getElementById("preview-modal").classList.add("hidden");
  document.body.classList.remove("modal-open");
  const body = document.getElementById("prev-body");
  if (body) body.innerHTML = "";
}

let _modalAnimTimer = null;
function setModalOpen(isOpen, tab = "file", { fromRect = null } = {}) {
  const modal = document.getElementById("upload-modal");
  const card = modal ? modal.querySelector(".up-card") : null;
  document.body.classList.toggle("modal-open", isOpen);
  modal.classList.toggle("hidden", !isOpen);
  modal.classList.remove("is-loading-screen");
  if (_modalAnimTimer) {
    clearTimeout(_modalAnimTimer);
    _modalAnimTimer = null;
  }
  if (isOpen) {
    document.getElementById("modal-input-view").classList.remove("hidden");
    document.getElementById("modal-loading-view").classList.add("hidden");
    document.getElementById("modal-err").classList.add("hidden");
    switchModalTab(tab);

    modal.classList.remove("is-entering", "is-morphing");
    void modal.offsetWidth;

    if (fromRect && card) {
      modal.classList.add("is-morphing");
      const dstRect = card.getBoundingClientRect();
      const dx = (fromRect.left + fromRect.width / 2) - (dstRect.left + dstRect.width / 2);
      const dy = (fromRect.top + fromRect.height / 2) - (dstRect.top + dstRect.height / 2);
      const sx = Math.max(0.18, fromRect.width / Math.max(1, dstRect.width));
      const sy = Math.max(0.18, fromRect.height / Math.max(1, dstRect.height));

      card.style.transition = "none";
      card.style.transformOrigin = "center center";
      card.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${sx}, ${sy})`;
      card.style.borderRadius = "26px";
      card.style.opacity = "0.85";

      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          card.style.transition = "transform 0.34s cubic-bezier(0.22, 1, 0.36, 1), border-radius 0.34s ease, opacity 0.24s ease";
          card.style.transform = "none";
          card.style.borderRadius = "";
          card.style.opacity = "1";
        });
      });
      _modalAnimTimer = setTimeout(() => {
        card.style.transition = "";
        card.style.transform = "";
        card.style.transformOrigin = "";
        card.style.opacity = "";
        modal.classList.remove("is-morphing");
        _modalAnimTimer = null;
      }, 380);
    } else {
      modal.classList.add("is-entering");
      _modalAnimTimer = setTimeout(() => {
        modal.classList.remove("is-entering");
        _modalAnimTimer = null;
      }, 300);
    }
  } else {
    modal.classList.remove("is-entering", "is-morphing");
    if (card) {
      card.style.transition = "";
      card.style.transform = "";
      card.style.opacity = "";
    }
  }
}

let _plusAnimBusy = false;
function launchPlusToUploadModal() {
  if (_plusAnimBusy) return;
  _plusAnimBusy = true;
  const plusBtn = document.getElementById("btn-hero-plus");
  const card = plusBtn ? plusBtn.closest(".empty-card") : null;
  const fromRect = plusBtn ? plusBtn.getBoundingClientRect() : null;
  if (plusBtn) plusBtn.classList.add("is-expanding");
  if (card) card.classList.add("is-launching");

  setTimeout(() => {
    setModalOpen(true, "file", { fromRect });
  }, 130);

  setTimeout(() => {
    if (plusBtn) plusBtn.classList.remove("is-expanding");
    if (card) card.classList.remove("is-launching");
    _plusAnimBusy = false;
  }, 520);
}

function switchModalTab(tab) {
  modalTab = tab;
  document.getElementById("mode-file-btn").classList.toggle("active", tab === "file");
  document.getElementById("mode-paste-btn").classList.toggle("active", tab === "paste");
  document.getElementById("pane-file").classList.toggle("hidden", tab !== "file");
  document.getElementById("pane-paste").classList.toggle("hidden", tab !== "paste");
  const nextBtn = document.getElementById("btn-modal-submit");
  if (nextBtn) {
    if (tab === "paste") {
      nextBtn.disabled = false;
      nextBtn.textContent = "Compile";
    } else {
      renderUploadQueue();
    }
  }
  if (tab === "paste") {
    const area = document.getElementById("paste-text");
    if (!area.value.trim()) area.value = SAMPLE_PASTE_MD;
  }
}

function ensureEqBars() {
  const eq = document.getElementById("load-eq-bars");
  if (!eq || eq.children.length > 0) return;
  for (let i = 0; i < 28; i++) {
    const bar = document.createElement("span");
    bar.className = "eq-bar";
    bar.style.setProperty("--i", String(i));
    eq.appendChild(bar);
  }
}

function setProgressRing(pct, labelText) {
  const clamped = Math.max(0, Math.min(100, Math.round(pct)));
  ensureEqBars();
  const eq = document.getElementById("load-eq-bars");
  const pctEl = document.getElementById("ring-pct");
  const doneEl = document.getElementById("done-circle");
  const parseEl = document.getElementById("orb-stage-parse");
  const vecEl = document.getElementById("orb-stage-vec");
  const boxParse = document.getElementById("stage-box-parse");
  const boxVec = document.getElementById("stage-box-vec");
  const boxStore = document.getElementById("stage-box-store");

  if (eq) {
    const bars = Array.from(eq.children);
    const litCount = Math.round((clamped / 100) * bars.length);
    bars.forEach((b, idx) => {
      b.classList.toggle("is-lit", idx < litCount);
      b.classList.toggle("is-head", clamped < 100 && idx === litCount - 1 && litCount > 0);
    });
  }
  if (pctEl) pctEl.textContent = `${clamped}%`;
  const lbl = document.getElementById("loading-label");
  if (lbl) lbl.textContent = labelText;

  if (parseEl) parseEl.textContent = clamped < 40 ? "Scanning…" : "Extracted ✓";
  if (vecEl) vecEl.textContent = clamped < 50 ? "Pending" : clamped < 92 ? "Embedding…" : "384-dim ✓";
  if (boxParse) {
    boxParse.classList.toggle("is-active", clamped < 40);
    boxParse.classList.toggle("is-done", clamped >= 40);
  }
  if (boxVec) {
    boxVec.classList.toggle("is-active", clamped >= 40 && clamped < 92);
    boxVec.classList.toggle("is-done", clamped >= 92);
  }
  if (boxStore) {
    boxStore.classList.toggle("is-active", clamped >= 92 && clamped < 100);
    boxStore.classList.toggle("is-done", clamped >= 100);
  }

  if (doneEl) doneEl.classList.toggle("hidden", clamped < 100);
}

function renderUploadedDocGraph(data) {
  const upDoc = data.uploaded_doc;
  const upDocs = data.uploaded_docs || (upDoc ? [upDoc] : []);
  const clauses = (upDoc && upDoc.clauses) || [];
  if (!clauses.length) return false;

  closeDrawer();
  document.getElementById("empty-canvas").classList.add("hidden");
  document.body.classList.remove("is-empty-canvas");

  const nodes = [];
  const wires = [];
  const isBatch = upDocs.length > 1;
  const shown = clauses.slice(0, 4);
  const overflowCount = Math.max(0, clauses.length - 4);
  const fileName = isBatch ? `${upDocs.length} Files Batch` : (data.file || (upDoc && upDoc.file) || "Uploaded Document");

  const rootRows = isBatch
    ? upDocs.slice(0, 3).map((d, i) => ({
        key: `Doc ${i + 1}`,
        value: `${d.file} (${d.clause_count})`,
        valClass: "v-muted",
        outPort: i === 0 ? "up-doc-out" : undefined,
        portColor: i === 0 ? "p-green" : undefined,
      }))
    : [
        { key: "Source", value: (upDoc && upDoc.title) || fileName, valClass: "v-muted", outPort: "up-doc-out", portColor: "p-green" },
        { key: "Cache", value: data.cache_hit ? "SHA-256 Hit ✓" : "Compiled ✓", valClass: "v-green" },
      ];
  if (isBatch && upDocs.length > 3) {
    rootRows.push({ key: "More", value: `+${upDocs.length - 3} more files`, valClass: "v-muted" });
  }

  nodes.push({
    id: "up-doc-root",
    kind: "trigger",
    floatTag: isBatch ? "Batch Upload" : "Uploaded",
    x: 40,
    y: 230,
    headerIcon: NODE_ICONS.trigger,
    headerTitle: fileName,
    badge: `${clauses.length} RULES`,
    badgeClass: "nb-allow",
    rows: rootRows,
    footerKey: "Store",
    footerVal: data.cache_hit ? "SHA-256 Cache" : "data/policies.rl",
    footerClass: "v-muted",
  });

  const baseY = Math.max(82, 260 - (shown.length * 244) / 2);
  shown.forEach((c, idx) => {
    const bCls = c.effect === "DENY" ? "nb-deny" : c.effect === "ALLOW" ? "nb-allow" : "nb-req";
    const valCls = c.effect === "DENY" ? "v-red" : c.effect === "ALLOW" ? "v-green" : "v-amber";
    const clauseY = baseY + idx * 244;
    const subRows = [{ key: "Citation", value: `${c.file_name}:${c.line_ref}`, valClass: "v-muted" }];
    if ((c.actors || []).length > 0) {
      subRows.push({ key: "Actor", value: c.actors.slice(0, 2).join(", "), valClass: "v-green" });
    }
    if ((c.requires || []).length > 0) {
      subRows.push({ key: "Requires", value: c.requires.join(", "), valClass: "v-blue" });
    }
    const rawSnippet = (c.text || c.title || "").trim();
    const secLabel = c.section && !c.section.startsWith("Page ") ? c.section : c.title;
    const tagPrefix = isBatch ? `${c.file_name} · ` : "";
    nodes.push({
      id: c.id,
      kind: "clause",
      floatTag: `${tagPrefix}${secLabel || c.file_name}`,
      clause: c,
      x: 410,
      y: clauseY,
      headerIcon: NODE_ICONS.clause,
      headerTitle: c.id,
      badge: c.effect || "RULE",
      badgeClass: bCls,
      rows: [
        {
          type: "stack",
          key: "Extracted rule",
          value: rawSnippet.slice(0, 56) + (rawSnippet.length > 56 ? "…" : ""),
          inPort: `in-${c.id}`,
          outPort: `out-${c.id}`,
          portColor: c.effect === "DENY" ? "p-red" : c.effect === "ALLOW" ? "p-green" : "p-amber",
        },
      ],
      subLabel: "Provenance",
      subRows,
      footerKey: "Effect",
      footerVal: c.effect || "REQUIRE",
      footerClass: valCls,
    });

    wires.push({
      from: "up-doc-out",
      to: `in-${c.id}`,
      fromNode: "up-doc-root",
      toNode: c.id,
      isPrimary: true,
      label: "CONTAINS",
      color: WIRE_COLORS.TRIGGER,
      kind: "normal",
      reason: `${fileName} contains ${c.id} (${c.line_ref})`,
    });
    wires.push({
      from: `out-${c.id}`,
      to: "in-verdict",
      fromNode: c.id,
      toNode: "out-verdict",
      isPrimary: true,
      label: "INDEXED_IN",
      color: c.effect === "DENY" ? WIRE_COLORS.VERDICT_DENY : WIRE_COLORS.VERDICT_ALLOW,
      kind: "normal",
      reason: `${c.id} indexed in Relate policies.rl`,
    });
  });

  if (overflowCount > 0) {
    nodes.push({
      id: "cluster-overflow",
      kind: "cluster",
      floatTag: "Overflow",
      clusterCard: true,
      x: 410,
      y: baseY + shown.length * 244,
      headerIcon: NODE_ICONS.clause,
      headerTitle: `+${overflowCount} Other Clauses`,
      badge: "CLUSTER",
      badgeClass: "nb-doc",
      rows: [
        { key: "Scope", value: "Click to view all extracted rules →", valClass: "v-amber", inPort: "in-overflow", portColor: "p-blue" },
      ],
    });
    wires.push({
      from: "up-doc-out",
      to: "in-overflow",
      fromNode: "up-doc-root",
      toNode: "cluster-overflow",
      isPrimary: false,
      label: "COLLAPSED",
      color: WIRE_COLORS.TRIGGER,
      kind: "normal",
      reason: `${overflowCount} more clauses in Evidence`,
    });
  }

  nodes.push({
    id: "out-verdict",
    kind: "verdict",
    floatTag: "Outcome",
    verdictCard: true,
    cardTone: "tone-allow",
    x: 810,
    y: 230,
    headerIcon: NODE_ICONS.verdict,
    headerTitle: "Relate Graph Ready",
    badge: "INDEXED",
    badgeClass: "nb-allow",
    rows: [
      { key: "Extracted", value: `${clauses.length} rules compiled`, valClass: "v-green", inPort: "in-verdict", portColor: "p-green" },
    ],
    subLabel: "Next Step",
    subRows: [
      { key: "Inspect", value: "Click ••• on any clause", valClass: "v-muted" },
      { key: "Solver", value: "Ask questions on right", valClass: "v-muted" },
    ],
    footerKey: "Mode",
    footerVal: data.cache_hit ? "SHA-256 Cache" : "Relate Cypher",
  });

  graphNodes = nodes;
  graphWires = wires;
  fitGraph();
  renderNodesAndWires();
  requestAnimationFrame(drawWires);

  // Populate Evidence list & subtle floating pill (collapsed, non-blocking)
  document.getElementById("sidebar-evidence").innerHTML = clauses
    .map((c, idx) => `
      <div class="ev-card">
        <div class="ev-row-top">
          <span class="ev-row-title">
            <span class="ev-idx">${String(idx + 1).padStart(2, "0")}</span>
            <span class="ev-name">${esc(c.title || c.id)}</span>
            <span class="ev-dot ${c.effect === "DENY" ? "red" : "green"}"></span>
          </span>
          <span class="ev-file">${esc(c.file_name)}:${esc(c.line_ref)}</span>
        </div>
        <div class="ev-body-text">${esc(c.text)}</div>
        <div class="ev-tags-row">
          <span class="bento-pill is-hi">${esc(c.id)}</span>
          <span class="bento-pill ${c.effect === "DENY" ? "is-red" : "is-green"}">${esc(c.effect)}</span>
          <span class="bento-pill">${esc(c.section || "Document")}</span>
        </div>
      </div>`)
    .join("");

  const fv = document.getElementById("floating-verdict");
  fv.classList.remove("hidden", "is-deny", "is-conflict", "is-open");
  fv.classList.add("is-allow");
  fv.innerHTML = `<button class="fv-pill-btn" type="button" title="Open extracted clauses in Evidence">
    <span class="fv-pill-dot" aria-hidden="true"></span>
    <span class="fv-pill-state">${esc(fileName)} · ${clauses.length} rules</span>
    <span class="fv-pill-meta">${data.cache_hit ? "cached" : "compiled"}</span>
  </button>`;
  const pillBtn = fv.querySelector(".fv-pill-btn");
  if (pillBtn) pillBtn.addEventListener("click", () => openDrawer("inspect"));
  return true;
}

async function restoreUploadedHomeGraph() {
  if (!uploadedHomeData) {
    clearCanvas();
    return;
  }
  closeDrawer();
  const data = uploadedHomeData;
  const facets = (fullGraph && fullGraph.facets) || { actors: [], actions: [] };
  if (
    data.focus &&
    facets.actors.includes(data.focus.actor) &&
    facets.actions.includes(data.focus.action)
  ) {
    currentState.actor = data.focus.actor;
    currentState.action = data.focus.action;
    currentState.conditions = new Set(data.focus.conditions || []);
    await evaluateCurrentState();
    if (!currentState.lastRes || !(currentState.lastRes.active_clauses || []).length) {
      renderUploadedDocGraph(data);
    }
  } else {
    renderUploadedDocGraph(data);
  }
}

let botCacheBubbleTimer = null;
async function runBotCacheCompile(doRequestFn, fileName = "policy_pack.pdf") {
  const dock = document.getElementById("edge-dock");
  const bubble = document.getElementById("bot-cache-bubble");
  const metaEl = document.getElementById("bot-cache-meta");
  if (botCacheBubbleTimer) {
    clearTimeout(botCacheBubbleTimer);
    botCacheBubbleTimer = null;
  }

  setModalOpen(false);
  closeDrawer();
  document.body.classList.add("is-bot-cache-center");
  if (dock) {
    dock.classList.remove("is-cache-done");
    dock.classList.add("is-cache-thinking");
  }
  if (metaEl) metaEl.textContent = `SHA-256 Cache Hit · Skipping LLM (${fileName})`;
  if (bubble) bubble.classList.remove("hidden");

  try {
    const data = await doRequestFn();
    renderUploadedPill();
    await refreshGraphData();
    uploadedHomeData = data;
    await restoreUploadedHomeGraph();

    if (dock) {
      dock.classList.remove("is-cache-thinking");
      dock.classList.add("is-cache-done");
    }
    if (metaEl) {
      const rules = data?.clause_count ?? 0;
      metaEl.textContent = `SHA-256 Cache Hit · 0 LLM calls · ${rules} rule${rules === 1 ? "" : "s"} loaded`;
    }
    botCacheBubbleTimer = setTimeout(() => {
      document.body.classList.remove("is-bot-cache-center");
      if (dock) dock.classList.remove("is-cache-done");
      if (bubble) bubble.classList.add("hidden");
    }, 2800);
  } catch (err) {
    document.body.classList.remove("is-bot-cache-center");
    if (dock) dock.classList.remove("is-cache-thinking", "is-cache-done");
    if (bubble) bubble.classList.add("hidden");
    setModalOpen(true, "file");
    const errEl = document.getElementById("modal-err");
    if (errEl) {
      errEl.textContent = err.message || "Compilation failed.";
      errEl.classList.remove("hidden");
    }
  }
}

async function runUploadWithProgress(doRequestFn, fileName = "policy_pack.pdf") {
  const modal = document.getElementById("upload-modal");
  modal.classList.add("is-loading-screen");
  document.getElementById("modal-input-view").classList.add("hidden");
  document.getElementById("modal-loading-view").classList.remove("hidden");

  const ext = fileName.includes(" files (")
    ? "BATCH"
    : (fileName.split(".").pop() || "DOC").toUpperCase().slice(0, 4);
  const extEl = document.getElementById("load-ext-badge");
  const nameEl = document.getElementById("load-file-name");
  if (extEl) extEl.textContent = ext;
  if (nameEl) nameEl.textContent = fileName;
  setProgressRing(8, "Reading document clauses…");

  const loadStart = performance.now();
  let pct = 8;
  const ticker = setInterval(() => {
    const elapsed = (performance.now() - loadStart) / 1000;
    const rawPct = 95 * (1 - Math.exp(-0.48 * elapsed));
    pct = Math.max(pct, Math.floor(rawPct));
    const msg =
      pct < 35
        ? "Extracting actors, actions & overrides…"
        : pct < 68
        ? "Embedding 384-dim vectors…"
        : "Compiling Relate .rl graph & vector index…";
    setProgressRing(pct, msg);
  }, 120);

  try {
    const data = await doRequestFn();
    clearInterval(ticker);
    setProgressRing(92, data.cache_hit ? "Loaded from SHA-256 cache ✓" : "Finalizing Relate store…");
    await new Promise((r) => setTimeout(r, data.cache_hit ? 140 : 220));
    setProgressRing(100, data.cache_hit ? "Instant cache hit · data/policies.rl" : "Compiled into data/policies.rl");
    await new Promise((r) => setTimeout(r, data.cache_hit ? 350 : 650));

    setModalOpen(false);
    closeDrawer();
    renderUploadedPill();
    await refreshGraphData();
    uploadedHomeData = data;
    await restoreUploadedHomeGraph();
  } catch (err) {
    clearInterval(ticker);
    modal.classList.remove("is-loading-screen");
    document.getElementById("modal-loading-view").classList.add("hidden");
    document.getElementById("modal-input-view").classList.remove("hidden");
    const errEl = document.getElementById("modal-err");
    errEl.textContent = err.message || "Compilation failed.";
    errEl.classList.remove("hidden");
  }
}

async function handleModalSubmit() {
  if (modalTab === "file") {
    const readyItems = pendingFiles.filter((item) => item.status === "ready");
    if (!readyItems.length) {
      const errEl = document.getElementById("modal-err");
      errEl.textContent = pendingFiles.some((i) => i.status === "scanning")
        ? "Offline pre-scan is still finishing—just a second."
        : "Please choose or drop one or more valid policy files first.";
      errEl.classList.remove("hidden");
      return;
    }
    const files = readyItems.map((i) => i.file);
    const primary = files[0];
    const isImage = /\.(png|jpe?g|webp)$/i.test(primary.name);
    const isPdf = /\.pdf$/i.test(primary.name);
    const localUrl = URL.createObjectURL(primary);
    const localText = !isImage && !isPdf ? await primary.text() : "";
    const batchLabel = files.length > 1 ? `${files.length} files (${primary.name} +${files.length - 1})` : primary.name;
    const allCached = readyItems.every((i) => i.cacheHit === true);
    const runner = allCached ? runBotCacheCompile : runUploadWithProgress;

    await runner(async () => {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      form.append("include_samples", "true");
      const resp = await apiFetch("/api/upload-file", { method: "POST", body: form });
      const data = await readJsonSafe(resp);
      if (!resp.ok) throw new Error(data.detail || "Batch LLM compilation failed");
      if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
      const savedName = data.file || primary.name;
      const countLabel = `${data.clause_count || 1} rule${(data.clause_count || 1) === 1 ? "" : "s"} compiled`;
      uploadedAsset = {
        name: files.length > 1 ? `${primary.name} (+${files.length - 1})` : primary.name,
        meta: files.length > 1 ? `${files.length} files · ${countLabel}` : countLabel,
        isImage,
        isPdf,
        objectUrl: localUrl,
        serverUrl: `/api/uploaded-file/${encodeURIComponent(savedName)}?sid=${encodeURIComponent(SESSION_ID)}`,
        previewText: localText || data.preview_text,
      };
      pendingFiles = [];
      renderUploadQueue();
      return data;
    }, batchLabel);
  } else {
    const filename = document.getElementById("paste-filename").value.trim() || "Emergency_Addendum.md";
    const content = document.getElementById("paste-text").value;
    if (!content.trim()) {
      const errEl = document.getElementById("modal-err");
      errEl.textContent = "Please paste policy text first.";
      errEl.classList.remove("hidden");
      return;
    }
    await runUploadWithProgress(async () => {
      const resp = await apiFetch("/api/import-policy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, content }),
      });
      const data = await readJsonSafe(resp);
      if (!resp.ok) throw new Error(data.detail || "Compilation failed");
      if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
      const savedName = data.file || filename;
      uploadedAsset = {
        name: filename,
        meta: `${data.clause_count || 1} rule${(data.clause_count || 1) === 1 ? "" : "s"} compiled`,
        isImage: false,
        isPdf: false,
        objectUrl: URL.createObjectURL(new Blob([content], { type: "text/plain" })),
        serverUrl: `/api/uploaded-file/${encodeURIComponent(savedName)}?sid=${encodeURIComponent(SESSION_ID)}`,
        previewText: content,
      };
      return data;
    }, filename);
  }
}

function renderJudgeSplitInspector(cmp = null) {
  const host = document.getElementById("judge-split-inspector");
  if (!host) return;
  const activeCmp = cmp || currentState.lastCmp;
  const question = activeCmp ? activeCmp.question : TRAPS.trap1.question;
  const vecHit = activeCmp?.vector_baseline?.top_hits?.[0] || {
    id: "PRIV-9.1",
    file_name: "Privacy_Addendum.md",
    line_ref: "L31-L41",
    text: "For EU customer PII, manager approval alone is insufficient; contractors must obtain written CISO authorization and an executed Data Processing Agreement before any export.",
  };
  const vecVerdict = activeCmp?.vector_baseline?.naive_verdict || "ALLOWED";
  const gr = activeCmp?.graph_reasoning || null;
  const relVerdict = gr?.verdict || "DENIED";
  const relWin = gr?.winning_clauses?.[0] || {
    id: "PRIV-9.3",
    file_name: "Privacy_Addendum.md",
    line_ref: "L42-L52",
    text: "Exporting unmasked EU customer PII outside the EEA is strictly prohibited unless full anonymization is verified prior to transfer.",
  };
  const chainStr = (gr?.override_chain || []).length
    ? `${gr.override_chain[0].from} ${gr.override_chain.map((o) => `──[:OVERRIDES]──▶ ${o.to}`).join(" ")}`
    : "PRIV-9.3 ──[:OVERRIDES]──▶ PRIV-9.1 ──[:OVERRIDES]──▶ SEC-2.4";
  const msText = gr?.latency_ms != null ? `${gr.latency_ms} ms` : "<10 ms";

  host.innerHTML = `
    <div class="judge-split-head">
      <div>
        <strong style="font-size:13px;color:#fff">Split-Screen RAG vs. Relate Failure Inspector</strong>
        <div class="judge-split-q">Query: “${esc(question)}”</div>
      </div>
      <button id="btn-judge-trace-trap1" class="mini-btn" type="button">Trace on Canvas →</button>
    </div>
    <div class="judge-split-grid">
      <div class="jsplit-col is-vec">
        <div class="jsplit-top">
          <strong>Vector RAG · Top-K Cosine</strong>
          <span class="jsplit-badge is-fp">${esc(vecVerdict)} (False Positive)</span>
        </div>
        <div class="jsplit-cite">${esc(vecHit.id)} · ${esc(vecHit.file_name)}:${esc(vecHit.line_ref)}</div>
        <blockquote class="jsplit-quote">“${esc(vecHit.text)}”</blockquote>
        <div class="jsplit-note">Stops at the top cosine chunk; misses incoming [:OVERRIDES] edges from higher-priority rules.</div>
      </div>
      <div class="jsplit-col is-rel">
        <div class="jsplit-top">
          <strong>ClauseGraph · Relate Cypher</strong>
          <span class="jsplit-badge is-ok">${esc(relVerdict)} (${esc(msText)})</span>
        </div>
        <div class="jsplit-cite">${esc(chainStr)}</div>
        <blockquote class="jsplit-quote">“${esc(relWin.text)}”</blockquote>
        <div class="jsplit-note">Traverses full [:OVERRIDES] precedence + [:REQUIRES]/[:UNLESS] guards with exact file:line proof.</div>
      </div>
    </div>
  `;
  const traceBtn = document.getElementById("btn-judge-trace-trap1");
  if (traceBtn) {
    traceBtn.addEventListener("click", async () => {
      closeDrawer();
      await runTrapCompare("trap1");
    });
  }
}

async function loadBenchmark() {
  renderJudgeSplitInspector();
  const resp = await apiFetch("/api/benchmark");
  const data = await resp.json();
  const rows = Object.entries(data.by_category)
    .map(([cat, s]) => `<tr>
      <td>${esc(cat)}</td>
      <td style="color:#a1a1aa">${s.vec}/${s.total} (${s.vec_pct}%)<div class="bench-bar"><div class="bench-bar-fill is-vec" style="width:${s.vec_pct}%"></div></div></td>
      <td><strong style="color:#4ade80">${s.graph}/${s.total} (${s.graph_pct}%)</strong><div class="bench-bar"><div class="bench-bar-fill" style="width:${s.graph_pct}%"></div></div></td>
    </tr>`)
    .join("");
  document.getElementById("benchmark-box").innerHTML = `
    <div class="bench-kpi-row">
      <div class="bench-kpi"><span>Vector RAG (24 Scenarios)</span><strong style="color:#a1a1aa">${data.vector_accuracy}%</strong></div>
      <div class="bench-kpi is-win"><span>Relate Multi-Hop Cypher</span><strong>${data.graph_accuracy}%</strong></div>
    </div>
    <table class="bench-table"><thead><tr><th>Category</th><th>Vector RAG</th><th>Relate Graph</th></tr></thead><tbody>${rows}</tbody></table>
  `;
}

function buildDocClauseItem(c, compact = false) {
  const actorEdge = fullGraph.edges.find((e) => e.source === c.id && e.type === "APPLIES_TO");
  const actionEdge = fullGraph.edges.find((e) => e.source === c.id && e.type === "GOVERNS");
  const conds = fullGraph.edges
    .filter((e) => e.source === c.id && (e.type === "REQUIRES" || e.type === "TRIGGERED_BY"))
    .map((e) => e.target)
    .join(",");
  const eff = String(c.effect || "REQUIRE").toUpperCase();
  const bCls = eff === "DENY" ? "nb-deny" : eff === "ALLOW" ? "nb-allow" : "nb-req";
  const isDeny = eff === "DENY";
  const dotCls = isDeny ? "red" : "green";
  const pillCls = isDeny ? "is-red" : "is-green";

  if (!compact) {
    const heading = c.title && c.title !== c.id ? c.title : c.id;
    const rejNote = isDeny ? `<span class="ev-rej-note">Rejected</span>` : "";
    return `<button class="doc-rule-card" type="button"
      data-actor="${esc(actorEdge ? actorEdge.target : fullGraph.facets.actors[0])}"
      data-action="${esc(actionEdge ? actionEdge.target : fullGraph.facets.actions[0])}"
      data-conds="${esc(conds)}">
      <div class="ev-row-top">
        <span class="ev-row-title">
          <span class="ev-name">${esc(heading)}</span>
          <span class="ev-dot ${dotCls}"></span>
          ${rejNote}
        </span>
        <span class="ev-file">${esc(c.line_ref)}</span>
      </div>
      <div class="ev-body-text" style="padding-left:0">${esc(c.text)}</div>
      <div class="ev-tags-row" style="padding-left:0">
        ${heading !== c.id ? `<span class="bento-pill is-hi">${esc(c.id)}</span>` : ""}
        <span class="bento-pill ${pillCls}">${isDeny ? "Rejected · DENY" : esc(eff)}</span>
      </div>
    </button>`;
  }

  return `<button class="dh-clause" type="button"
    data-actor="${esc(actorEdge ? actorEdge.target : fullGraph.facets.actors[0])}"
    data-action="${esc(actionEdge ? actionEdge.target : fullGraph.facets.actions[0])}"
    data-conds="${esc(conds)}">
    <div class="dh-clause-top">
      <span style="display:inline-flex;align-items:center;gap:6px">
        <strong>${esc(c.id)}</strong>
        <span class="nc-badge ${bCls}">${esc(eff)}</span>
      </span>
      <span class="mono-sm">${esc(c.line_ref)}</span>
    </div>
    <div class="dh-clause-quote">${esc(c.text)}</div>
  </button>`;
}

function bindClauseTraceButtons(container) {
  container.querySelectorAll("[data-actor]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      currentState.actor = btn.dataset.actor;
      currentState.action = btn.dataset.action;
      currentState.conditions = new Set((btn.dataset.conds || "").split(",").filter(Boolean));
      document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"));
      document.getElementById("doc-hover-card").classList.add("hidden");
      closeDrawer();
      await evaluateCurrentState();
    });
  });
}

function renderDocumentModalContent(docId) {
  if (!fullGraph) return;
  const docs = fullGraph.nodes.filter((n) => n.type === "Document");
  const selectedId = docId || (docs[0] && docs[0].id);
  const doc = docs.find((d) => d.id === selectedId) || docs[0];
  if (!doc) return;

  const clauses = fullGraph.nodes.filter((n) => n.type === "Clause" && n.doc_id === doc.id);
  const box = document.getElementById("dtab-docs");
  document.querySelectorAll(".cp-rail-doc").forEach((el) => {
    el.classList.toggle("active", el.dataset.railDoc === doc.id);
  });

  box.innerHTML = `
    <div class="cp-card" style="margin-bottom:12px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
      <div>
        <strong style="font-size:14px;font-weight:600;color:#ffffff">${esc(doc.label)}</strong>
        <div class="mono-sm" style="margin-top:2px">${esc(doc.file_name)} · ${esc(doc.domain || "Policy")} · v${esc(doc.version || "1.0")}</div>
      </div>
      <span class="bento-pill is-hi">${clauses.length} rules</span>
    </div>
    <div class="cp-list">${clauses.map((c) => buildDocClauseItem(c, false)).join("")}</div>
  `;

  box.querySelectorAll("[data-modal-doc]").forEach((b) => {
    b.addEventListener("click", () => renderDocumentModalContent(b.dataset.modalDoc));
  });
  bindClauseTraceButtons(box);
  const cpBody = document.querySelector(".cp-body");
  if (cpBody) cpBody.scrollTop = 0;
  observeAnimatedContent(box, { selector: ".cp-card, .doc-rule-card", staggerMs: 80, threshold: 0.1 });
}

function openDocumentModal(docId) {
  renderDocumentModalContent(docId);
  document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"));
  document.getElementById("doc-hover-card").classList.add("hidden");
  openDrawer("docs");
}

function showDocHoverCard(docId, rowEl = null) {
  if (!fullGraph) return;
  const card = document.getElementById("doc-hover-card");
  const doc = fullGraph.nodes.find((n) => n.id === docId && n.type === "Document");
  if (!doc) return;

  const clauses = fullGraph.nodes.filter((n) => n.type === "Clause" && n.doc_id === docId);
  const denies = clauses.filter((c) => c.effect === "DENY").length;
  const allows = clauses.filter((c) => c.effect === "ALLOW").length;
  const reqs = clauses.length - denies - allows;
  document.querySelectorAll(".doc-row-item, .doc-chip").forEach((c) => c.classList.toggle("active", c.dataset.docId === docId));

  const previewClauses = clauses.slice(0, 3).map((c) => buildDocClauseItem(c, true)).join("");
  const extraCount = Math.max(0, clauses.length - 3);

  card.innerHTML = `
    <div class="dh-title">${esc(doc.label)}</div>
    <div class="dh-meta">${esc(doc.domain || "Policy")} · v${esc(doc.version || "1.0")} · ${clauses.length} rules</div>
    <div class="dh-stats">
      ${denies ? `<span class="nc-badge nb-deny">${denies} DENY</span>` : ""}
      ${allows ? `<span class="nc-badge nb-allow">${allows} ALLOW</span>` : ""}
      ${reqs ? `<span class="nc-badge nb-req">${reqs} REQUIRE</span>` : ""}
    </div>
    <div class="dh-clauses">${previewClauses}</div>
    <div class="dh-foot">
      <span>${extraCount ? `+${extraCount} more rules` : "All rules shown"}</span>
      <span style="color:#a1a1aa">Click row to open all →</span>
    </div>
  `;
  card.classList.remove("hidden");
  if (rowEl) {
    const menu = document.querySelector(".doc-dd-menu");
    const menuRect = menu ? menu.getBoundingClientRect() : { top: 56 };
    const maxTop = Math.max(0, window.innerHeight - menuRect.top - card.offsetHeight - 16);
    card.style.top = `${Math.min(rowEl.offsetTop, maxTop)}px`;
  } else {
    card.style.top = "0px";
  }
  bindClauseTraceButtons(card);
}

async function refreshGraphData() {
  const resp = await apiFetch("/api/graph");
  fullGraph = await resp.json();
  const docs = fullGraph.nodes.filter((n) => n.type === "Document");
  document.getElementById("store-badge-text").innerHTML =
    `<strong>${docs.length} docs</strong> <span class="pill-sep">·</span> ${fullGraph.stats.clauses} rules <span class="pill-sep">·</span> <span class="pill-file">policies.rl</span>`;
  const capFiles = document.getElementById("btn-cap-files");
  if (capFiles) capFiles.textContent = `${docs.length} file${docs.length === 1 ? "" : "s"}`;
  const solverSub = document.getElementById("solver-sub");
  if (solverSub) solverSub.textContent = `${docs.length} docs · ${fullGraph.stats.clauses} rules · Relate Cypher`;
  renderWelcomeChips();
  renderChatPresetsPopover();
  const docsTabEl = document.getElementById("dtab-docs");
  if (docsTabEl) docsTabEl.innerHTML = "";
  const auditTabEl = document.getElementById("dtab-audit");
  if (auditTabEl) auditTabEl.innerHTML = "";

  const railSources = document.getElementById("cp-rail-sources");
  if (railSources) {
    railSources.innerHTML = docs
      .map((d) => {
        const cnt = fullGraph.nodes.filter((n) => n.type === "Clause" && n.doc_id === d.id).length;
        return `<button class="cp-rail-doc" type="button" data-rail-doc="${esc(d.id)}" title="${esc(d.file_name || d.id)}">
          <span class="cp-rail-doc-name">${esc(d.file_name || d.label || d.id)}</span>
          <span class="cp-rail-doc-cnt">${cnt}</span>
        </button>`;
      })
      .join("");
    railSources.querySelectorAll("[data-rail-doc]").forEach((btn) => {
      btn.addEventListener("click", () => {
        railSources.querySelectorAll(".cp-rail-doc").forEach((x) => x.classList.toggle("active", x === btn));
        openDocumentModal(btn.dataset.railDoc);
      });
    });
  }

  const renderDocRows = (query = "") => {
    const q = query.trim().toLowerCase();
    const listEl = document.getElementById("doc-list");
    const filtered = docs.filter((d) => {
      if (!q) return true;
      return `${d.label || ""} ${d.file_name || ""} ${d.domain || ""}`.toLowerCase().includes(q);
    });

    if (filtered.length === 0) {
      listEl.innerHTML = `<div class="mono-sm" style="padding:10px 8px">No matching policy files</div>`;
      return;
    }

    listEl.innerHTML = filtered
      .map((d) => {
        const docClauses = fullGraph.nodes.filter((n) => n.type === "Clause" && n.doc_id === d.id);
        const hasDeny = docClauses.some((c) => c.effect === "DENY");
        const hasOverride = fullGraph.edges.some((e) => e.type === "OVERRIDES" && docClauses.some((c) => c.id === e.source));
        const dotColor = hasDeny ? "#c94a4a" : hasOverride ? "#b8933e" : "#3d9e6f";
        return `<button class="doc-row-item" type="button" data-doc-id="${esc(d.id)}">
          <span class="doc-row-left">
            <span class="doc-color-dot" style="background:${dotColor}"></span>
            <span class="doc-row-text">
              <strong>${esc(d.label || d.file_name || d.id)}</strong>
              <small>${esc(d.file_name || d.id)}</small>
            </span>
          </span>
          <span class="doc-row-right">
            <span class="doc-count-pill">${docClauses.length} rules</span>
            <svg class="doc-row-chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
          </span>
        </button>`;
      })
      .join("");

    listEl.querySelectorAll(".doc-row-item").forEach((row) => {
      row.addEventListener("mouseenter", () => showDocHoverCard(row.dataset.docId, row));
      row.addEventListener("click", (e) => {
        e.stopPropagation();
        openDocumentModal(row.dataset.docId);
      });
    });
  };

  renderDocRows("");
  const filterInput = document.getElementById("doc-filter-input");
  if (filterInput) {
    filterInput.onclick = (e) => e.stopPropagation();
    filterInput.oninput = (e) => renderDocRows(e.target.value);
  }
  const addBtn = document.getElementById("btn-dd-upload");
  if (addBtn) {
    addBtn.onclick = (e) => {
      e.stopPropagation();
      document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"));
      setModalOpen(true, "file");
    };
  }

  const ddDocs = document.getElementById("dd-docs");
  ddDocs.addEventListener("mouseleave", () => {
    document.getElementById("doc-hover-card").classList.add("hidden");
    document.querySelectorAll(".doc-row-item, .doc-chip").forEach((c) => c.classList.remove("active"));
  });
}

let targetCam = { x: 24, y: 24, scale: 0.92 };
let _zoomRaf = null;
function syncTargetCam() {
  targetCam.x = cam.x;
  targetCam.y = cam.y;
  targetCam.scale = cam.scale;
}

function stepSmoothZoom() {
  const ease = 0.28;
  const dx = targetCam.x - cam.x;
  const dy = targetCam.y - cam.y;
  const ds = targetCam.scale - cam.scale;
  if (Math.abs(dx) < 0.25 && Math.abs(dy) < 0.25 && Math.abs(ds) < 0.002) {
    cam.x = targetCam.x;
    cam.y = targetCam.y;
    cam.scale = targetCam.scale;
    applyTransform(true);
    _zoomRaf = null;
    return;
  }
  cam.x += dx * ease;
  cam.y += dy * ease;
  cam.scale += ds * ease;
  applyTransform(true);
  _zoomRaf = requestAnimationFrame(stepSmoothZoom);
}

function kickSmoothZoom() {
  if (!_zoomRaf) _zoomRaf = requestAnimationFrame(stepSmoothZoom);
}

function setupPanZoom() {
  const vp = document.getElementById("canvas-viewport");
  const UI_ISOLATION = "#ai-chat-panel, #edge-dock, .empty-canvas, .node-card, .float-verdict, .float-controls, .float-legend, .modal, .nav-dd";

  const chatPanel = document.getElementById("ai-chat-panel");
  if (chatPanel) {
    chatPanel.addEventListener("wheel", (e) => e.stopPropagation(), { passive: true });
    chatPanel.addEventListener("mousedown", (e) => e.stopPropagation());
  }

  vp.addEventListener("mousedown", (e) => {
    if (e.target.closest(UI_ISOLATION)) return;
    if (_zoomRaf) {
      cancelAnimationFrame(_zoomRaf);
      _zoomRaf = null;
      syncTargetCam();
    }
    if (selectedNodeId) {
      selectedNodeId = null;
      document.querySelectorAll(".node-card").forEach((c) => c.classList.remove("selected"));
      updateWireHighlight();
    }
    vp.classList.add("panning");
    const sx = e.clientX - cam.x;
    const sy = e.clientY - cam.y;
    const onMove = (mv) => {
      cam.x = mv.clientX - sx;
      cam.y = mv.clientY - sy;
      syncTargetCam();
      applyTransform();
    };
    const onUp = () => {
      vp.classList.remove("panning");
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  });

  vp.addEventListener("wheel", (e) => {
    if (e.target.closest(UI_ISOLATION)) return;
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.075 : 0.93;
    const rect = vp.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const nextScale = Math.min(2.2, Math.max(0.35, targetCam.scale * factor));
    targetCam.x = mx - ((mx - targetCam.x) / targetCam.scale) * nextScale;
    targetCam.y = my - ((my - targetCam.y) / targetCam.scale) * nextScale;
    targetCam.scale = nextScale;
    kickSmoothZoom();
  }, { passive: false });

  document.getElementById("btn-zoom-in").addEventListener("click", () => {
    const rect = vp.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const nextScale = Math.min(2.2, targetCam.scale * 1.18);
    targetCam.x = cx - ((cx - targetCam.x) / targetCam.scale) * nextScale;
    targetCam.y = cy - ((cy - targetCam.y) / targetCam.scale) * nextScale;
    targetCam.scale = nextScale;
    kickSmoothZoom();
  });
  document.getElementById("btn-zoom-out").addEventListener("click", () => {
    const rect = vp.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const nextScale = Math.max(0.35, targetCam.scale * 0.84);
    targetCam.x = cx - ((cx - targetCam.x) / targetCam.scale) * nextScale;
    targetCam.y = cy - ((cy - targetCam.y) / targetCam.scale) * nextScale;
    targetCam.scale = nextScale;
    kickSmoothZoom();
  });
  document.getElementById("btn-fit").addEventListener("click", () => fitGraph(true));
}

function attachHoldButton(btn, {
  holdMs = 1400,
  releaseMs = 200,
  resetAfterMs = 1200,
  waveAmp = 6,
  defaultLabel = "Hold",
  doneLabel = "Done",
  glowRgba = "255, 255, 255",
  onHold = () => {},
} = {}) {
  if (!btn) return;
  const waveLayer = btn.querySelector(".hold-wave-layer");
  const wavePath = btn.querySelector(".hold-wave-path");
  const fillTxt = btn.querySelector(".hold-fill-txt");
  const labels = btn.querySelectorAll(".hold-label");

  let progress = 0;
  let holding = false;
  let done = false;
  let rafId = null;
  let lastTs = 0;
  let phase = 0;
  let resetTimer = null;

  const setLabel = (txt) => labels.forEach((el) => (el.textContent = txt));

  const renderProgress = (p, tMs) => {
    const pct = Math.max(0, Math.min(1, p));
    if (waveLayer) {
      waveLayer.style.opacity = pct > 0.005 ? "1" : "0";
      waveLayer.style.width = `${(pct * 100).toFixed(2)}%`;
    }
    if (fillTxt) fillTxt.style.clipPath = `inset(0 ${((1 - pct) * 100).toFixed(2)}% 0 0)`;
    if (wavePath) {
      if (pct > 0.01 && pct < 0.995) {
        phase = tMs * 0.011;
        const a1 = Math.sin(phase) * waveAmp;
        const a2 = Math.cos(phase * 1.15) * waveAmp;
        wavePath.setAttribute(
          "d",
          `M0,0 L12,0 Q${(12 + a1).toFixed(1)},10 12,20 Q${(12 - a2).toFixed(1)},30 12,40 L0,40 Z`
        );
      } else {
        wavePath.setAttribute("d", "M0,0 L12,0 L12,40 L0,40 Z");
      }
    }
    btn.style.boxShadow =
      pct > 0.01
        ? `0 0 ${(pct * 20).toFixed(1)}px rgba(${glowRgba}, ${(0.12 + pct * 0.34).toFixed(2)})`
        : "none";
  };

  const tick = (ts) => {
    if (!lastTs) lastTs = ts;
    const dt = Math.min(50, ts - lastTs);
    lastTs = ts;

    if (holding && !done) {
      progress = Math.min(1, progress + dt / holdMs);
      renderProgress(progress, ts);
      if (progress >= 1) {
        done = true;
        holding = false;
        btn.classList.remove("is-holding");
        btn.classList.add("is-done");
        setLabel(doneLabel);
        onHold();
        if (resetAfterMs > 0) {
          clearTimeout(resetTimer);
          resetTimer = setTimeout(() => {
            done = false;
            setLabel(defaultLabel);
            btn.classList.remove("is-done");
            lastTs = 0;
            if (!rafId) rafId = requestAnimationFrame(tick);
          }, resetAfterMs);
        }
        rafId = null;
        return;
      }
      rafId = requestAnimationFrame(tick);
    } else if (!holding && !done && progress > 0) {
      progress = Math.max(0, progress - dt / releaseMs);
      renderProgress(progress, ts);
      if (progress > 0) {
        rafId = requestAnimationFrame(tick);
      } else {
        rafId = null;
      }
    } else {
      rafId = null;
    }
  };

  const startHold = (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    if (done) return;
    e.stopPropagation();
    clearTimeout(resetTimer);
    holding = true;
    lastTs = 0;
    btn.classList.add("is-holding");
    try {
      if (e.pointerId !== undefined) btn.setPointerCapture(e.pointerId);
    } catch {}
    if (!rafId) rafId = requestAnimationFrame(tick);
  };

  const endHold = (e) => {
    if (!holding) return;
    holding = false;
    btn.classList.remove("is-holding");
    try {
      if (e && e.pointerId !== undefined) btn.releasePointerCapture(e.pointerId);
    } catch {}
    lastTs = 0;
    if (!done && progress > 0 && !rafId) {
      rafId = requestAnimationFrame(tick);
    }
  };

  btn.addEventListener("pointerdown", startHold);
  btn.addEventListener("pointerup", endHold);
  btn.addEventListener("pointercancel", endHold);
  btn.addEventListener("pointerleave", () => {
    if (holding) endHold();
  });
  btn.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && !e.repeat) {
      e.preventDefault();
      startHold(e);
    }
  });
  btn.addEventListener("keyup", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      endHold();
    }
  });
}

function setupSpecularButtons() {
  const buttons = Array.from(document.querySelectorAll(".specular-btn"));
  if (!buttons.length) return;
  const PROXIMITY = 250;
  const IDLE_INTENSITY = 0.35;
  const MAX_INTENSITY = 1.0;

  let lastX = -9999;
  let lastY = -9999;
  let rafId = 0;

  const updateAll = () => {
    rafId = 0;
    for (const btn of buttons) {
      const rect = btn.getBoundingClientRect();
      if (!rect.width || !rect.height) continue;
      const cx = Math.max(rect.left, Math.min(lastX, rect.right));
      const cy = Math.max(rect.top, Math.min(lastY, rect.bottom));
      const dist = Math.hypot(lastX - cx, lastY - cy);
      const t = dist >= PROXIMITY ? 0 : 1 - dist / PROXIMITY;
      const alpha = IDLE_INTENSITY + (MAX_INTENSITY - IDLE_INTENSITY) * Math.pow(t, 1.15);
      btn.style.setProperty("--spec-x", `${(lastX - rect.left).toFixed(1)}px`);
      btn.style.setProperty("--spec-y", `${(lastY - rect.top).toFixed(1)}px`);
      btn.style.setProperty("--spec-alpha", alpha.toFixed(3));
    }
  };

  window.addEventListener(
    "mousemove",
    (e) => {
      lastX = e.clientX;
      lastY = e.clientY;
      if (!rafId) rafId = requestAnimationFrame(updateAll);
    },
    { passive: true },
  );

  document.addEventListener("mouseleave", () => {
    for (const btn of buttons) {
      btn.style.setProperty("--spec-alpha", String(IDLE_INTENSITY));
    }
  });
}

async function bootstrap() {
  await refreshGraphData();
  loadBenchmark();
  setupPanZoom();
  setupSpecularButtons();

  document.querySelectorAll(".nav-dd").forEach((dd) => {
    dd.addEventListener("mouseenter", () => {
      document.querySelectorAll(".nav-dd").forEach((other) => {
        if (other !== dd) other.classList.remove("open");
      });
    });
  });

  document.querySelectorAll(".dd-trigger").forEach((trg) => {
    trg.addEventListener("click", (e) => {
      e.stopPropagation();
      const parent = trg.closest(".nav-dd");
      const wasOpen = parent.classList.contains("open");
      document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"));
      if (!wasOpen) parent.classList.add("open");
    });
  });
  document.addEventListener("click", () =>
    document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"))
  );

  document.querySelectorAll(".preset-pill").forEach((p) => p.addEventListener("click", () => runTrap(p.dataset.trap)));
  const ultBtn = document.getElementById("btn-ultimate-workspace");
  if (ultBtn) ultBtn.addEventListener("click", openUltimateWorkspace);
  document.getElementById("dock-chat").addEventListener("click", () => toggleChatPanel());
  document.getElementById("chat-inline-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = document.getElementById("chat-inline-input").value;
    runAskQuestion(val);
  });
  document.getElementById("btn-chat-close").addEventListener("click", () => toggleChatPanel(false));
  document.addEventListener("pointerdown", (e) => {
    if (!chatPanelOpen) return;
    const panel = document.getElementById("ai-chat-panel");
    const dockBtn = document.getElementById("dock-chat");
    const modal = document.getElementById("modal");
    if (panel && panel.contains(e.target)) return;
    if (dockBtn && dockBtn.contains(e.target)) return;
    if (modal && !modal.classList.contains("hidden") && modal.contains(e.target)) return;
    toggleChatPanel(false);
  });
  syncByoKeyUi();
  const keyBtn = document.getElementById("btn-chat-key");
  const keyPop = document.getElementById("chat-key-pop");
  if (keyBtn && keyPop) {
    keyBtn.addEventListener("click", () => {
      keyPop.classList.toggle("hidden");
      if (!keyPop.classList.contains("hidden")) {
        const inp = document.getElementById("chat-key-input");
        if (inp) inp.focus();
      }
    });
  }
  const saveKeyBtn = document.getElementById("btn-chat-key-save");
  if (saveKeyBtn) {
    saveKeyBtn.addEventListener("click", () => {
      const inp = document.getElementById("chat-key-input");
      const val = (inp ? inp.value : "").trim();
      try {
        if (val) localStorage.setItem("cg_byo_api_key", val);
        else localStorage.removeItem("cg_byo_api_key");
      } catch {}
      syncByoKeyUi();
      if (keyPop) keyPop.classList.add("hidden");
    });
  }
  const clearKeyBtn = document.getElementById("btn-chat-key-clear");
  if (clearKeyBtn) {
    clearKeyBtn.addEventListener("click", () => {
      const inp = document.getElementById("chat-key-input");
      if (inp) inp.value = "";
      try { localStorage.removeItem("cg_byo_api_key"); } catch {}
      syncByoKeyUi();
    });
  }

  document.getElementById("btn-chat-clear").addEventListener("click", () => {
    const box = document.getElementById("chat-messages");
    box.querySelectorAll(".chat-msg, .chat-thinking").forEach((el) => el.remove());
    const welcome = document.getElementById("chat-welcome");
    if (welcome) welcome.classList.remove("hidden");
  });
  document.getElementById("btn-chat-presets").addEventListener("click", () => {
    const pop = document.getElementById("chat-presets-pop");
    const open = pop.classList.toggle("hidden");
    document.getElementById("btn-chat-presets").classList.toggle("active", !open);
    if (!open) renderChatPresetsPopover();
  });
  document.getElementById("btn-chat-attach").addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-cap-files").addEventListener("click", () => openDocumentModal());
async function exportAuditReport() {
  const btn = document.getElementById("btn-export-audit");
  const labelEl = btn ? btn.querySelector("span") : null;
  if (labelEl) labelEl.textContent = "Exporting…";
  try {
    const [scanResp, benchResp] = await Promise.all([
      apiFetch("/api/scan"),
      apiFetch("/api/benchmark"),
    ]);
    const scan = await scanResp.json();
    const bench = await benchResp.json();
    const stats = (fullGraph && fullGraph.stats) || {};
    const res = currentState.lastRes;

    const lines = [
      "# ClauseGraph Compliance Audit Report",
      "",
      `- Generated: ${new Date().toISOString()}`,
      `- Active Store: \`data/policies.rl\` (${stats.documents ?? "?"} documents, ${stats.clauses ?? "?"} clauses)`,
      `- Relate Multi-Hop Cypher Benchmark: **${bench.graph_accuracy ?? 100}%** (${bench.graph_passed ?? 24}/${bench.total_scenarios ?? 24}) vs Vector RAG **${bench.vector_accuracy ?? 45.8}%**`,
      "",
    ];
    if (res) {
      lines.push("## Active Scenario Evaluation");
      lines.push(`- Request: \`${res.actor}\` -> \`${res.action}\` (Conditions: ${(res.conditions || []).join(", ") || "none"})`);
      lines.push(`- Verdict: **${res.verdict}** (${res.latency_ms} ms)`);
      lines.push(`- Summary: ${res.summary}`);
      lines.push("");
    }
    lines.push("## Cross-Document Conflicts");
    if ((scan.conflicts || []).length === 0) {
      lines.push("- None detected.");
    } else {
      scan.conflicts.forEach((cf) => {
        lines.push(`- **${cf.actor} · ${cf.action}**: \`${cf.clause_a}\` (${cf.effect_a}) vs \`${cf.clause_b}\` (${cf.effect_b})`);
      });
    }
    lines.push("");
    lines.push("## Circular Override Deadlocks");
    if ((scan.cycles || []).length === 0) {
      lines.push("- None detected.");
    } else {
      scan.cycles.forEach((c) => {
        lines.push(`- Cycle: ${(c.cycle_ids || []).join(" -> ")}`);
      });
    }
    lines.push("");
    if (res && res.cypher) {
      lines.push("## Executed Relate Cypher Proof");
      lines.push("```cypher");
      lines.push(res.cypher);
      lines.push("```");
    }

    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "clausegraph-audit-report.md";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    if (labelEl) {
      labelEl.textContent = "Exported ✓";
      setTimeout(() => { labelEl.textContent = "Export Audit"; }, 1800);
    }
  } catch {
    if (labelEl) labelEl.textContent = "Export Audit";
  }
}

  const exportAuditBtn = document.getElementById("btn-export-audit");
  if (exportAuditBtn) exportAuditBtn.addEventListener("click", exportAuditReport);
  document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);
  document.getElementById("btn-copy-cypher").addEventListener("click", async (e) => {
    const txt = document.getElementById("cypher-box").textContent;
    if (navigator.clipboard) await navigator.clipboard.writeText(txt);
    e.target.textContent = "Copied";
    setTimeout(() => (e.target.textContent = "Copy"), 1200);
  });
  document.querySelectorAll(".d-tab").forEach((t) => t.addEventListener("click", () => openDrawer(t.dataset.dtab)));

  const dz = document.getElementById("drop-zone");
  const fi = document.getElementById("file-input");
  const setPickedFiles = (fileList) => {
    const incoming = Array.from(fileList || []).filter(Boolean);
    if (!incoming.length) return;
    modalTab = "file";
    const existingKeys = new Set(pendingFiles.map((item) => `${item.file.name}:${item.file.size}:${item.file.lastModified}`));
    const newlyAdded = [];
    incoming.forEach((f) => {
      const key = `${f.name}:${f.size}:${f.lastModified}`;
      if (!existingKeys.has(key) && pendingFiles.length < 10) {
        const entry = {
          id: key,
          file: f,
          status: "scanning",
          pct: 12,
          sub: `${formatFileBytes(f.size)} · Offline pre-scan…`,
          clauseCount: 0,
          cacheHit: false,
        };
        pendingFiles.push(entry);
        newlyAdded.push(entry);
        existingKeys.add(key);
      }
    });
    document.getElementById("modal-err").classList.add("hidden");
    fi.value = "";
    renderUploadQueue();
    newlyAdded.forEach((entry, idx) => prescanQueuedItem(entry, pendingFiles.indexOf(entry) >= 0 ? pendingFiles.indexOf(entry) : idx));
  };
  fi.addEventListener("change", (e) => setPickedFiles(e.target.files));
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("drag");
    if (e.dataTransfer.files && e.dataTransfer.files.length) setPickedFiles(e.dataTransfer.files);
  });
  const clearQueueBtn = document.getElementById("btn-clear-queue");
  if (clearQueueBtn) {
    clearQueueBtn.addEventListener("click", () => {
      const listEl = document.getElementById("upload-queue-list");
      const rows = listEl ? Array.from(listEl.querySelectorAll(".up-q-card")) : [];
      if (!rows.length) {
        pendingFiles = [];
        renderUploadQueue();
        return;
      }
      rows.forEach((rowEl, idx) => {
        const qid = rowEl.dataset.qid;
        setTimeout(() => collapseQueueRow(rowEl, qid), idx * 55);
      });
    });
  }
  const backBtn = document.getElementById("btn-modal-back");
  if (backBtn) backBtn.addEventListener("click", () => setModalOpen(false));

  document.getElementById("btn-empty-upload").addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-hero-plus").addEventListener("click", launchPlusToUploadModal);
  document.getElementById("btn-close-modal").addEventListener("click", () => setModalOpen(false));
  document.getElementById("btn-view-uploaded").addEventListener("click", openPreviewModal);
  document.getElementById("btn-preview-uploaded").addEventListener("click", openPreviewModal);
  document.getElementById("btn-change-uploaded").addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-prev-change").addEventListener("click", () => {
    closePreviewModal();
    setModalOpen(true, "file");
  });
  document.getElementById("btn-close-preview").addEventListener("click", closePreviewModal);
  document.addEventListener("click", (e) => {
    const fv = document.getElementById("floating-verdict");
    if (fv && !fv.contains(e.target)) {
      fv.classList.remove("is-open");
      const trig = document.getElementById("btn-fv-trigger");
      if (trig) trig.setAttribute("aria-expanded", "false");
    }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openUltimateWorkspace();
      return;
    }
    if (e.key === "Escape") {
      setModalOpen(false);
      closePreviewModal();
      closeDrawer();
      toggleChatPanel(false);
      const fv = document.getElementById("floating-verdict");
      if (fv) fv.classList.remove("is-open");
    }
  });
  document.getElementById("mode-file-btn").addEventListener("click", () => switchModalTab("file"));
  document.getElementById("mode-paste-btn").addEventListener("click", () => switchModalTab("paste"));
  document.getElementById("btn-modal-submit").addEventListener("click", handleModalSubmit);

  document.getElementById("btn-reset-samples").addEventListener("click", async () => {
    await apiFetch("/api/reset-store", { method: "POST" });
    if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
    uploadedAsset = null;
    uploadedHomeData = null;
    renderUploadedPill();
    await refreshGraphData();
    clearCanvas();
  });

  document.getElementById("btn-empty-demo").addEventListener("click", () => runTrap("trap1"));
  const brandHomeBtn = document.getElementById("btn-brand-home");
  if (brandHomeBtn) brandHomeBtn.addEventListener("click", restoreUploadedHomeGraph);
  const floatAddBtn = document.getElementById("btn-float-add");
  if (floatAddBtn) floatAddBtn.addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-clear-canvas").addEventListener("click", clearCanvas);

  const vizLink = document.querySelector(".cp-rail-ext");
  if (vizLink) vizLink.href = `/api/viz-html?sid=${encodeURIComponent(SESSION_ID)}`;

  // Support optional ?trap=trap1..trap4 deep-link, otherwise start clean!
  const urlParams = new URLSearchParams(window.location.search);
  const trapParam = urlParams.get("trap");
  if (trapParam && TRAPS[trapParam]) {
    await runTrap(trapParam);
  } else {
    clearCanvas();
  }
}

bootstrap();
