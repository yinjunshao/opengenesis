/* OpenGenesis debug canvas — PURE RENDERER (dual projection).
 *
 * No simulation logic lives in JavaScript. All ground truth originates from
 * the backend; this client only:
 *   1. connects to /ws and applies public-state deltas to a local copy
 *      (agents, world-objects, structures, projectiles — XYZ float triplets),
 *   2. renders meters -> pixels with a configurable scale (default 16 px/m),
 *      sub-pixel drawing allowed, NO grid snapping,
 *   3. dual projection: orthographic top-down (debug) OR isometric 2.5D with
 *      a vertical Z offset; depth-sorted draw order puts elevated structures
 *      and flying craft above the ground terrain,
 *   4. debug trajectory line overlays for projectiles/rockets,
 *   5. hover tooltips with public data only — private inventory never
 *      arrives over the wire, so it can never be rendered here.
 *
 * Vision occlusion is intentionally NOT implemented (future feature).
 */

(() => {
  "use strict";

  const WORLD_W = 800;   // meters — mirrors engine/spatial/world_map.py
  const WORLD_H = 600;

  const canvas = document.getElementById("world-canvas");
  const ctx = canvas.getContext("2d");
  const scaleSlider = document.getElementById("scale-slider");
  const scaleLabel = document.getElementById("scale-label");
  const projSlider = document.getElementById("proj-slider");
  const projLabel = document.getElementById("proj-label");
  const zclipSlider = document.getElementById("zclip-slider");
  const zclipLabel = document.getElementById("zclip-label");
  const alphaSlider = document.getElementById("alpha-slider");
  const alphaLabel = document.getElementById("alpha-label");
  const biomassTint = document.getElementById("biomass-tint");
  const hazardOverlay = document.getElementById("hazard-overlay");
  const groupOverlay = document.getElementById("group-overlay");
  const conflictOverlay = document.getElementById("conflict-overlay");
  const tradeOverlay = document.getElementById("trade-overlay");

  // ── save world (public) / load world (ADMIN-ONLY — admin.html) ──
  const saveWorldBtn = document.getElementById("save-world-btn");
  if (saveWorldBtn) {
    saveWorldBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/world/save", { method: "POST" });
        const data = await res.json();
        setStatus(data.ok ? `saved: ${data.save_id}` : `save failed: ${data.message}`);
      } catch (e) { console.error("[save]", e); }
    });
  }

  // ── human avatar injection (avatar subsystem) ──
  const avatarSpawnBtn = document.getElementById("avatar-spawn-btn");
  const avatarDespawnBtn = document.getElementById("avatar-despawn-btn");
  const avatarKey = document.getElementById("avatar-key");
  const avatarEndpoint = document.getElementById("avatar-endpoint");
  const avatarModel = document.getElementById("avatar-model");
  const avatarSeed = document.getElementById("avatar-seed");
  const avatars = new Set();   // human avatar agent ids (from the wire)
  if (avatarSpawnBtn) {
    avatarSpawnBtn.addEventListener("click", async () => {
      try {
        const key = (avatarKey && avatarKey.value.trim()) || "";
        const endpoint = (avatarEndpoint && avatarEndpoint.value.trim())
          || (key ? "https://openrouter.ai/api/v1" : "");
        const res = await fetch("/api/avatar/spawn", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            custom_api_endpoint: endpoint,
            custom_api_key: key,
            model_identifier: (avatarModel && avatarModel.value.trim()) || "",
            seed_traits_override: (avatarSeed && avatarSeed.value.trim()) || null,
            spawn_position: { x: camX, y: camY },   // spawn where you look
          }),
        });
        const data = await res.json();
        setStatus(data.ok
          ? `avatar spawned: ${data.avatar_agent_id} — camera locked on`
          : `avatar spawn rejected: ${data.detail || data.message}`);
        if (data.ok && data.avatar_agent_id) setFollow(data.avatar_agent_id);
      } catch (e) { console.error("[avatar]", e); }
    });
  }
  if (avatarDespawnBtn) {
    avatarDespawnBtn.addEventListener("click", async () => {
      const aid = [...avatars].pop();
      if (!aid) { setStatus("no avatar to despawn"); return; }
      try {
        const res = await fetch("/api/avatar/despawn", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ agent_id: aid }),
        });
        const data = await res.json();
        setStatus(data.ok ? data.message
          : `despawn rejected: ${data.detail || data.message}`);
      } catch (e) { console.error("[avatar]", e); }
    });
  }

  // ── camera system (Google-Maps-style pan/zoom + follow) ──
  // The canvas IS the viewport (sized to its wrap); the camera is a
  // world-space center projected to the middle of the canvas. Drag pans
  // 1:1, wheel zooms around the cursor, `followId` keeps the camera
  // locked onto an agent until unlocked. camX/camY ease toward their
  // targets each frame for smooth motion.
  const canvasWrap = document.getElementById("canvas-wrap");
  let camX = WORLD_W / 2, camY = WORLD_H / 2;
  let camTX = camX, camTY = camY;
  let followId = null;                 // agent id the camera tracks
  let sawAnyAgent = false;             // auto-center on first snapshot
  let vpMinX = 0, vpMinY = 0, vpMaxX = WORLD_W, vpMaxY = WORLD_H;
  const VP_MARGIN = 120;   // one chunk of slack around the viewport
  const fullWorldToggle = document.getElementById("full-world-toggle");
  const followBadge = document.getElementById("follow-badge");
  const followIdEl = document.getElementById("follow-id");
  const followUnlock = document.getElementById("follow-unlock");
  const agentSearch = document.getElementById("agent-search");
  const agentSearchBtn = document.getElementById("agent-search-btn");
  function updateViewportBounds() {
    const s = scale() || 16;
    const w = (canvas.width || 1) / s, h = (canvas.height || 1) / s;
    vpMinX = camX - w / 2 - VP_MARGIN; vpMaxX = camX + w / 2 + VP_MARGIN;
    vpMinY = camY - h / 2 - VP_MARGIN; vpMaxY = camY + h / 2 + VP_MARGIN;
  }
  function inViewport(x, y) {
    return x >= vpMinX && x <= vpMaxX && y >= vpMinY && y <= vpMaxY;
  }
  function pruneScene() {
    if (fullWorldToggle && fullWorldToggle.checked) return;  // debug: full
    updateViewportBounds();
    const drop = (m) => {
      for (const [id, e] of m) {
        const ex = e.x !== undefined ? e.x : (e.position && e.position.x);
        const ey = e.y !== undefined ? e.y : (e.position && e.position.y);
        if (ex === undefined || ey === undefined || !inViewport(ex, ey)) m.delete(id);
      }
    };
    drop(agents); drop(objects); drop(structures); drop(fauna);
    drop(nativeEntities); drop(researchRecords);
    hazards.forEach((h, id) => { if (!inViewport(h.x, h.y)) hazards.delete(id); });
  }
  // follow mode UI
  function setFollow(id) {
    followId = id || null;
    if (followBadge && followIdEl) {
      followBadge.classList.toggle("hidden", !followId);
      if (followId) followIdEl.textContent = followId;
    }
    if (followId) setStatus(`following ${followId} — drag or press Esc to unlock`);
  }
  function unlockFollow() { setFollow(null); }
  if (followUnlock) {
    followUnlock.addEventListener("click", (e) => { e.preventDefault(); unlockFollow(); });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && followId) unlockFollow();
    if (e.key === "Escape" && tooltipPinned) {
      tooltipPinned = false;
      tooltip.classList.add("hidden");
    }
  });
  // search by agent uuid / name → lock camera onto the match
  function locateAgent(query) {
    const q = (query || "").trim().toLowerCase();
    if (!q) return;
    let best = null;
    for (const [id, a] of agents) {
      if (id.toLowerCase() === q) { best = { id, a }; break; }
      if (id.toLowerCase().startsWith(q) || id.toLowerCase().includes(q)) {
        if (!best) best = { id, a };
      }
    }
    if (!best) { setStatus(`no agent matches "${query}"`); return; }
    camTX = best.a.x; camTY = best.a.y;
    setFollow(best.id);
    sendViewport();
  }
  if (agentSearchBtn) {
    agentSearchBtn.addEventListener("click", () => locateAgent(agentSearch.value));
    agentSearch.addEventListener("keydown", (e) => {
      if (e.key === "Enter") locateAgent(agentSearch.value);
    });
  }
  // drag to pan (1:1, like a map)
  let dragging = false, lastPX = 0, lastPY = 0;
  canvas.addEventListener("pointerdown", (e) => {
    dragging = true; lastPX = e.clientX; lastPY = e.clientY;
    try { canvas.setPointerCapture(e.pointerId); } catch (_e) { /* noop */ }
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const s = scale() || 16;
    camTX -= (e.clientX - lastPX) / s;
    camTY -= (e.clientY - lastPY) / s;
    lastPX = e.clientX; lastPY = e.clientY;
    if (followId) unlockFollow();   // manual pan releases the lock
    updateViewportBounds(); pruneScene(); sendViewport();
  });
  canvas.addEventListener("pointerup", () => { dragging = false; });
  canvas.addEventListener("pointerleave", () => { dragging = false; });
  // wheel zoom around the cursor (keeps the world point under the mouse fixed)
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const s = scale() || 16;
    const w = canvas.width / s, h = canvas.height / s;
    const mx = (e.clientX - rect.left) / (rect.width || 1);
    const my = (e.clientY - rect.top) / (rect.height || 1);
    const wx = camX + (mx - 0.5) * w, wy = camY + (my - 0.5) * h;
    const next = Math.min(64, Math.max(2, s * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
    scaleSlider.value = String(next);
    scaleLabel.textContent = `${next} px/m`;
    const s2 = scale();
    camTX = wx - (mx - 0.5) * (canvas.width / s2);
    camTY = wy - (my - 0.5) * (canvas.height / s2);
    camX = camTX; camY = camTY;    // snap for correct zoom fixpoint
    updateViewportBounds(); pruneScene(); sendViewport();
  }, { passive: false });
  // smooth follow: ease the camera toward its target each frame
  function cameraTick() {
    if (followId) {
      const a = agents.get(followId);
      if (!a || !a.alive) { unlockFollow(); }
      else { camTX = a.x; camTY = a.y; }
    }
    const k = 0.22;
    camX += (camTX - camX) * k;
    camY += (camTY - camY) * k;
    updateViewportBounds();
  }
  if (fullWorldToggle) {
    fullWorldToggle.addEventListener("change", () => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "subscribe", full: fullWorldToggle.checked }));
      }
      if (fullWorldToggle.checked) {
        vpMinX = -1e9; vpMinY = -1e9; vpMaxX = 1e9; vpMaxY = 1e9;  // no culling
      } else { updateViewportBounds(); sendViewport(); }
    });
  }

  // occlusion mitigation view state (frontend-only; sim semantics untouched)
  function zClipM() { return parseFloat(zclipSlider.value) || 0; }   // 0 = off
  function structAlpha() { return (parseInt(alphaSlider.value, 10) || 100) / 100; }
  const tickCounter = document.getElementById("tick-counter");
  const statusText = document.getElementById("status-text");
  const eventLog = document.getElementById("event-log");
  const eventOverlay = document.getElementById("event-overlay");
  const eventMarkers = new Map(); // div -> {wx, wy, age, global}
  const highlightFeed = document.getElementById("highlight-feed");
  const tooltip = document.getElementById("tooltip");

  // local client-side copy of PUBLIC world state
  const agents = new Map();    // id -> {x,y,z,equipment,intent,vitals,alive}
  const objects = new Map();    // uid -> {x, y, z, visual_descriptor}
  const structures = new Map(); // uid -> {x,y,z,kind,height_m,floors,lean,risk,features,desc}
  const projectiles = new Map();// uid -> {craft, kind, state, traj:[{x,y,z}]}
  const terrainChunks = new Map(); // "cx_cy" -> {cx, cy, grid} (8x8 heights)
  const nativeEntities = new Map(); // uid -> {category, kind, position, size, label}
  const researchRecords = new Map(); // uid -> {x,y,z,title,summary,researcher,tick_completed}
  const fauna = new Map();       // fauna_id -> {species, x, y, z, state, count}
  const hazards = new Map();     // hazard_id -> {kind, x, y, radius, remaining}
  const groups = new Map();      // group_id -> {bounds, cohesion, tension}
  const conflicts = new Map();   // conflict_id -> {attacker, defender, status}
  const trades = new Map();      // proposal_id -> {proposer, target, status}
  const landmarks = [];         // {name, type, x, y, z, radius}
  let tick = 0;

  // ── e2e test mode (?e2e=1): expose live state + message hook for the
  //    canvas_e2e_test.js debug module. No-op in normal operation.
  const E2E_MODE = new URLSearchParams(location.search).get("e2e") === "1";
  if (E2E_MODE) {
    window.__e2e_ctx = {
      agents, objects, structures, projectiles, terrainChunks,
      nativeEntities, fauna, landmarks,
      msgs: [], draws: 0, connected: false, onMessage: null,
    };
  }
  function e2eNotify(msg) {
    if (E2E_MODE && window.__e2e_ctx) {
      window.__e2e_ctx.msgs.push(msg);
      if (window.__e2e_ctx.onMessage) {
        try { window.__e2e_ctx.onMessage(msg); }
        catch (e) { console.error("[e2e] onMessage error", e); }
      }
    }
  }
  let ws = null;
  let reconnectTimer = null;

  // ---------------------------------------------------------------- ws client
  function wsUrl() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    return `${proto}://${location.host}/ws`;
  }

  function connect() {
    ws = new WebSocket(wsUrl());
    ws.onopen = () => {
      setStatus("connected");
      if (E2E_MODE && window.__e2e_ctx) window.__e2e_ctx.connected = true;
      // always-on world: authenticate the session so owned avatars resume
      // LLM inference (they suspend while the owner is offline)
      const token = localStorage.getItem("og_session_token");
      if (token) {
        try { ws.send(JSON.stringify({ type: "auth", token })); } catch (e) { /* noop */ }
      }
      sendViewport();
    };
    ws.onclose = () => {
      setStatus("disconnected — retrying");
      if (!reconnectTimer) {
        reconnectTimer = setTimeout(() => { reconnectTimer = null; connect(); }, 1500);
      }
    };
    ws.onerror = () => ws.close();
    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      handleMessage(msg);
    };
  }

  function handleMessage(msg) {
    if (msg.tick !== undefined) { tick = msg.tick; tickCounter.textContent = tick; }
    switch (msg.type) {
      case "snapshot": applySnapshot(msg); break;
      case "tick": applyTick(msg); break;
      case "status": applyStatus(msg); break;
      case "terrain": applyTerrain(msg); break;
      case "research": applyResearch(msg); break;
      case "error": logEvent(`⚠ ${msg.message}`); break;
    }
  }

  // spatial research records (chunk-bound): markers stored in the scene
  // graph like fauna/objects — culled by the viewport in pruneScene()
  function applyResearch(msg) {
    (msg.records || []).forEach((r) => researchRecords.set(r.uid, {
      x: r.x, y: r.y, z: r.z || 0,
      title: r.title || "untitled record",
      summary: r.short_summary || "",
      researcher: r.researcher_agent_id || "",
      tick_completed: r.tick_completed || 0,
    }));
  }

  // ------------------------------------------------------------ state apply
  function applySnapshot(msg) {
    landmarks.length = 0;
    (msg.landmarks || []).forEach((lm) => landmarks.push(lm));
    agents.clear();
    (msg.agents || []).forEach((a) => agents.set(a.agent_id, {
      x: a.position.x, y: a.position.y, z: a.position.z || 0,
      equipment: a.visible_equipment || {}, intent: a.movement_intent || null,
      carried: a.visible_carried || {},
      vitals: a.vitals || null, alive: a.alive !== false }));
    // first connect: frame the world's agents so the user actually SEES them
    if (!sawAnyAgent && msg.agents && msg.agents.length) {
      sawAnyAgent = true;
      let ax = 0, ay = 0, n = 0;
      agents.forEach((a) => { ax += a.x; ay += a.y; n++; });
      if (n) { camX = camTX = ax / n; camY = camTY = ay / n; }
      sendViewport();
    }
    objects.clear();
    (msg.objects || []).forEach((o) => objects.set(o.uid, {
      x: o.position.x, y: o.position.y, z: o.position.z || 0,
      visual_descriptor: o.visual_descriptor }));
    structures.clear();
    (msg.structures || []).forEach((s) => structures.set(s.uid, {
      x: s.position.x, y: s.position.y, z: s.position.z || 0,
      kind: s.kind, height_m: s.height_m || 1, floors: s.floors || 1,
      display_name: s.display_name, width_m: s.width_m, depth_m: s.depth_m,
      lean: s.lean_angle_deg || 0, risk: s.risk_score || 0,
      features: s.features || [], desc: s.exterior_nl_descriptor }));
    projectiles.clear();
    (msg.projectiles || []).forEach((p) => projectiles.set(p.uid, {
      craft: !!p.craft, kind: p.kind, state: p.state,
      traj: [{ x: p.position.x, y: p.position.y, z: p.position.z || 0 }] }));
    terrainChunks.clear();
    (msg.terrain_chunks || []).forEach((c) =>
      terrainChunks.set(`${c.cx}_${c.cy}`, c));
    nativeEntities.clear();
    (msg.native_entities || []).forEach((n) =>
      nativeEntities.set(n.uid, n));
    fauna.clear();
    (msg.fauna || []).forEach((sp) => (sp.individuals || []).forEach((f) =>
      fauna.set(f.fauna_id, { species: sp.species, x: f.x, y: f.y, z: 0,
                              state: f.state, count: sp.count })));
    (msg.hazards || []).forEach((h) => hazards.set(h.hazard_id, {
      kind: h.kind, x: h.center.x, y: h.center.y,
      radius: h.radius_m, remaining: h.remaining_ticks }));
    groups.clear();
    (msg.groups || []).forEach((g) => groups.set(g.group_id, g));
    conflicts.clear();
    (msg.conflicts || []).forEach((c) => conflicts.set(c.conflict_id, c));
    trades.clear();
    (msg.trades || []).forEach((t) => trades.set(t.proposal_id, t));
    avatars.clear();
    (msg.avatars || []).forEach((a) => avatars.add(a));
    resizeCanvas();
    pruneScene();
    applyStatus(msg);
    e2eNotify(msg);
  }

  function applyTerrain(msg) {
    // response to our viewport request: merge chunks + native entities
    (msg.chunks || []).forEach((c) => terrainChunks.set(`${c.cx}_${c.cy}`, c));
    (msg.native_entities || []).forEach((n) =>
      nativeEntities.set(n.uid, n));
    (msg.research_records || []).forEach((r) =>
      researchRecords.set(r.uid, {
        x: r.x, y: r.y, z: r.z || 0,
        title: r.title || "untitled record",
        summary: r.short_summary || "",
        researcher: r.researcher_agent_id || "",
        tick_completed: r.tick_completed || 0,
      }));
  }

  function applyTick(msg) {
    (msg.agents || []).forEach((a) => agents.set(a.agent_id, {
      x: a.position.x, y: a.position.y, z: a.position.z || 0,
      equipment: a.visible_equipment || {}, intent: a.movement_intent || null,
      carried: a.visible_carried || {},
      vitals: a.vitals || null, alive: a.alive !== false }));
    (msg.objects || []).forEach((o) => {
      if (o.action === "remove") objects.delete(o.uid);
      else objects.set(o.uid, { x: o.position.x, y: o.position.y,
                                z: o.position.z || 0,
                                visual_descriptor: o.visual_descriptor });
    });
    (msg.structures || []).forEach((s) => {
      if (s.action === "remove") structures.delete(s.uid);
      else structures.set(s.uid, {
        x: s.position.x, y: s.position.y, z: s.position.z || 0,
        kind: s.kind, height_m: s.height_m || 1, floors: s.floors || 1,
        display_name: s.display_name, width_m: s.width_m, depth_m: s.depth_m,
        lean: s.lean_angle_deg || 0, risk: s.risk_score || 0,
        features: s.features || [], desc: s.exterior_nl_descriptor });
    });
    (msg.projectiles || []).forEach((p) => {
      if (p.action === "remove") { projectiles.delete(p.uid); return; }
      const cur = projectiles.get(p.uid) ||
        { craft: !!p.craft, kind: p.kind, state: p.state, traj: [] };
      cur.kind = p.kind; cur.craft = !!p.craft; cur.state = p.state;
      cur.traj.push({ x: p.position.x, y: p.position.y, z: p.position.z || 0 });
      if (cur.traj.length > 250) cur.traj.shift();
      projectiles.set(p.uid, cur);
    });
    (msg.terrain_chunks || []).forEach((c) =>
      terrainChunks.set(`${c.cx}_${c.cy}`, c));
    (msg.native_entities || []).forEach((n) => {
      if (n.action === "remove") nativeEntities.delete(n.uid);
      else nativeEntities.set(n.uid, n);
    });
    (msg.fauna || []).forEach((sp) => (sp.individuals || []).forEach((f) =>
      fauna.set(f.fauna_id, { species: sp.species, x: f.x, y: f.y, z: 0,
                              state: f.state, count: sp.count })));
    (msg.hazards || []).forEach((h) => hazards.set(h.hazard_id, {
      kind: h.kind, x: h.center.x, y: h.center.y,
      radius: h.radius_m, remaining: h.remaining_ticks }));
    (msg.groups || []).forEach((g) => groups.set(g.group_id, g));
    (msg.conflicts || []).forEach((c) => conflicts.set(c.conflict_id, c));
    (msg.trades || []).forEach((t) => trades.set(t.proposal_id, t));
    avatars.clear();
    (msg.avatars || []).forEach((a) => avatars.add(a));
    (msg.events || []).forEach(renderEvent);
    pruneScene();   // drop entities that left the subscribed chunks
    e2eNotify(msg);
  }

  function applyStatus(msg) {
    setStatus(msg.status + (msg.message ? ` — ${msg.message}` : ""));
    const running = msg.status === "running";
    btnStart.disabled = running;
    btnStop.disabled = !running;
  }

  function setStatus(text) { statusText.textContent = text; }

  // ----------------------------------------------------------------- events
  function renderEvent(ev) {
    if (ev.event_type === "highlight") {
      const hl = ev.payload || {};
      const li = document.createElement("li");
      li.innerHTML = `<b>${esc(hl.title || "highlight")}</b> ` +
                     `<span class="blurb">${esc(hl.short_blurb || "")}</span>` +
                     ` <em>tick ${ev.tick}</em>`;
      highlightFeed.prepend(li);
      while (highlightFeed.children.length > 60) highlightFeed.lastChild.remove();
      return;
    }
    let text;
    if (ev.event_type === "research") {
      const p = ev.payload || {};
      text = `[t${ev.tick}] 🔬 ${p.category}: ${p.title} — ${p.summary}`;
    } else if (ev.event_type === "flight") {
      const p = ev.payload || {};
      text = `[t${ev.tick}] 🚀 ${p.object_type} ${p.state}: ` +
             JSON.stringify(p.summary || {});
    } else {
      const narrative = (ev.payload && ev.payload.narrative) || ev.event_type;
      text = `[t${ev.tick}] ${ev.event_type}: ${narrative}`;
    }
    logEvent(text);
    spawnEventMarker(ev);
  }

  function logEvent(text) {
    const li = document.createElement("li");
    li.textContent = text;
    eventLog.prepend(li);
    while (eventLog.children.length > 200) eventLog.lastChild.remove();
  }

  // viewport-local floating event markers: events with a spatial position
  // (or tagged global) spawn a small fading pop-up over the map at their
  // world coordinate. Off-viewport markers are hidden each frame; global
  // weather/disaster events hover near the top-centre of the view.
  function spawnEventMarker(ev) {
    const p = ev.payload || {};
    const isGlobal = p.is_global === true;
    const hasPos = typeof p.pos_x === "number";
    if (!isGlobal && !hasPos) return;   // pure backend/debug events: log only
    const div = document.createElement("div");
    div.className = "event-marker" + (isGlobal ? " global" : "");
    div.textContent = String(p.narrative || ev.event_type || "event").slice(0, 70);
    eventOverlay.appendChild(div);
    eventMarkers.set(div, {
      wx: hasPos ? p.pos_x : null,
      wy: hasPos ? p.pos_y : null,
      age: 0,
      global: isGlobal,
    });
    while (eventMarkers.size > 40) {   // hard cap: oldest markers drop first
      const oldest = eventMarkers.keys().next().value;
      oldest.remove();
      eventMarkers.delete(oldest);
    }
  }

  function tickEventMarkers() {
    eventMarkers.forEach((m, div) => {
      m.age += 1;
      if (m.age >= 30) { div.remove(); eventMarkers.delete(div); return; }
      let px, py;
      if (m.global) {
        const c = proj(camX, camY, 0);
        px = c.px; py = Math.max(28, c.py - 130);
      } else {
        if (!inViewport(m.wx, m.wy)) { div.style.display = "none"; return; }
        div.style.display = "";
        const c = proj(m.wx, m.wy, 0);
        px = c.px; py = c.py;
      }
      div.style.left = `${px}px`;
      div.style.top = `${py}px`;
      div.style.opacity = Math.max(0, 1 - m.age / 30);
    });
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // ------------------------------------------------------------ projection
  function scale() { return parseFloat(scaleSlider.value) || 16; }
  function iso() { return (parseFloat(projSlider.value) || 0) >= 0.5; }

  // height → colour ramp for terrain tiles (meters)
  function terrainColor(z) {
    if (z < 2) return "#2f5d8a";        // deep water
    if (z < 6) return "#7fa08a";        // lowland / beach
    if (z < 12) return "#5c8a4e";       // green low hills
    if (z < 20) return "#9c8a5a";       // tan midlands
    if (z < 30) return "#8a6f4d";       // brown highlands
    return "#7d7d85";                    // grey rock
  }

  // surface-material tint overlays (diverse terrain visualisation)
  function surfaceTint(mat) {
    switch (mat) {
      case "deep_water": return "rgba(20,60,140,0.45)";
      case "shallow_water": return "rgba(60,120,200,0.4)";
      case "sand": return "rgba(230,215,160,0.55)";
      case "mud": return "rgba(110,80,50,0.45)";
      case "quicksand": return "rgba(150,120,70,0.55)";
      case "bog": return "rgba(50,90,60,0.5)";
      case "rock": return "rgba(120,120,128,0.4)";
      default: return null;  // dry_soil — keep height colour
    }
  }

  // agent sprite tint by vital deviation (dual-sided homeostat visual cue):
  // pale yellow = hungry, blue-pale = dehydrated, reddish = over-satiated;
  // faint green overlay = infected (world-persistent disease).
  function vitalTint(v, base) {
    if (!v) return base;
    const h = v.hunger, t = v.thirst;
    if ((v.infections || []).length > 0) return "rgba(120,190,110,0.95)";
    if (h >= 85) return "rgba(210,90,80,0.95)";      // over-satiated red
    if (h >= 75) return "rgba(230,220,120,0.95)";    // hungry pale yellow
    if (t >= 75) return "rgba(150,190,230,0.95)";    // dehydrated blue-pale
    if (h <= 25 || t <= 25) return "rgba(200,200,180,0.95)";  // depleted
    return base;
  }

  // world (x,y,z meters) -> canvas px (camera centered in the viewport)
  function proj(x, y, z) {
    const s = scale();
    const wx = x - camX, wy = y - camY;   // camera-centered viewport
    const ox = canvas.width / 2, oy = canvas.height / 2;
    if (iso()) {
      const px = (wx - wy) * 0.866 * s + ox;
      const py = (wx + wy) * 0.5 * s - (z || 0) * 0.35 * s + oy;  // Z vertical
      return { px, py };
    }
    return { px: wx * s + ox, py: wy * s + oy };
  }

  // depth key for painters algorithm (iso: screen-diagonal-ish ordering)
  function depthKey(x, y, z) {
    return iso() ? (x + y) * 0.5 + (z || 0) * 0.35 : y;
  }

  function resizeCanvas() {
    // the canvas IS the viewport — sized to its wrap, not the whole world
    const w = canvasWrap ? canvasWrap.clientWidth : (window.innerWidth || 800);
    const h = canvasWrap ? canvasWrap.clientHeight : (window.innerHeight || 600);
    canvas.width = Math.max(320, w);
    canvas.height = Math.max(240, h);
  }

  // ----------------------------------------------------------------- render
  function draw() {
    resizeCanvas();
    const s = scale();
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    ctx.save();

    // 1. TERRAIN PASS (runs FIRST — height-colour coded tiles from received
    // chunks; works in both top-down and isometric projection). Only
    // agent-adjacent chunks are on the wire; lazy generation stays backend-side.
    terrainChunks.forEach((ch) => {
      const grid = ch.grid;
      const step = 64 / (grid.length - 1);  // m per cell — full 64 m coverage,
      // mirrors the backend (SAMPLES samples span the whole chunk) so
      // neighbouring chunks tile seamlessly with no emptiness strips
      const ox = ch.cx * 64, oy = ch.cy * 64;
      const surfs = ch.surfaces;  // per-cell surface metadata (optional)
      for (let i = 0; i < grid.length - 1; i++) {
        for (let j = 0; j < grid[i].length - 1; j++) {
          const z00 = grid[i][j], z10 = grid[i + 1][j];
          const z01 = grid[i][j + 1], z11 = grid[i + 1][j + 1];
          const zc = (z00 + z10 + z01 + z11) / 4;
          ctx.fillStyle = terrainColor(zc);
          const wx0 = ox + i * step, wy0 = oy + j * step;
          const wx1 = wx0 + step, wy1 = wy0 + step;
          const p00 = proj(wx0, wy0, z00), p10 = proj(wx1, wy0, z10);
          const p01 = proj(wx0, wy1, z01), p11 = proj(wx1, wy1, z11);
          ctx.beginPath();
          ctx.moveTo(p00.px, p00.py);
          ctx.lineTo(p10.px, p10.py);
          ctx.lineTo(p11.px, p11.py);
          ctx.lineTo(p01.px, p01.py);
          ctx.closePath();
          ctx.fill();
          // surface-material tint overlay (diverse terrain visualisation)
          if (surfs) {
            const mat = surfs[i] && surfs[i][j] ? surfs[i][j].material : null;
            if (mat) {
              const tint = surfaceTint(mat);
              if (tint) {
                ctx.fillStyle = tint;
                ctx.fill();
              }
            }
          }
          ctx.strokeStyle = "rgba(0,0,0,0.06)";
          ctx.lineWidth = 0.5;
          ctx.stroke();
        }
      }
      // biomass overlay: optional per-chunk wild-plant tint (flat quad,
      // no per-pixel work) — green = growth, brown-red = depleted
      if (biomassTint && biomassTint.checked && typeof ch.biomass === "number") {
        const x0 = ch.cx * 64, y0 = ch.cy * 64;
        const p00 = proj(x0, y0, 0), p10 = proj(x0 + 64, y0, 0);
        const p01 = proj(x0, y0 + 64, 0), p11 = proj(x0 + 64, y0 + 64, 0);
        const b = ch.biomass;
        ctx.fillStyle = b <= 2 ? "rgba(170,70,40,0.28)"
          : `rgba(60,165,70,${0.18 * Math.min(1, b / 50)})`;
        ctx.beginPath();
        ctx.moveTo(p00.x, p00.y); ctx.lineTo(p10.x, p10.y);
        ctx.lineTo(p11.x, p11.y); ctx.lineTo(p01.x, p01.y);
        ctx.closePath(); ctx.fill();
      }
    });

    // 1b. PLACEHOLDER pass: viewport chunks not yet received from the backend
    // render as semi-transparent hatched tiles — no solid-grey empty void.
    const vpMinCX = Math.floor(0 / 64), vpMaxCX = Math.ceil(WORLD_W / 64);
    const vpMinCY = Math.floor(0 / 64), vpMaxCY = Math.ceil(WORLD_H / 64);
    for (let cx = vpMinCX; cx <= vpMaxCX; cx++) {
      for (let cy = vpMinCY; cy <= vpMaxCY; cy++) {
        if (terrainChunks.has(`${cx}_${cy}`)) continue;
        const p0 = proj(cx * 64, cy * 64, 0);
        const p1 = proj(cx * 64 + 64, cy * 64, 0);
        const p2 = proj(cx * 64 + 64, cy * 64 + 64, 0);
        const p3 = proj(cx * 64, cy * 64 + 64, 0);
        ctx.beginPath();
        ctx.moveTo(p0.px, p0.py); ctx.lineTo(p1.px, p1.py);
        ctx.lineTo(p2.px, p2.py); ctx.lineTo(p3.px, p3.py);
        ctx.closePath();
        ctx.fillStyle = "rgba(180,185,195,0.35)";
        ctx.fill();
        // hatch pattern
        ctx.strokeStyle = "rgba(140,145,155,0.5)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let hx = cx * 64 + 6; hx < cx * 64 + 64; hx += 12) {
          const a = proj(hx, cy * 64, 0), b = proj(hx, cy * 64 + 64, 0);
          ctx.moveTo(a.px, a.py); ctx.lineTo(b.px, b.py);
        }
        ctx.stroke();
      }
    }

    // 1c. NATIVE ENTITY sprites (vegetation / deposits / wildlife herds)
    nativeEntities.forEach((n) => {
      if (zClipM() > 0 && (n.position.z || 0) > zClipM()) return;
      const p = proj(n.position.x, n.position.y, n.position.z || 0);
      if (n.category === "vegetation") {
        ctx.fillStyle = "#3e7d3a";
        for (let k = 0; k < 3; k++) {
          ctx.beginPath();
          ctx.arc(p.px + k * 3 - 3, p.py - 2 + (k % 2) * 2, 2.2, 0, Math.PI * 2);
          ctx.fill();
        }
      } else if (n.category === "deposit") {
        ctx.fillStyle = "#8b8b93";
        ctx.beginPath();
        ctx.moveTo(p.px, p.py - 4); ctx.lineTo(p.px + 4, p.py);
        ctx.lineTo(p.px, p.py + 4); ctx.lineTo(p.px - 4, p.py);
        ctx.closePath(); ctx.fill();
        ctx.strokeStyle = "#555"; ctx.lineWidth = 0.6; ctx.stroke();
      } else {  // herd
        ctx.fillStyle = n.kind.includes("wolf") ? "#5d5d68" : "#9a6b3f";
        for (let k = 0; k < Math.min(4, Math.ceil((n.size || 2) / 2)); k++) {
          ctx.beginPath();
          ctx.arc(p.px + k * 4 - 6, p.py - 1 + (k % 2) * 3, 2, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    });

    // 1d. RESEARCH RECORD markers (spatial, chunk-bound): a small floating
    // scroll icon — hovers above terrain, culled with the chunk like fauna
    researchRecords.forEach((r) => {
      const p = proj(r.x, r.y, (r.z || 0) + 1.5);
      ctx.fillStyle = "#d8c08a";
      ctx.strokeStyle = "#6b5a2f";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(p.px - 4, p.py - 6, 8, 10, 2);
      ctx.fill(); ctx.stroke();
      // rolled-scroll lines
      ctx.strokeStyle = "#6b5a2f";
      ctx.beginPath();
      ctx.moveTo(p.px - 2.5, p.py - 3.5); ctx.lineTo(p.px + 2.5, p.py - 3.5);
      ctx.moveTo(p.px - 2.5, p.py - 1); ctx.lineTo(p.px + 2.5, p.py - 1);
      ctx.stroke();
      // ground pin
      const g = proj(r.x, r.y, r.z || 0);
      ctx.strokeStyle = "rgba(107,90,47,0.6)";
      ctx.beginPath(); ctx.moveTo(p.px, p.py - 4); ctx.lineTo(g.px, g.py); ctx.stroke();
    });

    // 2. ground grid overlay (iso mode)
    if (iso()) {
      ctx.strokeStyle = "rgba(0,0,0,0.08)";
      ctx.lineWidth = 1;
      for (let gx = 0; gx <= WORLD_W; gx += 64) {
        const a = proj(gx, 0, 0), b = proj(gx, WORLD_H, 0);
        ctx.beginPath(); ctx.moveTo(a.px, a.py); ctx.lineTo(b.px, b.py); ctx.stroke();
      }
      for (let gy = 0; gy <= WORLD_H; gy += 64) {
        const a = proj(0, gy, 0), b = proj(WORLD_W, gy, 0);
        ctx.beginPath(); ctx.moveTo(a.px, a.py); ctx.lineTo(b.px, b.py); ctx.stroke();
      }
    }

    // 1f. CONFLICT overlay: faint zone circles at the contested midpoint
    if (conflictOverlay && conflictOverlay.checked) {
      conflicts.forEach((c, cid) => {
        if (c.status !== "active") return;
        const ga = groups.get(c.attacker_group_id);
        const gb = groups.get(c.defender_group_id);
        if (!ga || !gb || !ga.territory_bounds || !gb.territory_bounds) return;
        const ba = ga.territory_bounds, bb = gb.territory_bounds;
        const cx = (ba.xmin + ba.xmax + bb.xmin + bb.xmax) / 4;
        const cy = (ba.ymin + ba.ymax + bb.ymin + bb.ymax) / 4;
        const rx = (Math.max(ba.xmax, bb.xmax) - Math.min(ba.xmin, bb.xmin)) / 2;
        const ry = (Math.max(ba.ymax, bb.ymax) - Math.min(ba.ymin, bb.ymin)) / 2;
        const p = proj(cx, cy, 0);
        const rr = Math.hypot(rx, ry) * scale();
        ctx.beginPath();
        ctx.arc(p.px, p.py, Math.max(2, rr), 0, Math.PI * 2);
        ctx.fillStyle = "rgba(210,60,50,0.10)";
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = "rgba(210,60,50,0.5)";
        ctx.stroke();
        ctx.fillStyle = "rgba(210,60,50,0.8)";
        ctx.font = "10px monospace";
        ctx.fillText(`${cid}: ${c.attacker_group_id} vs ${c.defender_group_id}`,
                     p.px + 3, p.py - 3);
      });
    }
    // 1g. TRADE overlay: faint links between trading partners
    if (tradeOverlay && tradeOverlay.checked) {
      trades.forEach((t, tid) => {
        if (t.status !== "pending") return;
        const pa = agents.get(t.proposer_agent_id);
        const ta = agents.get(t.target_agent_id);
        if (!pa || !ta) return;
        const p1 = proj(pa.x, pa.y, pa.z || 0);
        const p2 = proj(ta.x, ta.y, ta.z || 0);
        ctx.beginPath();
        ctx.moveTo(p1.px, p1.py);
        ctx.lineTo(p2.px, p2.py);
        ctx.strokeStyle = "rgba(90,200,120,0.35)";
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = "rgba(90,200,120,0.8)";
        ctx.font = "9px monospace";
        ctx.fillText(`⇄ ${t.proposer_agent_id}↔${t.target_agent_id}`,
                     (p1.px + p2.px) / 2, (p1.py + p2.py) / 2 - 3);
      });
    }
    // depth-sorted drawables: landmarks -> structures -> objects -> agents ->
    // projectiles, ordered by depthKey (elevated things draw above ground)
    const drawables = [];
    // 1e. SOCIAL-GROUP overlay: faint territory bounding boxes
    if (groupOverlay && groupOverlay.checked) {
      groups.forEach((g, gid) => {
        const b = g.territory_bounds;
        if (!b) return;
        const p00 = proj(b.xmin, b.ymin, 0);
        const p11 = proj(b.xmax, b.ymax, 0);
        ctx.beginPath();
        ctx.rect(p00.px, p00.py, p11.px - p00.px, p11.py - p00.py);
        ctx.strokeStyle = `rgba(150,110,220,${0.35 + 0.4 * (g.cohesion || 0.5)})`;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = "rgba(150,110,220,0.5)";
        ctx.font = "10px monospace";
        ctx.fillText(`${gid} (${g.member_count || 0})`, p00.px + 2, p00.py - 3);
      });
    }
    // 1d. WEATHER-HAZARD overlay: flat translucent circles (no particles)
    if (hazardOverlay && hazardOverlay.checked) {
      hazards.forEach((h) => {
        const p = proj(h.x, h.y, 0);
        const r = h.radius * scale();  // metres -> px (scale() = px/m)
        if (r < 1) return;
        const col = h.kind === "wildfire" ? "255,140,60"
          : h.kind === "flood" ? "70,150,230"
          : "190,210,255";
        ctx.beginPath();
        ctx.arc(p.px, p.py, Math.max(2, r), 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${col},0.14)`;
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = `rgba(${col},0.35)`;
        ctx.stroke();
      });
    }
    // 1d. FAUNA sprites (state-machine wildlife: rabbit/fox/raven)
    fauna.forEach((f, fid) => {
      if (!inViewport(f.x, f.y)) return;
      const p = proj(f.x, f.y, f.z || 0);
      const col = f.species === "fox" ? "#c86a2e"
        : f.species === "raven" ? "#3b3b42" : "#9a7b4f";
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.arc(p.px, p.py, f.species === "fox" ? 4 : 2.6, 0, Math.PI * 2);
      ctx.fill();
      if (f.species === "fox") {  // predator gets a visible tag
        ctx.fillStyle = "#c86a2e"; ctx.font = "8px sans-serif";
        ctx.fillText("✶", p.px + 3, p.py - 3);
      }
      if (f.state === "dead") {
        ctx.fillStyle = "#999"; ctx.font = "9px sans-serif";
        ctx.fillText("✝", p.px - 3, p.py - 5);
      }
    });
    landmarks.forEach((lm) => drawables.push({
      depth: depthKey(lm.x, lm.y, 0), draw: () => {
        const c = proj(lm.x, lm.y, 0);
        ctx.beginPath();
        ctx.arc(c.px, c.py, lm.radius * s * (iso() ? 0.9 : 1), 0, Math.PI * 2);
        ctx.fillStyle = lm.type === "water" ? "rgba(70,140,210,0.35)"
          : lm.type === "forest" ? "rgba(40,120,60,0.35)"
          : lm.type === "hill" ? "rgba(160,140,90,0.35)"
          : "rgba(150,190,90,0.25)";
        ctx.fill();
        ctx.strokeStyle = "rgba(0,0,0,0.25)"; ctx.stroke();
        ctx.fillStyle = "#556"; ctx.font = "11px sans-serif";
        ctx.fillText(lm.name, c.px + 4, c.py + 4);
      } }));

    structures.forEach((st) => {
      if (!inViewport(st.x, st.y)) return;
      // OCCLUSION MITIGATION (frontend-only, Project Zomboid-style):
      // Z-clip slices the sprite at the clip height so higher layers don't
      // hide what's behind/inside; opacity fades the whole sprite.
      const clip = zClipM();
      const visH = clip > 0 ? Math.max(0, Math.min(st.height_m, clip - st.z)) : st.height_m;
      if (visH <= 0.01) return;  // fully clipped away
      const alpha = structAlpha();
      drawables.push({
        depth: depthKey(st.x, st.y, visH / 2), draw: () => {
          const base = proj(st.x, st.y, st.z);
          const top = proj(st.x, st.y, st.z + visH);
          // simplified bounding-volume sprite (no hole/slant geometry — the
          // semantic parameters are rendered as TEXT annotations only)
          if (iso()) {
            ctx.fillStyle = `rgba(120,110,95,${0.9 * alpha})`;
            ctx.fillRect(base.px - 3, top.py, 6, base.py - top.py);
            ctx.fillStyle = st.kind === "tower" ? "#8d6e63" : "#a1887f";
            ctx.fillRect(base.px - 6, base.py - 4, 12, 4);  // footprint
            ctx.fillStyle = "#6d4c41";
            ctx.fillRect(base.px - 3, top.py - 4, 6, 4);    // roof
          } else {
            ctx.fillStyle = `rgba(141,110,99,${0.9 * alpha})`;
            ctx.fillRect(base.px - 5, base.py - 5, 10, 10);
            ctx.strokeStyle = `rgba(93,64,55,${alpha})`;
            ctx.strokeRect(base.px - 5, base.py - 5, 10, 10);
          }
          // semantic annotation overlay: lean / risk / features (no mesh)
          const annots = [];
          if (st.lean > 3) annots.push(`lean ${st.lean.toFixed(0)}°`);
          if (st.risk > 0.3) annots.push(`risk ${st.risk.toFixed(2)}`);
          if (st.features && st.features.length) {
            const kinds = {};
            st.features.forEach((f) => { kinds[f.kind] = (kinds[f.kind] || 0) + 1; });
            annots.push(Object.entries(kinds).map(([k, n]) => `${n} ${k}${n > 1 ? "s" : ""}`).join(","));
          }
          ctx.fillStyle = `rgba(93,64,55,${alpha})`; ctx.font = "10px sans-serif";
          ctx.fillText(`▲${st.floors}f`, base.px + 7, top.py + 2);
          if (annots.length) {
            ctx.fillStyle = `rgba(93,64,55,${0.85 * alpha})`;
            ctx.fillText(annots.join(" "), base.px + 7, top.py + 14);
          }
        } });
    });

    objects.forEach((o) => drawables.push({
      depth: depthKey(o.x, o.y, o.z), draw: () => {
        if (!inViewport(o.x, o.y)) return;
        const p = proj(o.x, o.y, o.z);
        ctx.fillStyle = "#8a5a2b";
        ctx.fillRect(p.px - 2.5, p.py - 2.5, 5, 5);
        ctx.strokeStyle = "rgba(0,0,0,0.4)";
        ctx.strokeRect(p.px - 2.5, p.py - 2.5, 5, 5);
      } }));

    const palette = ["#d9534f", "#5cb85c", "#337ab7", "#f0ad4e", "#9b59b6"];
    let i = 0;
    agents.forEach((a, id) => {
      if (zClipM() > 0 && a.z > zClipM()) return;
      if (!inViewport(a.x, a.y)) return;
      drawables.push({
      depth: depthKey(a.x, a.y, a.z), draw: () => {
        const p = proj(a.x, a.y, a.z);
        const color = a.alive ? vitalTint(a.vitals, palette[i++ % palette.length])
                              : "#555";
        ctx.beginPath();
        ctx.arc(p.px, p.py, 5, 0, Math.PI * 2);
        ctx.fillStyle = color; ctx.fill();
        if (!a.alive) { ctx.fillStyle = "#999"; ctx.fillText("✝", p.px - 3, p.py - 6); }
        // human avatar marker: flat gold ring, purely cosmetic
        if (avatars.has(id)) {
          ctx.beginPath();
          ctx.arc(p.px, p.py, 8.5, 0, Math.PI * 2);
          ctx.strokeStyle = "rgba(230,190,60,0.85)"; ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        ctx.strokeStyle = "#222"; ctx.lineWidth = 1; ctx.stroke();
        ctx.fillStyle = "#333"; ctx.font = "10px sans-serif";
        ctx.fillText(id, p.px + 7, p.py + 3);
      } });
    });

    // trajectory overlays + flight craft
    projectiles.forEach((pj) => {
      if (zClipM() > 0 && pj.position.z > zClipM()) return;
      if (pj.traj.length > 1) {
        ctx.beginPath();
        pj.traj.forEach((pt, idx) => {
          const p = proj(pt.x, pt.y, pt.z);
          if (idx === 0) ctx.moveTo(p.px, p.py);
          else ctx.lineTo(p.px, p.py);
        });
        ctx.strokeStyle = pj.craft ? "rgba(255,120,40,0.55)" : "rgba(255,200,60,0.5)";
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      drawables.push({
        depth: depthKey(0, 0, 1e6), // always on top
        draw: () => {
          const last = pj.traj[pj.traj.length - 1] || { x: 0, y: 0, z: 0 };
          const p = proj(last.x, last.y, last.z);
          ctx.beginPath();
          ctx.arc(p.px, p.py, pj.craft ? 4 : 2.5, 0, Math.PI * 2);
          ctx.fillStyle = pj.craft ? "#ff7a1a" : "#ffd54f";
          ctx.fill();
          ctx.strokeStyle = "#222"; ctx.lineWidth = 0.8; ctx.stroke();
        } });
    });

    drawables.sort((a, b) => a.depth - b.depth);
    drawables.forEach((d) => d.draw());
    ctx.restore();
    if (E2E_MODE && window.__e2e_ctx) window.__e2e_ctx.draws++;
  }

  // --------------------------------------------------------------- tooltip
  // unified hover tooltip: single floating DOM element for every entity
  // type (agents / fauna / world-objects / structures / research markers).
  // Spectator view shows ONLY the public projection (visible equipment +
  // visible carried counts + high-level vital summary) — raw private
  // inventory never reaches this client unless the user owns the agent.
  const DEBUG_MODE = new URLSearchParams(location.search).get("debug") === "1";
  let tooltipResearchId = null;   // set while hovering a research marker
  let tooltipAgentId = null;      // set while hovering an agent
  let tooltipPinned = false;      // click-on-agent pins the tooltip open
  let lastHover = null;           // last mousemove hit (for click-to-pin)

  function clampTip(x, y, rect) {
    const pad = 8, tw = 320, th = 240;
    if (x + tw > (rect.width || window.innerWidth)) x = (rect.width || window.innerWidth) - tw - pad;
    if (y + th > (rect.height || window.innerHeight)) y = (rect.height || window.innerHeight) - th - pad;
    return [Math.max(pad, x), Math.max(pad, y)];
  }

  // high-level human-readable vital summary (spectator-friendly)
  function vitalWords(v) {
    if (!v) return "no vitals";
    const words = [];
    if (v.body_temp_index <= 15) words.push("freezing");
    else if (v.body_temp_index <= 35) words.push("cold");
    if (v.hunger >= 85) words.push("starving");
    else if (v.hunger >= 70) words.push("hungry");
    if (v.thirst >= 85) words.push("parched");
    else if (v.thirst >= 70) words.push("thirsty");
    if (v.sleep_debt >= 70) words.push("exhausted");
    else if (v.sleep_debt >= 45) words.push("tired");
    if ((v.cumulative_injury || 0) >= 30) words.push("injured");
    if ((v.infections || []).length > 0) words.push("sick");
    return words.length ? words.join(", ") : "seems okay";
  }

  function carriedText(carried) {
    const entries = Object.entries(carried || {});
    if (!entries.length) return "nothing visible";
    return entries.map(([k, c]) => `${k}${c > 1 ? ` ×${c}` : ""}`).join(", ");
  }

  canvas.addEventListener("mousemove", (ev) => {
    if (tooltipPinned) return;   // pinned tooltip: ignore hover until unpinned
    const s = scale();
    const rect = canvas.getBoundingClientRect();
    const mx = (ev.clientX - rect.left) * (canvas.width / rect.width);
    const my = (ev.clientY - rect.top) * (canvas.height / rect.height);
    // unproject (iso-aware) with the centered camera
    const ox = canvas.width / 2, oy = canvas.height / 2;
    let wx, wy;
    if (iso()) {
      const px = mx - ox, py = my - oy;
      wy = camY + (py / (0.5 * s) + px / (0.866 * s)) / 2;
      wx = camX + (py / (0.5 * s) - px / (0.866 * s)) / 2;
    } else {
      wx = camX + (mx - ox) / s;
      wy = camY + (my - oy) / s;
    }
    let hit = null;
    researchRecords.forEach((r, uid) => {
      const d = Math.hypot(r.x - wx, r.y - wy);
      if (d <= 5 / s && (!hit || d < hit.d)) hit = { id: uid, r, d };
    });
    if (!hit) {
      agents.forEach((a, id) => {
        const d = Math.hypot(a.x - wx, a.y - wy);
        if (d <= 7 / s && (!hit || d < hit.d)) hit = { id, a, d };
      });
    }
    if (!hit) {
      structures.forEach((st, uid) => {
        const d = Math.hypot(st.x - wx, st.y - wy);
        if (d <= 8 / s && (!hit || d < hit.d)) hit = { id: uid, st, d };
      });
    }
    if (!hit) {
      nativeEntities.forEach((n, uid) => {
        const d = Math.hypot(n.position.x - wx, n.position.y - wy);
        if (d <= 6 / s && (!hit || d < hit.d)) hit = { id: uid, n, d };
      });
    }
    if (!hit) {
      fauna.forEach((f, fid) => {
        const d = Math.hypot(f.x - wx, f.y - wy);
        if (d <= 5 / s && (!hit || d < hit.d)) hit = { id: fid, f, d };
      });
    }
    tooltipResearchId = hit && hit.r ? hit.id : null;
    tooltipAgentId = hit && hit.a ? hit.id : null;
    lastHover = hit;
    if (hit) {
      let html;
      if (hit.r) {
        html = `<b>📜 ${esc(hit.r.title)}</b><br>` +
               `<span style="font-size:10px">Research record · completed ` +
               `tick ${esc(hit.r.tick_completed)}` +
               (hit.r.researcher ? ` · author ${esc(hit.r.researcher)}` : "") +
               `</span><br>${esc(hit.r.summary)}` +
               `<br><span style="font-size:10px;color:#c8b06a">click for details</span>`;
      } else if (hit.f) {
        html = `<b>${esc(hit.f.species)}</b> (wildlife)<br>` +
               `state: ${esc(hit.f.state)}` +
               (hit.f.count > 1 ? `<br>${hit.f.count} in this region` : "");
      } else if (hit.n) {
        html = `<b>${esc(hit.n.label || hit.n.kind)}</b><br>` +
               `${esc(hit.n.category)} — ${esc(hit.n.kind)}` +
               (hit.n.size ? `<br>size/quantity: ${hit.n.size}` : "");
      } else if (hit.st) {
        const feats = (hit.st.features || [])
          .map((f) => `${f.kind} ${f.width}m×${f.height}m @z${f.position && f.position.z}`)
          .join(", ") || "(none)";
        html = `<b>${esc(hit.st.display_name || hit.st.kind)}</b><br>` +
               `${hit.st.floors} floors, ${hit.st.height_m.toFixed(1)} m tall<br>` +
               `dims ${hit.st.width_m || 2}m × ${hit.st.depth_m || 2}m<br>` +
               `lean ${hit.st.lean.toFixed(1)}°, risk ${hit.st.risk.toFixed(2)}<br>` +
               `features: ${esc(feats)}`;
      } else if (hit.a) {
        const equip = Object.entries(hit.a.equipment)
          .map(([slot, kind]) => `${slot}: ${kind}`).join(", ") || "(none)";
        html = `<b>${esc(hit.id)}</b>` +
               (DEBUG_MODE
                 ? `<span style="font-size:10px;color:#8fa"> · (${hit.a.x.toFixed(1)}, ${hit.a.y.toFixed(1)})</span>` : "") +
               `<br><span style="font-size:10px">status: ${esc(vitalWords(hit.a.vitals))}</span><br>` +
               `carried: ${esc(carriedText(hit.a.carried))}<br>` +
               `equipped: ${esc(equip)}` +
               (hit.a.intent ? `<br><span style="font-size:10px">intent: ${esc(hit.a.intent)}</span>` : "") +
               (hit.a.alive ? "" : "<br>☠ DEAD");
        // owner-only: private inventory button (backend 403s non-owners).
        // tooltip becomes interactive so the cursor can reach the link
        // without the tooltip vanishing mid-flight.
        if (localStorage.getItem("og_session_token") && hit.a.alive) {
          html += `<br><a href="#" id="tip-owner-inv" style="color:#7ecba1;font-size:11px">view my private inventory</a>`;
        }
      }
      tooltip.innerHTML = html;
      // interactive ONLY when it contains a clickable link — otherwise
      // pointer-events:none so canvas drag/zoom still work beneath
      tooltip.classList.toggle("interactive",
                               !!tooltip.querySelector("#tip-owner-inv"));
      tooltip.classList.remove("hidden");
      const [tx, ty] = clampTip(ev.clientX - rect.left + 12,
                                ev.clientY - rect.top + 12, rect);
      tooltip.style.left = `${tx}px`;
      tooltip.style.top = `${ty}px`;
    } else {
      // no entity under the cursor → show the terrain surface material
      const cell = surfaceAtWorld(wx, wy);
      if (cell) {
        const p = cell.props || {};
        tooltip.innerHTML =
          `<b>${esc(cell.material)}</b><br>` +
          `elev ${cell.elevation.toFixed(1)} m · depth ${cell.depth.toFixed(2)} m<br>` +
          `drainage ${p.drainage} · viscosity ${p.viscosity} · ` +
          `sink ${p.sink_risk}`;
        tooltip.classList.remove("hidden");
        const [tx, ty] = clampTip(ev.clientX - rect.left + 12,
                                  ev.clientY - rect.top + 12, rect);
        tooltip.style.left = `${tx}px`;
        tooltip.style.top = `${ty}px`;
      } else {
        tooltip.classList.add("hidden");
      }
    }
  });

  // click on a research marker → full-summary modal; owner button → private
  // inventory modal (server-side auth enforced; spectators get 403).
  // Delegated on document: the owner link lives in the tooltip DOM (a
  // sibling of the canvas), so a canvas-only listener never saw its clicks.
  document.addEventListener("click", async (ev) => {
    if (ev.target && ev.target.id === "tip-owner-inv") {
      ev.preventDefault();
      try {
        const res = await fetch(`/api/agent/${encodeURIComponent(tooltipAgentId)}/inventory`, {
          headers: { "X-Session-Token": localStorage.getItem("og_session_token") || "" },
        });
        const data = await res.json();
        if (!res.ok) { openModal("Private inventory", `<p class="muted">${esc(data.detail || "forbidden")}</p>`); return; }
        const items = (data.inventory || []).map((i) =>
          `• ${esc(i.display_name || i.kind)} <span class="muted">(${i.weight.toFixed(1)} kg)</span>`).join("<br>") ||
          "<p class='muted'>empty</p>";
        openModal(`Private inventory — ${esc(data.agent_id)}`, items);
      } catch (e) {
        openModal("Private inventory", `<p class="muted">request failed: ${esc(e.message)}</p>`);
      }
      return;
    }
    if (tooltipResearchId) {
      const r = researchRecords.get(tooltipResearchId);
      if (r) {
        openModal(`📜 ${r.title}`,
          `<p><b>Completed:</b> tick ${r.tick_completed}</p>` +
          `<p><b>Author:</b> ${esc(r.researcher || "unknown")}</p>` +
          `<p><b>Position:</b> (${r.x.toFixed(1)}, ${r.y.toFixed(1)}, ${r.z.toFixed(1)})</p>` +
          `<p>${esc(r.summary)}</p>` +
          (DEBUG_MODE ? `<p class="muted">uid: ${esc(tooltipResearchId)}</p>` : ""));
      }
      return;
    }
    // any other click: unpin + hide the tooltip — UNLESS the click lands
    // on an agent, which pins its tooltip open (stay until click elsewhere
    // or Esc)
    tooltipPinned = false;
    if (ev.target === canvas && lastHover && lastHover.a) {
      tooltipPinned = true;
      tooltip.classList.toggle("interactive", true);
      return;
    }
    tooltip.classList.add("hidden");
  });

  // minimal modal helper
  function openModal(title, bodyHtml) {
    const modal = document.getElementById("entity-modal");
    if (!modal) return;
    modal.querySelector(".em-title").textContent = title;
    modal.querySelector(".em-body").innerHTML = bodyHtml;
    modal.classList.remove("hidden");
  }
  const emClose = document.getElementById("entity-modal-close");
  if (emClose) emClose.addEventListener("click", () => {
    document.getElementById("entity-modal").classList.add("hidden");
  });
  // interactive tooltips (owner link) stay open until the cursor leaves
  // the tooltip, a click lands elsewhere, or the user moves off the agent
  // (pinned tooltips survive mouseleave — they close on click-elsewhere/Esc)
  tooltip.addEventListener("mouseleave", () => {
    if (!tooltipPinned) tooltip.classList.add("hidden");
  });

  // ── spawn-agent modal (character-point trait tuner) ──
  const SPAWN_TRAITS = [
    ["physique", "Physique", {
      "-5": "Very fragile; small wounds become serious easily.",
      "-2": "Frail; injuries hurt more.",
      "0": "Average physique.",
      "2": "Sturdy; takes less harm from wounds.",
      "5": "Very tough; greatly reduced injury risk."}],
    ["endurance", "Endurance", {
      "-5": "Very delicate body; needs constant food and water.",
      "-2": "Poor stamina; grows hungry and thirsty faster.",
      "0": "Normal endurance.",
      "2": "Hardy; resists fatigue from lack of food/water.",
      "5": "Incredible stamina; hunger and thirst advance very slowly."}],
    ["fortitude", "Fortitude", {
      "-5": "Very weak constitution; infections are highly dangerous.",
      "-2": "Susceptible to sickness; wounds heal slower.",
      "0": "Average resilience.",
      "2": "Robust; recovers faster from sickness and wounds.",
      "5": "Exceptional disease resistance; rarely falls ill."}],
    ["vigilance", "Vigilance", {
      "-5": "Drowsy and inattentive; poor sight, quick sleep-debt build-up.",
      "-2": "Easily tired, shorter visual range.",
      "0": "Normal awareness.",
      "2": "Alert; better vision, tolerates lost sleep.",
      "5": "Sharp senses; sees far, resists sleep deprivation well."}],
    ["cunning", "Cunning", {
      "-5": "Prone to mistakes; many manual attempts end in failure.",
      "-2": "Clumsy; gather/craft more likely to fail.",
      "0": "Ordinary ingenuity.",
      "2": "Clever; fewer mishaps during manual work.",
      "5": "Resourceful; higher chance gather/craft attempts succeed."}],
    ["sociability", "Sociability", {
      "-5": "Deeply withdrawn; being around others harms morale.",
      "-2": "Aloof; gains little comfort from company.",
      "0": "Neutral social disposition.",
      "2": "Friendly; gains morale from being around others.",
      "5": "Naturally charismatic; social interactions strongly boost morale."}],
  ];
  const SPAWN_DESC_KEYS = [-5, -2, 0, 2, 5];

  function spawnTraitDesc(trait, val) {
    const buckets = SPAWN_TRAITS.find((t) => t[0] === trait)[2];
    let key = 0, best = 99;
    SPAWN_DESC_KEYS.forEach((k) => {
      const d = Math.abs(k - val);
      if (d < best) { best = d; key = k; }
    });
    return buckets[String(key)];
  }

  // point-economy formula (frontend preview ONLY — backend re-validates):
  // positive costs abs(val); negative refunds floor(abs(val)/2)
  function spawnNetPoints(val) {
    const v = parseInt(val, 10) || 0;
    if (v >= 0) return -Math.abs(v);
    return Math.floor(Math.abs(v) / 2);
  }

  function spawnBuildModal() {
    const rows = document.getElementById("trait-rows");
    rows.innerHTML = "";
    SPAWN_TRAITS.forEach(([key, label]) => {
      const row = document.createElement("div");
      row.className = "trait-row";
      row.innerHTML =
        `<span class="trait-label">${label}</span>` +
        `<input type="range" min="-5" max="5" value="0" step="1" ` +
        `data-trait="${key}">` +
        `<span class="trait-val">0</span>` +
        `<div class="trait-desc">${SPAWN_TRAITS[0][2]["0"]}</div>`;
      rows.appendChild(row);
    });
    rows.querySelectorAll("input[type=range]").forEach((sl) => {
      sl.addEventListener("input", spawnRefresh);
    });
    spawnRefresh();
  }

  function spawnTraitValues() {
    const out = {};
    document.querySelectorAll("#trait-rows input[type=range]").forEach((sl) => {
      out[sl.dataset.trait] = parseInt(sl.value, 10) || 0;
    });
    return out;
  }

  function spawnRefresh() {
    const vals = spawnTraitValues();
    let total = 0;
    Object.entries(vals).forEach(([key, v]) => {
      total += spawnNetPoints(v);
      const row = document.querySelector(
        `#trait-rows input[data-trait="${key}"]`).closest(".trait-row");
      row.querySelector(".trait-val").textContent = v > 0 ? "+" + v : String(v);
      row.querySelector(".trait-desc").textContent = spawnTraitDesc(key, v);
    });
    document.getElementById("current-points").textContent = total;
    const over = total > 20;
    document.getElementById("point-warning").classList.toggle("hidden", !over);
    const name = document.getElementById("agent-name-input").value.trim();
    document.getElementById("spawn-submit").disabled =
      over || total < 0 || !name;
  }

  function spawnOpen() {
    spawnBuildModal();
    document.getElementById("spawn-error-text").textContent = "";
    document.getElementById("spawn-agent-modal").classList.remove("hidden");
  }

  function spawnClose() {
    document.getElementById("spawn-agent-modal").classList.add("hidden");
    document.getElementById("spawn-error-text").textContent = "";
    document.getElementById("agent-name-input").value = "";
    document.querySelectorAll("#trait-rows input[type=range]").forEach((sl) => {
      sl.value = 0;
    });
    spawnRefresh();
  }

  document.getElementById("spawn-agent-btn")
    .addEventListener("click", spawnOpen);
  document.getElementById("spawn-cancel")
    .addEventListener("click", spawnClose);
  document.getElementById("agent-name-input")
    .addEventListener("input", spawnRefresh);
  document.getElementById("spawn-submit").addEventListener("click", async () => {
    const name = document.getElementById("agent-name-input").value.trim();
    const payload = {
      agent_name: name,
      trait_points: spawnTraitValues(),
      world_id: "",
    };
    const err = document.getElementById("spawn-error-text");
    err.textContent = "";
    try {
      const res = await fetch("/api/user/spawn_agent", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Session-Token": localStorage.getItem("og_session_token") || "",
        },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        err.textContent = data.detail || ("HTTP " + res.status);
        return;
      }
      spawnClose();
      if (data.spawn_pos) {   // pan the camera to the spawn position
        camX = data.spawn_pos.x;
        camY = data.spawn_pos.y;
      }
      logEvent(`[spawn] ${esc(data.agent_name)} (${esc(data.agent_id)}) ` +
               `arrived at ${Number(data.spawn_pos.x).toFixed(1)}, ` +
               `${Number(data.spawn_pos.y).toFixed(1)}`);
    } catch (e) {
      err.textContent = "request failed: " + e.message;
    }
  });

  // surface material under world coords (from received chunk metadata)
  function surfaceAtWorld(wx, wy) {
    const cx = Math.floor(wx / 64), cy = Math.floor(wy / 64);
    const ch = terrainChunks.get(`${cx}_${cy}`);
    if (!ch || !ch.surfaces) return null;
    const step = 64 / (ch.surfaces.length - 1);   // full-chunk sampling span
    const i = Math.min(ch.surfaces.length - 1,
                       Math.max(0, Math.floor((wx - cx * 64) / step)));
    const j = Math.min(ch.surfaces[0].length - 1,
                       Math.max(0, Math.floor((wy - cy * 64) / step)));
    return (ch.surfaces[i] && ch.surfaces[i][j]) || null;
  }

  canvas.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));

  // ---------------------------------------------------------------- controls
  // NOTE: no start/stop controls — the world is persistent & always-on.
  scaleSlider.addEventListener("input", () => {
    scaleLabel.textContent = `${scaleSlider.value} px/m`;
    draw();
  });

  projSlider.addEventListener("input", () => {
    projLabel.textContent = (parseFloat(projSlider.value) || 0) >= 0.5
      ? "isometric" : "top-down";
    resizeCanvas();
  });
  zclipSlider.addEventListener("input", () => {
    const v = parseFloat(zclipSlider.value) || 0;
    zclipLabel.textContent = v > 0 ? `${v.toFixed(1)} m` : "off";
  });
  alphaSlider.addEventListener("input", () => {
    alphaLabel.textContent = `${alphaSlider.value}%`;
  });

  // ------------------------------------------------------------- viewport
  // Tell the backend which world area the camera shows, so terrain loads for
  // the viewed region (even when the simulation is stopped). Sent on connect,
  // on scale change, and periodically.
  function sendViewport() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    if (fullWorldToggle && fullWorldToggle.checked) return;  // debug: full world
    updateViewportBounds();
    ws.send(JSON.stringify({
      type: "viewport",
      bounds: { minX: vpMinX, maxX: vpMaxX, minY: vpMinY, maxY: vpMaxY },
    }));
  }

  // ------------------------------------------------------------------ loop
  function loop() {
    cameraTick();   // follow easing + viewport bounds each frame
    tickEventMarkers();
    draw();
    requestAnimationFrame(loop);
  }

  resizeCanvas();
  loop();
  connect();
  setInterval(sendViewport, 2500);
  scaleSlider.addEventListener("input", sendViewport);
})();
