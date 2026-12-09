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
  TRIGGER: "#71717a",
  OVERRIDES: "#b8933e",
  CONFLICTS_WITH: "#c94a4a",
  REQUIRES: "#71717a",
  TRIGGERED_BY: "#b8933e",
  UNLESS: "#a1a1aa",
  EXEMPTS: "#b8933e",
  CAUSE: "#b8933e",
  VERDICT_ALLOW: "#3d9e6f",
  VERDICT_DENY: "#c94a4a",
  VERDICT_CONFLICT: "#b8933e",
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

const NODE_ICONS = {
  trigger: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>`,
  clause: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
  condition: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.77 1 1.51 1H21a2 2 0 1 1 0 4h-.09c-.74 0-1.25.4-1.51 1z"/></svg>`,
  verdict: `<svg class="nc-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>`,
};

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function applyTransform() {
  document.getElementById("world").style.transform = `translate(${cam.x}px, ${cam.y}px) scale(${cam.scale})`;
}

function openDrawer(tabName) {
  if (tabName === "docs" && !document.getElementById("dtab-docs").innerHTML.trim()) {
    renderDocumentModalContent();
  }
  document.body.classList.add("modal-open");
  document.getElementById("drawer").classList.remove("hidden");
  document.querySelectorAll(".d-tab").forEach((t) => t.classList.toggle("active", t.dataset.dtab === tabName));
  document.querySelectorAll(".d-pane").forEach((p) => p.classList.toggle("active", p.id === `dtab-${tabName}`));
}

function closeDrawer() {
  document.getElementById("drawer").classList.add("hidden");
  document.body.classList.remove("modal-open");
}

