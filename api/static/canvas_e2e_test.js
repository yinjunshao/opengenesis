/* OpenGenesis E2E debug module for the canvas page.
 *
 * Loaded AFTER canvas.js. Active ONLY when the page URL carries ?e2e=1:
 *   index.html?e2e=1
 *
 * The canvas exposes its live state + a message hook at window.__e2e_ctx
 * (agents/fauna/nativeEntities/structures Maps, msgs[], draws counter).
 * This module registers an onMessage handler that runs in-browser assertions
 * against incoming websocket deltas and logs pass/fail to the console.
 * Normal (non-e2e) operation is completely unaffected.
 */
(function () {
  "use strict";
  var E2E = new URLSearchParams(location.search).get("e2e") === "1";
  if (!E2E) return;  // no-op unless ?e2e=1

  var results = [];
  var seen = { agents: 0, fauna: 0, events: 0, ticks: 0 };
  var asserted = { agents: false, fauna: false, events: false, draws: false };

  function pass(name) {
    results.push({ name: name, ok: true });
    console.log("[e2e] PASS " + name);
  }
  function fail(name, detail) {
    results.push({ name: name, ok: false });
    console.error("[e2e] FAIL " + name + (detail ? " — " + detail : ""));
  }
  function check(name, ok, detail) {
    (ok ? pass : fail)(name, detail);
  }

  function runAssertions(msg, ctx) {
    if (!msg) return;
    if (msg.type === "snapshot" || msg.type === "tick") seen.ticks++;

    // agent deltas → sprite state entries
    (msg.agents || []).forEach(function (a) {
      if (!a.agent_id) return;
      seen.agents++;
      if (!asserted.agents && ctx.agents.has(a.agent_id)) {
        asserted.agents = true;
        var ent = ctx.agents.get(a.agent_id);
        check("agent sprite state created for " + a.agent_id,
              ent && typeof ent.x === "number" && typeof ent.y === "number",
              "pos " + (ent && ent.x) + "," + (ent && ent.y));
      }
    });

    // fauna deltas → sprite state entries
    (msg.fauna || []).forEach(function (sp) {
      (sp.individuals || []).forEach(function (f) {
        if (!f.fauna_id) return;
        seen.fauna++;
        if (!asserted.fauna && ctx.fauna.has(f.fauna_id)) {
          asserted.fauna = true;
          var ent = ctx.fauna.get(f.fauna_id);
          check("fauna sprite state created for " + f.fauna_id,
                ent && ent.species === sp.species,
                "species " + (ent && ent.species));
        }
      });
    });

    // event messages
    (msg.events || []).forEach(function (ev) {
      if (ev && ev.event_type) seen.events++;
    });
    if (!asserted.events && seen.events > 0) {
      asserted.events = true;
      pass("event messages carry event_type (" + seen.events + " seen)");
    }
  }

  function waitForCtx(tries) {
    tries = tries || 0;
    if (tries > 100) {
      fail("canvas e2e context never exposed (canvas.js loaded first?)");
      finish();
      return;
    }
    if (!window.__e2e_ctx) {
      setTimeout(function () { waitForCtx(tries + 1); }, 200);
      return;
    }
    start(window.__e2e_ctx);
  }

  function start(ctx) {
    console.log("[e2e] canvas e2e mode active — listening for websocket data");

    // canvas element sanity: a drawable surface must exist
    var canvasEl = document.querySelector("canvas");
    check("canvas element present", !!canvasEl);
    check("canvas has drawable surface",
          !!canvasEl && canvasEl.width > 0 && canvasEl.height > 0,
          canvasEl ? canvasEl.width + "x" + canvasEl.height : "none");

    ctx.onMessage = function (msg) { runAssertions(msg, ctx); };

    // watchdog: after 30s (or when the sim stops), summarise
    var startedAt = Date.now();
    var timer = setInterval(function () {
      var elapsed = (Date.now() - startedAt) / 1000;
      var done = elapsed > 30 || seen.ticks >= 40;
      if (!done) return;
      clearInterval(timer);
      // final assertions: something rendered, stream flowed
      check("render loop drew frames (draws > 0)", ctx.draws > 0,
            "draws=" + ctx.draws);
      check("websocket connected", ctx.connected === true);
      check("received at least one agent delta", seen.agents > 0,
            "agents=" + seen.agents);
      check("received at least one fauna delta", seen.fauna > 0,
            "fauna=" + seen.fauna);
      finish();
    }, 1000);
  }

  function finish() {
    if (window.__e2e_results) return;  // already finished
    var ok = results.filter(function (r) { return r.ok; }).length;
    var bad = results.length - ok;
    window.__e2e_results = {
      passed: ok, failed: bad, total: results.length, results: results,
    };
    console.log("[e2e] ============================================");
    console.log("[e2e] RESULT: " + ok + " passed, " + bad + " failed" +
                " (of " + results.length + ")");
    if (bad > 0) console.error("[e2e] FAILURES:", results.filter(function (r) {
      return !r.ok;
    }));
    else console.log("[e2e] ALL GREEN — canvas e2e sanity checks passed");
    document.title = document.title + " [e2e:" + ok + "/" + results.length + "]";
  }

  waitForCtx();
})();