function inspectClauseInDrawer(clause) {
  const box = document.getElementById("sidebar-evidence");
  box.innerHTML = `
    <div class="ev-card ${clause.effect === "DENY" ? "red" : "amber"}">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
        <strong>[${esc(clause.id)}] ${esc(clause.title)}</strong>
        <span class="mono-sm">${esc(clause.file_name)}:${esc(clause.line_ref)}</span>
      </div>
      <div style="margin-top:6px;color:#cbd5e1">"${esc(clause.text)}"</div>
      <div class="mono-sm" style="margin-top:8px">
        Effect: ${esc(clause.effect)} · Priority: ${clause.priority} · Section: ${esc(clause.section)}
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
    x: 40,
    y: 165,
    headerIcon: NODE_ICONS.trigger,
    headerTitle: "Scenario Request",
    badge: "INPUT",
    badgeClass: "nb-doc",
    rows: [
      { key: "Actor", type: "select", field: "actor", options: facets.actors, value: currentState.actor, outPort: "trig-out-actor", portColor: "p-green" },
      { key: "Action", type: "select", field: "action", options: facets.actions, value: currentState.action, outPort: "trig-out-action", portColor: "p-blue" },
    ],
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
  const startClauseX = 335;
  const colStepX = 285;

  let tier0BottomY = 165;
  sortedTiers.forEach((tier, colIdx) => {
    const list = byTier.get(tier);
    const totalH = list.length * 145;
    const baseY = Math.max(40, 210 - totalH / 2);
    if (tier === 0) tier0BottomY = baseY + list.length * 168;

    list.forEach((c, rowIdx) => {
      const bCls = c.effect === "DENY" ? "nb-deny" : c.effect === "ALLOW" ? "nb-allow" : "nb-req";
      const valCls = c.effect === "DENY" ? "v-red" : c.effect === "ALLOW" ? "v-green" : "v-amber";
      const isCausalClause = isBlocked && (winningIds.has(c.id) || overrideFromIds.has(c.id));
      const isPrimaryClause = winningIds.has(c.id) || ovSet.has(c.id) || rawClauses.length <= 4;

      const cardRows = [
        { key: "Rule", value: c.title.slice(0, 24) + (c.title.length > 24 ? "…" : ""), valClass: "", inPort: `in-${c.id}`, portColor: isCausalClause ? "p-amber" : "p-blue" },
        { key: "Source", value: `${c.file_name.replace(".md", "")}:${c.line_ref}`, valClass: "v-muted" },
        {
          key: "Effect",
          value: c.effect,
          valClass: valCls,
          outPort: `out-${c.id}`,
          portColor: isCausalClause ? "p-amber" : (c.effect === "DENY" ? "p-red" : c.effect === "ALLOW" ? "p-green" : "p-amber"),
        },
      ];

      if ((c.requires || []).length > 0) {
        const hasMissingReq = isBlocked && c.requires.some((req) => missingCondSet.has(req));
        cardRows.push({
          key: "Requires",
          value: c.requires.join(", "),
          valClass: hasMissingReq ? "v-amber" : "v-blue",
          outPort: `req-${c.id}`,
          portColor: hasMissingReq ? "p-amber" : "p-blue",
        });
      }
      if ((c.unless_conds || []).length > 0) {
        const hasMissingUnl = isBlocked && c.unless_conds.some((unl) => missingCondSet.has(unl));
        cardRows.push({
          key: "Unless",
          value: c.unless_conds.join(", "),
          valClass: hasMissingUnl ? "v-amber" : "v-purple",
          outPort: `unl-${c.id}`,
          portColor: hasMissingUnl ? "p-amber" : "p-purple",
        });
      }

      nodes.push({
        id: c.id,
        kind: "clause",
        cardTone: isCausalClause ? "tone-cause" : "",
        clause: c,
        x: startClauseX + colIdx * colStepX,
        y: baseY + rowIdx * 168,
        headerIcon: NODE_ICONS.clause,
        headerTitle: c.id,
        badge: c.effect,
        badgeClass: bCls,
        rows: cardRows,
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

  // Gather relevant conditions partitioned into max-5-card columns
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
  const relevantConds = Array.from(condSet);
  const condX = startClauseX + Math.max(1, sortedTiers.length) * colStepX + 10;
  const condCols = Math.max(1, Math.ceil(relevantConds.length / 5));

  relevantConds.forEach((cond, idx) => {
    const condCol = Math.floor(idx / 5);
    const condRow = idx % 5;
    const isOn = currentState.conditions.has(cond);
    const isMissingCause = isBlocked && missingCondSet.has(cond);
    const isTriggerCause = isBlocked && triggerCauseConds.has(cond);
    const isCausalCond = isMissingCause || isTriggerCause;
    const condNodeId = `cond-${cond}`;
    nodes.push({
      id: condNodeId,
      kind: "condition",
      compact: true,
      cardTone: isCausalCond ? "tone-cause" : "",
      x: condX + condCol * 235,
      y: 55 + condRow * 84,
      headerIcon: NODE_ICONS.condition,
      headerTitle: cond,
      badge: isMissingCause ? "MISSING" : isTriggerCause ? "TRIGGER" : "",
      badgeClass: isCausalCond ? "nb-cause" : "",
      rows: [
        {
          key: isOn ? "Active" : "Missing",
          keyStyle: isCausalCond ? "color:#d8b15a;font-weight:600" : "",
          type: "toggle",
          condName: cond,
          isOn,
          inPort: `cin-${cond}`,
          outPort: `cout-${cond}`,
          portColor: isCausalCond ? "p-amber" : (isOn ? "p-green" : "p-blue"),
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
        color: WIRE_COLORS.CAUSE,
        kind: "override",
        reason: `Missing ${cond} blocks permission → ${res.verdict}`,
      });
    }

    // Connect displayed clauses to condition toggle cards
    activeClauses.forEach((c) => {
      if ((c.requires || []).includes(cond)) {
        wires.push({
          from: `req-${c.id}`,
          to: `cin-${cond}`,
          fromNode: c.id,
          toNode: condNodeId,
          isPrimary: isMissingCause || winningIds.has(c.id),
          label: "REQUIRES",
          color: isMissingCause ? WIRE_COLORS.CAUSE : WIRE_COLORS.REQUIRES,
          kind: isMissingCause ? "override" : "normal",
          reason: `${c.id} requires ${cond}`,
        });
      }
      if ((c.unless_conds || []).includes(cond)) {
        wires.push({
          from: `unl-${c.id}`,
          to: `cin-${cond}`,
          fromNode: c.id,
          toNode: condNodeId,
          isPrimary: isMissingCause || winningIds.has(c.id),
          label: "UNLESS",
          color: isMissingCause ? WIRE_COLORS.CAUSE : WIRE_COLORS.UNLESS,
          kind: isMissingCause ? "override" : "normal",
          reason: `${c.id} is lifted if ${cond} holds`,
        });
      }
    });
  });

  // Final Outcome Verdict Card on far right (Column 4)
  const verdictX = condX + (relevantConds.length > 0 ? condCols * 245 : 10);
  const vCls = res.verdict === "ALLOWED" ? "nb-allow" : res.verdict === "DENIED" ? "nb-deny" : "nb-req";
  const vCol = res.verdict === "ALLOWED" ? "v-green" : res.verdict === "DENIED" ? "v-red" : "v-amber";
  const vTone = isDenied ? "tone-deny" : isConflict ? "tone-cause" : res.verdict === "ALLOWED" ? "tone-allow" : "";
  const vecTop = cmp && cmp.vector_baseline.top_hits && cmp.vector_baseline.top_hits[0];

  const verdictBadge = res.verdict === "AMBIGUOUS_CONFLICT" ? "CONFLICT" : res.verdict;
  const verdictRows = [
    { key: "Verdict", value: res.verdict, valClass: vCol, inPort: "in-verdict", portColor: isDenied ? "p-red" : isConflict ? "p-amber" : "p-green" },
    { key: "Latency", value: `${res.latency_ms} ms`, valClass: "v-muted" },
  ];
  if (hiddenClauseCount > 0) {
    verdictRows.push({
      key: "Scope",
      value: `+${hiddenClauseCount} more in Evidence`,
      valClass: "v-amber",
    });
  }
  if (cmp) {
    verdictRows.push({
      key: "Vector RAG",
      value: `${cmp.vector_baseline.naive_verdict}${vecTop ? ` (${vecTop.id})` : ""}`,
      valClass: cmp.agreement ? "v-green" : "v-red",
    });
  }

  nodes.push({
    id: "out-verdict",
    kind: "verdict",
    verdictCard: true,
    cardTone: vTone,
    x: verdictX,
    y: 165,
    headerIcon: NODE_ICONS.verdict,
    headerTitle: "Relate Graph Output",
    badge: verdictBadge,
    badgeClass: vCls,
    rows: verdictRows,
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
  document.querySelectorAll("#wires-svg .wire-path").forEach((path, idx) => {
    const w = graphWires[idx];
    if (w) path.setAttribute("class", wireClassFor(w));
  });
}

function renderNodesAndWires() {
  const layer = document.getElementById("nodes-layer");
  layer.innerHTML = "";
  hoveredNodeId = null;
  selectedNodeId = null;

  graphNodes.forEach((n) => {
    const card = document.createElement("div");
    card.className = `node-card ${n.compact ? "compact-card" : ""} ${n.verdictCard ? "verdict-card" : ""} ${n.clusterCard ? "cluster-card" : ""} ${n.cardTone || ""}`;
    card.dataset.nodeId = n.id;
    card.style.left = `${n.x}px`;
    card.style.top = `${n.y}px`;

    const badgeHtml = n.badge ? `<span class="nc-badge ${n.badgeClass || ""}">${esc(n.badge)}</span>` : "";
    let html = `<div class="nc-head">
      <span class="nc-head-left">${n.headerIcon || ""}<span class="nc-title">${esc(n.headerTitle)}</span></span>
      ${badgeHtml}
    </div><div class="nc-rows">`;

    n.rows.forEach((r) => {
      const inPort = r.inPort ? `<span class="port port-in ${r.portColor || ""}" data-port="${esc(r.inPort)}"></span>` : "";
      const outPort = r.outPort ? `<span class="port port-out ${r.portColor || ""}" data-port="${esc(r.outPort)}"></span>` : "";

      const keyStyleAttr = r.keyStyle ? ` style="${r.keyStyle}"` : "";
      if (r.type === "select") {
        const opts = r.options.map((o) => `<option value="${esc(o)}" ${o === r.value ? "selected" : ""}>${esc(o)}</option>`).join("");
        html += `<div class="nc-row">${inPort}<span class="nc-key"${keyStyleAttr}>${esc(r.key)}</span><select class="nc-select" data-field="${esc(r.field)}">${opts}</select>${outPort}</div>`;
      } else if (r.type === "toggle") {
        html += `<div class="nc-row">${inPort}<span class="nc-key"${keyStyleAttr}>${esc(r.key)}</span><span class="sw-pill ${r.isOn ? "on" : ""}" data-cond="${esc(r.condName)}"></span>${outPort}</div>`;
      } else {
        html += `<div class="nc-row">${inPort}<span class="nc-key"${keyStyleAttr}>${esc(r.key)}</span><span class="nc-val ${r.valClass || ""}">${esc(r.value)}</span>${outPort}</div>`;
      }
    });

    html += `</div>`;
    card.innerHTML = html;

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

      const onMove = (mv) => {
        n.x = origX + (mv.clientX - startX) / cam.scale;
        n.y = origY + (mv.clientY - startY) / cam.scale;
        card.style.left = `${n.x}px`;
        card.style.top = `${n.y}px`;
        drawWires();
      };
      const onUp = () => {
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

function getPortCenter(portName) {
  const el = document.querySelector(`[data-port="${CSS.escape(portName)}"]`);
  if (!el) return null;
  const worldRect = document.getElementById("world").getBoundingClientRect();
  const portRect = el.getBoundingClientRect();
  return {
    x: (portRect.left + portRect.width / 2 - worldRect.left) / cam.scale,
    y: (portRect.top + portRect.height / 2 - worldRect.top) / cam.scale,
  };
}

function drawWires() {
  const svg = document.getElementById("wires-svg");
  svg.innerHTML = "";
  const tip = document.getElementById("wire-tip");

  graphWires.forEach((w) => {
    const p1 = getPortCenter(w.from);
    const p2 = getPortCenter(w.to);
    if (!p1 || !p2) return;

    const dx = Math.max(55, Math.abs(p2.x - p1.x) * 0.45);
    const d = `M ${p1.x} ${p1.y} C ${p1.x + dx} ${p1.y}, ${p2.x - dx} ${p2.y}, ${p2.x} ${p2.y}`;

    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", d);
    path.setAttribute("stroke", w.color || "#60a5fa");
    path.setAttribute("class", wireClassFor(w));

    path.addEventListener("mouseenter", (e) => {
      tip.innerHTML = `<strong>${esc(w.label)}</strong><br><span style="color:#9ca3b5">${esc(w.reason || "")}</span>`;
      tip.style.left = `${e.clientX + 12}px`;
      tip.style.top = `${e.clientY + 12}px`;
      tip.classList.remove("hidden");
    });
    path.addEventListener("mousemove", (e) => {
      tip.style.left = `${e.clientX + 12}px`;
      tip.style.top = `${e.clientY + 12}px`;
    });
    path.addEventListener("mouseleave", () => tip.classList.add("hidden"));

    svg.appendChild(path);
  });
}

function fitGraph(animate = false) {
  if (graphNodes.length === 0) return;
  const vp = document.getElementById("canvas-viewport").getBoundingClientRect();
  const chatOpen = document.body.classList.contains("chat-open") && window.innerWidth > 820;
  const rightReserve = chatOpen ? 434 : 24;
  const usableW = Math.max(320, vp.width - rightReserve - 40);
  const verdictVisible = !document.getElementById("floating-verdict").classList.contains("hidden");
  const topReserve = verdictVisible ? 156 : 74;
  const usableH = Math.max(240, vp.height - topReserve - 28);

  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  graphNodes.forEach((n) => {
    minX = Math.min(minX, n.x);
    minY = Math.min(minY, n.y);
    maxX = Math.max(maxX, n.x + 250);
    maxY = Math.max(maxY, n.y + 175);
  });
  const gw = maxX - minX;
  const gh = maxY - minY;
  const scale = Math.min(1.0, Math.min(usableW / gw, usableH / gh));
  cam.scale = Math.max(0.38, scale);
  cam.x = 24 + (usableW - gw * cam.scale) / 2 - minX * cam.scale;
  cam.y = topReserve + Math.max(0, (usableH - gh * cam.scale) / 2) - minY * cam.scale;

  const world = document.getElementById("world");
  if (animate) {
    world.classList.add("is-fitting");
    setTimeout(() => world.classList.remove("is-fitting"), 380);
  }
  applyTransform();
}

function clearCanvas() {
  graphNodes = [];
  graphWires = [];
  document.getElementById("nodes-layer").innerHTML = "";
  document.getElementById("wires-svg").innerHTML = "";
  document.getElementById("floating-verdict").classList.add("hidden");
  document.getElementById("empty-canvas").classList.remove("hidden");
  document.getElementById("sidebar-evidence").innerHTML =
    `<span class="mono-sm">Run a check or upload a file to inspect evidence.</span>`;
  document.querySelectorAll(".preset-pill").forEach((p) => p.classList.remove("active"));
  document.getElementById("dd-scenario-label").textContent = "Scenarios";
}

function updateSidePanels(res, cmp = null) {
  document.getElementById("empty-canvas").classList.add("hidden");
  const fv = document.getElementById("floating-verdict");
  fv.classList.remove("hidden", "is-deny", "is-allow", "is-conflict");
  fv.classList.add(res.verdict === "ALLOWED" ? "is-allow" : res.verdict === "DENIED" ? "is-deny" : "is-conflict");
  const rgCol = res.verdict === "ALLOWED" ? "#63c795" : res.verdict === "DENIED" ? "#e06c75" : "#d8b15a";

  const statusMeta =
    res.verdict === "ALLOWED"
      ? {
          title: "Permitted · All Checks Passed",
          icon: `<svg class="fv-icon" viewBox="0 0 24 24" fill="none" stroke="#63c795" stroke-width="2.2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>`,
        }
      : res.verdict === "DENIED"
      ? {
          title: "Blocked · Action Denied",
          icon: `<svg class="fv-icon" viewBox="0 0 24 24" fill="none" stroke="#e06c75" stroke-width="2.2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`,
        }
      : {
          title: "Cross-Document Conflict",
          icon: `<svg class="fv-icon" viewBox="0 0 24 24" fill="none" stroke="#d8b15a" stroke-width="2.2"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>`,
        };

  let cmpLine = "";
  if (cmp) {
    const top = cmp.vector_baseline.top_hits && cmp.vector_baseline.top_hits[0];
    const vecCol = cmp.agreement ? "#63c795" : "#e06c75";
    cmpLine = `<div class="fv-cmp">
      <span>Vector RAG: <strong style="color:${vecCol}">${esc(cmp.vector_baseline.naive_verdict)}</strong> ${top ? `(${esc(top.id)})` : ""}</span>
      <span>Relate Graph: <strong style="color:${rgCol}">${esc(res.verdict)}</strong> · ${res.override_chain.length} hops</span>
    </div>`;
  }

  const rawSummary = String(res.summary || "");
  const shortSummary = rawSummary.length > 180 ? rawSummary.slice(0, 177) + "…" : rawSummary;
  const winChips = (res.winning_clauses || [])
    .slice(0, 4)
    .map((c) => `<span class="fv-chip is-rule">${esc(c.id)}</span>`)
    .join("");
  const missingChips = (res.missing_conditions || [])
    .slice(0, 3)
    .map((m) => `<span class="fv-chip is-warn">Missing: ${esc(m)}</span>`)
    .join("");
  const extraCount = Math.max(0, (res.active_clauses || []).length - 4);
  const extraChip = extraCount > 0 ? `<span class="fv-chip is-warn">+${extraCount} more clauses</span>` : "";
  const okChip =
    res.verdict === "ALLOWED" && !(res.missing_conditions || []).length
      ? `<span class="fv-chip is-ok">Safeguards satisfied</span>`
      : "";

  fv.innerHTML = `
    <div class="fv-top">
      <div class="fv-status">
        ${statusMeta.icon}
        <span class="fv-heading">${esc(statusMeta.title)}</span>
      </div>
      <span class="fv-ms">${res.latency_ms} ms</span>
      <button id="btn-verdict-quotes" class="fv-ev-btn" type="button">Evidence →</button>
    </div>
    <div class="fv-summary">${esc(shortSummary)}</div>
    <div class="fv-tags">
      <span class="fv-chip">${esc(res.actor)} → ${esc(res.action)}</span>
      ${winChips}${missingChips}${okChip}${extraChip}
    </div>
    ${cmpLine}
  `;
  const evBtn = document.getElementById("btn-verdict-quotes");
  if (evBtn) evBtn.addEventListener("click", () => openDrawer("inspect"));

  // Sync Edge Dock chat ring color with verdict while keeping clear "Chat" label
  const dockArc = document.getElementById("dock-chat-arc");
  if (dockArc) {
    dockArc.setAttribute("stroke", res.verdict === "ALLOWED" ? "#3d9e6f" : res.verdict === "DENIED" ? "#c94a4a" : "#b8933e");
    dockArc.setAttribute("stroke-dashoffset", res.verdict === "ALLOWED" ? "0" : "18");
  }

  // Sidebar evidence cards
  let evHtml = "";
  (res.override_chain || []).forEach((ov) => {
    evHtml += `<div class="ev-card amber">
      <strong>${esc(ov.from)} → ${esc(ov.to)}</strong>
      <div class="mono-sm">${esc(ov.from_ref)}</div>
      <div class="ev-quote">${esc(ov.reason)}</div>
    </div>`;
  });
  (res.winning_clauses || []).forEach((c) => {
    evHtml += `<div class="ev-card ${c.effect === "DENY" ? "red" : ""}">
      <strong>[${esc(c.id)}] ${esc(c.title)}</strong>
      <div class="mono-sm">${esc(c.file_name)}:${esc(c.line_ref)}</div>
      <div class="ev-quote">"${esc(c.text)}"</div>
    </div>`;
  });
  document.getElementById("sidebar-evidence").innerHTML = evHtml || `<span class="mono-sm">No matching clauses.</span>`;
  document.getElementById("cypher-box").textContent = res.cypher || "";
  document.getElementById("cypher-ms").textContent = `${res.latency_ms} ms`;

  const built = buildScenarioFlowGraph(res, cmp);
  graphNodes = built.nodes;
  graphWires = built.wires;
  fitGraph();
  renderNodesAndWires();
  requestAnimationFrame(drawWires);
}

async function evaluateCurrentState() {
  const resp = await fetch("/api/evaluate", {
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

  const resp = await fetch("/api/compare", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(trap),
  });
  const cmp = await resp.json();
  currentState.lastRes = cmp.graph_reasoning;
  currentState.lastCmp = cmp;
  updateSidePanels(cmp.graph_reasoning, cmp);
}

async function runAnalyzeAll() {
  const resp = await fetch("/api/scan");
  const data = await resp.json();

  let html = `<div class="audit-summary-row">
    <span class="nc-badge nb-req">${data.counts.conflicts} Cross-Doc Conflicts</span>
    <span class="nc-badge nb-deny">${data.counts.cycles} Override Cycle</span>
    <span class="nc-badge nb-doc">${data.counts.loopholes} Exemption Loopholes</span>
  </div><div class="cp-grid">`;

  data.cycles.forEach((cyc) => {
    html += `<button class="clash-btn-card" data-trace-actor="FullTimeEmployee" data-trace-action="UseExternalLLM" data-trace-conds="AnonymizedDataOnly,ZeroRetentionGateway">
      <div class="clash-top">
        <strong>Circular Override Loop</strong>
        <span class="dd-tag">Trace →</span>
      </div>
      <div class="mono-sm">${esc(cyc.cycle_ids.join(" → "))}</div>
    </button>`;
  });

  data.conflicts.forEach((c) => {
    const conds = [...(c.triggers_a || []), ...(c.triggers_b || [])].join(",");
    html += `<button class="clash-btn-card" data-trace-actor="${esc(c.actor)}" data-trace-action="${esc(c.action)}" data-trace-conds="${esc(conds)}">
      <div class="clash-top">
        <strong>${esc(c.actor)} · ${esc(c.action)}</strong>
        <span class="dd-tag">Trace →</span>
      </div>
      <div class="clash-vs">
        <div class="clash-side">
          <strong>${esc(c.clause_a)} · ${esc(c.effect_a)}</strong>
          ${esc(c.quote_a)}
        </div>
        <div class="clash-side">
          <strong>${esc(c.clause_b)} · ${esc(c.effect_b)}</strong>
          ${esc(c.quote_b)}
        </div>
      </div>
    </button>`;
  });

  data.loopholes.forEach((l) => {
    html += `<button class="clash-btn-card" data-trace-actor="${esc(l.actor)}" data-trace-action="${esc(l.action)}" data-trace-conds="EmergencyIncidentDeclared">
      <div class="clash-top">
        <strong>Exemption Loophole · ${esc(l.exempt_clause)}</strong>
        <span class="dd-tag">Trace →</span>
      </div>
      <div class="mono-sm">${esc(l.actor)} exempted from ${esc(l.base_clause)} (${esc((l.impacted_controls || []).join(", "))})</div>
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
  openDrawer("audit");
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
    { kind: "Verdict Check", text: "Can a contractor export EU customer PII with manager approval?" },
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
    .slice(0, 3)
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
  typingDiv.innerHTML = `<span class="solver-orb solver-orb-sm solver-orb-pulse" aria-hidden="true"></span><span>Thinking…</span>`;
  box.appendChild(typingDiv);
  box.scrollTop = box.scrollHeight;

  try {
    const resp = await fetch("/api/agent-ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        active_actor: currentState.actor || null,
        active_action: currentState.action || null,
        active_conditions: Array.from(currentState.conditions || []),
      }),
    });
    const data = await resp.json();
    typingDiv.remove();
    if (!resp.ok) throw new Error(data.detail || "Question failed");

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
  const showMeta = isRefused || hasVerdict || intent === "scan_conflicts" || intent === "blast_radius" || intent === "trace_override";

  let toneCls = "";
  let labelText = "Relate Graph";
  if (status === "REFUSED_OUT_OF_SCOPE") {
    labelText = "Out of Scope · Blocked";
  } else if (status === "NO_CLAUSE_FOUND") {
    labelText = "No Matching Clause";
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
    ? `<details class="proof-cypher-details"><summary>View Relate Cypher Proof</summary><pre>${esc(cypherText)}</pre></details>`
    : "";
  const suggestionsHtml = (data.suggestions || [])
    .map((s) => `<button class="qp-chip chat-suggest-btn" type="button" data-q="${esc(s)}">${esc(s)}</button>`)
    .join("");
  const missingList = (res && res.missing_conditions) || [];
  const whatIfBtn =
    missingList.length > 0
      ? `<button class="qp-chip chat-whatif" type="button" data-cond="${esc(missingList[0])}" style="align-self:flex-start;border-color:#635024;color:#ead089">
          + Enable ${esc(missingList[0])} &amp; re-check →
        </button>`
      : "";
  const latencyVal = (res && res.latency_ms != null) ? res.latency_ms : data.latency_ms;

  const botDiv = document.createElement("div");
  botDiv.className = "chat-msg";
  botDiv.innerHTML = `
    <div class="chat-bot-row">
      <span class="solver-orb solver-orb-sm" aria-hidden="true"></span>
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
        <div class="chat-bot-ans">${esc(data.answer || (res && res.summary) || "")}</div>
        ${chainStripHtml}
        ${proofCardsHtml}
        ${stepsHtml ? `<ul class="chat-steps">${stepsHtml}</ul>` : ""}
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

let pendingFile = null;
let modalTab = "file"; // "file" | "paste"
let uploadedAsset = null; // { name, meta, objectUrl, isImage, previewText }
const RING_CIRC = 2 * Math.PI * 102; // 640.88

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

function setModalOpen(isOpen, tab = "file") {
  const modal = document.getElementById("upload-modal");
  document.body.classList.toggle("modal-open", isOpen);
  modal.classList.toggle("hidden", !isOpen);
  modal.classList.remove("is-loading-screen");
  if (isOpen) {
    document.getElementById("modal-input-view").classList.remove("hidden");
    document.getElementById("modal-loading-view").classList.add("hidden");
    document.getElementById("modal-err").classList.add("hidden");
    switchModalTab(tab);
  }
}

function switchModalTab(tab) {
  modalTab = tab;
  document.getElementById("mode-file-btn").classList.toggle("active", tab === "file");
  document.getElementById("mode-paste-btn").classList.toggle("active", tab === "paste");
  document.getElementById("pane-file").classList.toggle("hidden", tab !== "file");
  document.getElementById("pane-paste").classList.toggle("hidden", tab !== "paste");
  document.getElementById("btn-modal-submit").classList.toggle("hidden", tab === "file");
  if (tab === "paste") {
    const area = document.getElementById("paste-text");
    if (!area.value.trim()) area.value = SAMPLE_PASTE_MD;
  }
}

function setProgressRing(pct, labelText) {
  const clamped = Math.max(0, Math.min(100, Math.round(pct)));
  const arc = document.getElementById("ring-arc");
  const pctEl = document.getElementById("ring-pct");
  const subTag = document.getElementById("orb-sub-tag");
  const doneEl = document.getElementById("done-circle");
  const svgEl = document.getElementById("progress-ring-svg");
  const readoutEl = document.querySelector(".orb-readout");
  const parseEl = document.getElementById("orb-stage-parse");
  const vecEl = document.getElementById("orb-stage-vec");

  arc.style.strokeDashoffset = RING_CIRC * (1 - clamped / 100);
  pctEl.textContent = `${clamped}%`;
  document.getElementById("loading-label").textContent = labelText;
  if (subTag) subTag.textContent = clamped < 40 ? "EXTRACTING" : clamped < 85 ? "INDEXING" : "FINALIZING";
  if (parseEl) parseEl.textContent = clamped < 40 ? "Scanning…" : "Extracted ✓";
  if (vecEl) vecEl.textContent = clamped < 50 ? "Pending" : clamped < 92 ? "Embedding…" : "384-dim ✓";

  if (clamped >= 100) {
    svgEl.classList.add("hidden");
    if (readoutEl) readoutEl.classList.add("hidden");
    doneEl.classList.remove("hidden");
  } else {
    svgEl.classList.remove("hidden");
    if (readoutEl) readoutEl.classList.remove("hidden");
    doneEl.classList.add("hidden");
  }
}

async function runUploadWithProgress(doRequestFn) {
  const modal = document.getElementById("upload-modal");
  modal.classList.add("is-loading-screen");
  document.getElementById("modal-input-view").classList.add("hidden");
  document.getElementById("modal-loading-view").classList.remove("hidden");
  setProgressRing(8, "Reading document clauses…");

  let pct = 12;
  const ticker = setInterval(() => {
    if (pct < 86) {
      pct += pct < 40 ? 7 : 4;
      const msg =
        pct < 35
          ? "Extracting actors, actions & overrides…"
          : pct < 65
          ? "Embedding 384-dim vectors…"
          : "Compiling Relate .rl graph & vector index…";
      setProgressRing(pct, msg);
    }
  }, 160);

  try {
    const data = await doRequestFn();
    clearInterval(ticker);
    setProgressRing(92, "Finalizing Relate store…");
    await new Promise((r) => setTimeout(r, 220));
    setProgressRing(100, "Compiled into data/policies.rl");
    await new Promise((r) => setTimeout(r, 650));

    setModalOpen(false);
    renderUploadedPill();
    await refreshGraphData();
    if (data.focus) {
      currentState.actor = data.focus.actor;
      currentState.action = data.focus.action;
      currentState.conditions = new Set(data.focus.conditions || []);
      await evaluateCurrentState();
    } else {
      await runAnalyzeAll();
    }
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
    if (!pendingFile) {
      const errEl = document.getElementById("modal-err");
      errEl.textContent = "Please choose or drop a .pdf, .md, .txt, or .json file first.";
      errEl.classList.remove("hidden");
      return;
    }
    const file = pendingFile;
    const isImage = /\.(png|jpe?g|webp)$/i.test(file.name);
    const isPdf = /\.pdf$/i.test(file.name);
    const localUrl = URL.createObjectURL(file);
    const localText = !isImage && !isPdf ? await file.text() : "";
    await runUploadWithProgress(async () => {
      const form = new FormData();
      form.append("file", file);
      form.append("include_samples", "true");
      const resp = await fetch("/api/upload-file", { method: "POST", body: form });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Upload failed");
      if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
      const savedName = data.file || file.name;
      uploadedAsset = {
        name: file.name,
        meta: `${data.clause_count || 1} rule${(data.clause_count || 1) === 1 ? "" : "s"} compiled`,
        isImage,
        isPdf,
        objectUrl: localUrl,
        serverUrl: `/api/uploaded-file/${encodeURIComponent(savedName)}`,
        previewText: localText || data.preview_text,
      };
      return data;
    });
    pendingFile = null;
    document.getElementById("chosen-file-name").textContent = "No file chosen";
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
      const resp = await fetch("/api/import-policy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, content }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Compilation failed");
      if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
      const savedName = data.file || filename;
      uploadedAsset = {
        name: filename,
        meta: `${data.clause_count || 1} rule${(data.clause_count || 1) === 1 ? "" : "s"} compiled`,
        isImage: false,
        isPdf: false,
        objectUrl: URL.createObjectURL(new Blob([content], { type: "text/plain" })),
        serverUrl: `/api/uploaded-file/${encodeURIComponent(savedName)}`,
        previewText: content,
      };
      return data;
    });
  }
}

async function loadBenchmark() {
  const resp = await fetch("/api/benchmark");
  const data = await resp.json();
  const rows = Object.entries(data.by_category)
    .map(([cat, s]) => `<tr><td>${esc(cat)}</td><td style="color:#a1a1aa">${s.vec}/${s.total} (${s.vec_pct}%)</td><td><strong>${s.graph}/${s.total} (${s.graph_pct}%)</strong></td></tr>`)
    .join("");
  document.getElementById("benchmark-box").innerHTML = `
    <div><strong>24-Scenario Benchmark:</strong> Vector RAG <strong style="color:#a1a1aa">${data.vector_accuracy}%</strong> vs Relate Graph <strong style="color:#ffffff">${data.graph_accuracy}%</strong></div>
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
  const bCls = c.effect === "DENY" ? "nb-deny" : c.effect === "ALLOW" ? "nb-allow" : "nb-req";

  return `<button class="${compact ? "dh-clause" : "doc-rule-card"}" type="button"
    data-actor="${esc(actorEdge ? actorEdge.target : fullGraph.facets.actors[0])}"
    data-action="${esc(actionEdge ? actionEdge.target : fullGraph.facets.actions[0])}"
    data-conds="${esc(conds)}">
    <div class="dh-clause-top">
      <span style="display:inline-flex;align-items:center;gap:6px">
        <strong>${esc(c.id)}</strong>
        <span class="nc-badge ${bCls}">${esc(c.effect)}</span>
      </span>
      <span class="mono-sm">${esc(c.line_ref)}</span>
    </div>
    ${compact ? "" : `<div style="margin-top:5px;font-weight:600;font-size:12px">${esc(c.title || c.id)}</div>`}
    <div class="${compact ? "dh-clause-quote" : "ev-quote"}" style="${compact ? "" : "margin-top:4px"}">${esc(c.text)}</div>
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
  const pills = docs
    .map((d) => `<button class="doc-chip ${d.id === doc.id ? "active" : ""}" type="button" data-modal-doc="${esc(d.id)}">${esc(d.file_name || d.id)}</button>`)
    .join("");

  box.innerHTML = `
    <div class="doc-modal-bar">${pills}</div>
    <div class="cp-card" style="margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
      <div>
        <strong style="font-family:var(--display);font-size:14px">${esc(doc.label)}</strong>
        <div class="mono-sm">${esc(doc.file_name)} · ${esc(doc.domain || "Policy")} · v${esc(doc.version || "1.0")}</div>
      </div>
      <span class="nc-badge nb-doc">${clauses.length} compiled rules</span>
    </div>
    <div class="cp-grid">${clauses.map((c) => buildDocClauseItem(c, false)).join("")}</div>
  `;

  box.querySelectorAll("[data-modal-doc]").forEach((b) => {
    b.addEventListener("click", () => renderDocumentModalContent(b.dataset.modalDoc));
  });
  bindClauseTraceButtons(box);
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
  const resp = await fetch("/api/graph");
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

function setupPanZoom() {
  const vp = document.getElementById("canvas-viewport");
  vp.addEventListener("mousedown", (e) => {
    if (e.target.closest(".node-card, .float-verdict, .float-controls, .float-legend")) return;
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
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.08 : 0.92;
    const rect = vp.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const nextScale = Math.min(1.6, Math.max(0.35, cam.scale * factor));
    cam.x = mx - ((mx - cam.x) / cam.scale) * nextScale;
    cam.y = my - ((my - cam.y) / cam.scale) * nextScale;
    cam.scale = nextScale;
    applyTransform();
  }, { passive: false });

  document.getElementById("btn-zoom-in").addEventListener("click", () => {
    cam.scale = Math.min(1.6, cam.scale * 1.15);
    applyTransform();
  });
  document.getElementById("btn-zoom-out").addEventListener("click", () => {
    cam.scale = Math.max(0.35, cam.scale * 0.85);
    applyTransform();
  });
  document.getElementById("btn-fit").addEventListener("click", () => fitGraph(true));
}

async function bootstrap() {
  await refreshGraphData();
  loadBenchmark();
  setupPanZoom();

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
  document.getElementById("btn-analyze").addEventListener("click", runAnalyzeAll);
  document.getElementById("btn-open-judge").addEventListener("click", () => {
    document.querySelectorAll(".nav-dd").forEach((d) => d.classList.remove("open"));
    openDrawer("judge");
  });
  document.getElementById("dock-chat").addEventListener("click", () => toggleChatPanel());
  document.getElementById("chat-inline-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const val = document.getElementById("chat-inline-input").value;
    runAskQuestion(val);
  });
  document.getElementById("btn-chat-close").addEventListener("click", () => toggleChatPanel(false));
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
  const setPickedFile = (file) => {
    if (!file) return;
    modalTab = "file";
    pendingFile = file;
    document.getElementById("chosen-file-name").textContent = file.name;
    document.getElementById("modal-err").classList.add("hidden");
    fi.value = "";
    handleModalSubmit();
  };
  fi.addEventListener("change", (e) => setPickedFile(e.target.files[0]));
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("drag");
    if (e.dataTransfer.files[0]) setPickedFile(e.dataTransfer.files[0]);
  });

  document.getElementById("btn-empty-upload").addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-hero-plus").addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-close-modal").addEventListener("click", () => setModalOpen(false));
  document.getElementById("btn-view-uploaded").addEventListener("click", openPreviewModal);
  document.getElementById("btn-preview-uploaded").addEventListener("click", openPreviewModal);
  document.getElementById("btn-change-uploaded").addEventListener("click", () => setModalOpen(true, "file"));
  document.getElementById("btn-prev-change").addEventListener("click", () => {
    closePreviewModal();
    setModalOpen(true, "file");
  });
  document.getElementById("btn-close-preview").addEventListener("click", closePreviewModal);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      setModalOpen(false);
      closePreviewModal();
      closeDrawer();
      toggleChatPanel(false);
    }
  });
  document.getElementById("mode-file-btn").addEventListener("click", () => switchModalTab("file"));
  document.getElementById("mode-paste-btn").addEventListener("click", () => switchModalTab("paste"));
  document.getElementById("btn-modal-submit").addEventListener("click", handleModalSubmit);
  document.getElementById("btn-modal-reset").addEventListener("click", async () => {
    pendingFile = null;
    document.getElementById("chosen-file-name").textContent = "No file chosen";
    document.getElementById("paste-text").value = "";
    await fetch("/api/reset-store", { method: "POST" });
    if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
    uploadedAsset = null;
    renderUploadedPill();
    await refreshGraphData();
    setModalOpen(false);
    clearCanvas();
  });

  document.getElementById("btn-reset-samples").addEventListener("click", async () => {
    await fetch("/api/reset-store", { method: "POST" });
    if (uploadedAsset && uploadedAsset.objectUrl) URL.revokeObjectURL(uploadedAsset.objectUrl);
    uploadedAsset = null;
    renderUploadedPill();
    await refreshGraphData();
    clearCanvas();
  });

  document.getElementById("btn-empty-demo").addEventListener("click", () => runTrap("trap1"));
  document.getElementById("btn-clear-canvas").addEventListener("click", clearCanvas);

  // Start clean with no pre-drawn graph until user takes an action!
  clearCanvas();
}

bootstrap();
