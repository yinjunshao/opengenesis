"""End-to-end integration harness: backend sim -> api worker -> websocket.

Spawns the REAL FastAPI worker (uvicorn api.main:app) in a background
subprocess on a random free port, launches a SHORT simulation with the mock
brain (no LLM credits consumed), consumes the websocket stream and validates
the payload structure against the shared api.schemas models.

Run from the repo root:  python tests/e2e_sim_harness.py
Exit 0 on success; never leaves a hanging process (timeout-guarded teardown).
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
sys.path.insert(0, ENGINE)
sys.path.insert(0, ROOT)

TICKS = 25
READY_TIMEOUT_S = 60
RUN_TIMEOUT_S = 120
WS_RECV_TIMEOUT_S = 30

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_json(url: str, method: str = "GET", body: dict | None = None,
              timeout: float = 10.0, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:300] if exc.fp else ""
        raise RuntimeError(f"HTTP {exc.code} on {url}: {detail}") from exc


def spawn_worker(port: int) -> subprocess.Popen:
    env = dict(os.environ)
    # PYTHONPATH so `api` and `engine` packages resolve regardless of cwd
    env["PYTHONPATH"] = os.pathsep.join(
        [p for p in (ROOT, ENGINE) if p] +
        [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p])
    # secrets: pass through from the environment ONLY — zero hardcoded keys;
    # mock brain means no key is even required for this run. Admin routes
    # fail closed without ADMIN_SECRET — set a test-only dummy for the run.
    env["ADMIN_SECRET"] = "dev-admin-secret"
    for k in ("OPENROUTER_API_KEY", "OPENGENESIS_API_KEY",
              "OPENGENESIS_API_ENDPOINT"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.main:app",
         "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc


def wait_ready(port: int, timeout: float = READY_TIMEOUT_S) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            st = http_json(f"http://127.0.0.1:{port}/api/status", timeout=3)
            if st.get("status") in ("idle", "stopped", "running"):
                return True
        except (urllib.error.URLError, OSError, ConnectionError, TimeoutError):
            pass
        time.sleep(0.5)
    return False


def terminate(proc: subprocess.Popen) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


async def drain_ws(port: int, collect_until_stopped: callable) -> tuple[list, str]:
    """Collect websocket messages until the run finishes or timeout."""
    import websockets
    msgs = []
    uri = f"ws://127.0.0.1:{port}/ws"
    deadline = time.time() + RUN_TIMEOUT_S
    async with websockets.connect(uri, open_timeout=15, ping_interval=None) as ws:
        while time.time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(),
                                             timeout=WS_RECV_TIMEOUT_S)
                msg = json.loads(raw)
                msgs.append(msg)
                if msg.get("type") == "snapshot":
                    pass  # first message; tick stream follows
                if collect_until_stopped():
                    break
            except asyncio.TimeoutError:
                break  # no traffic for a while — treat as quiet
            except Exception as exc:  # noqa: BLE001 — WS close etc.
                break
    return msgs, "ok"


def main() -> int:
    import importlib
    # reuse the SHARED pydantic schemas — never redefine wire models here
    from api.schemas import (  # noqa: F401
        SnapshotMessage, TickMessage, AgentDelta, FaunaWire, EventMessage,
        StartRequest)

    port = free_port()
    proc = spawn_worker(port)
    try:
        print(f"[e2e] worker spawned on 127.0.0.1:{port} (pid {proc.pid})")
        if not wait_ready(port):
            check("worker ready", False, "status endpoint never answered")
            return 1
        # ── persistent always-on world: the server auto-boots the sim ──
        deadline = time.time() + 15
        st0 = {}
        while time.time() < deadline:
            st0 = http_json(f"http://127.0.0.1:{port}/api/status")
            if st0.get("status") == "running":
                break
            time.sleep(0.3)
        check("a) auto-boot: world running without any start press",
              st0.get("status") == "running", str(st0.get("status")))
        def _http_raises(url, method="GET", body=None):
            try:
                http_json(url, method=method, body=body)
                return False
            except RuntimeError:
                return True

        check("a) public /api/start removed (admin-only now)",
              _http_raises(f"http://127.0.0.1:{port}/api/start", "POST", {}))
        check("a) admin world/list without secret → 403",
              _http_raises(f"http://127.0.0.1:{port}/api/admin/world/list"))
        # the auto-boot thread materialises the world asynchronously — poll
        # until the admin view sees it (bounded)
        wl = {"worlds": []}
        deadline = time.time() + 15
        while time.time() < deadline:
            wl = http_json(f"http://127.0.0.1:{port}/api/admin/world/list",
                           headers={"X-Admin-Secret": "dev-admin-secret"})
            if wl.get("worlds"):
                break
            time.sleep(0.3)
        check("a) admin world/list with secret lists the world",
              isinstance(wl.get("worlds"), list)
              and len(wl["worlds"]) == 1
              and wl["worlds"][0]["tick"] >= 0, str(wl)[:160])
        check("a) primordial boot: NO native characters spawned",
              wl["worlds"][0]["agent_count"] == 0,
              f"agent_count={wl['worlds'][0]['agent_count']}")
        # spawn a human avatar (mock brain) so the delta stream has an agent
        av = http_json(f"http://127.0.0.1:{port}/api/avatar/spawn",
                       method="POST", body={})
        check("a) avatar spawns into the empty primordial world",
              av.get("ok") is True and av.get("avatar_agent_id"), str(av))
        deadline = time.time() + 10
        wl = {"worlds": [{"agent_count": 0}]}
        while time.time() < deadline:
            wl = http_json(f"http://127.0.0.1:{port}/api/admin/world/list",
                           headers={"X-Admin-Secret": "dev-admin-secret"})
            if wl["worlds"][0]["agent_count"] >= 1:
                break
            time.sleep(0.3)
        check("a) avatar visible to the admin world list",
              wl["worlds"][0]["agent_count"] >= 1,
              f"agent_count={wl['worlds'][0]['agent_count']}")
        st1 = http_json(f"http://127.0.0.1:{port}/api/status")
        check("a) status running after start", st1.get("status") == "running",
              str(st1.get("status")))

        # ── websocket stream ──
        async def run():
            return await drain_ws(port, lambda: False)

        msgs, _ = asyncio.run(run())

        # ── always-on world: no natural end — admin-stop the run ──
        stop = http_json(f"http://127.0.0.1:{port}/api/admin/sim/stop",
                         method="POST", headers={"X-Admin-Secret":
                                                 "dev-admin-secret"})
        check("a) admin stop accepted", stop.get("ok") is True, str(stop))
        deadline = time.time() + RUN_TIMEOUT_S
        final_status = None
        while time.time() < deadline:
            st = http_json(f"http://127.0.0.1:{port}/api/status")
            final_status = st.get("status")
            if final_status == "stopped":
                break
            time.sleep(0.5)
        check("a) status stopped after admin stop", final_status == "stopped",
              str(final_status))
        check("a) admin stop without secret rejected",
              _http_raises(f"http://127.0.0.1:{port}/api/admin/sim/stop",
                           "POST", {}))

        # ── b) agent delta payload ──
        agent_deltas = [m for m in msgs if m.get("type") == "tick"
                        for a in m.get("agents", [])]
        saw_agent = False
        for m in msgs:
            for a in m.get("agents", []):
                if isinstance(a, dict) and "position" in a:
                    saw_agent = True
                    check("b) agent delta position (x,y)",
                          "x" in a["position"] and "y" in a["position"],
                          str(a["position"])[:60])
                    check("b) agent delta visible_equipment is dict",
                          isinstance(a.get("visible_equipment"), dict))
                    v = a.get("vitals") or {}
                    check("b) agent delta infections key present",
                          "infections" in v, str(list(v.keys())))
                    break
            if saw_agent:
                break
        check("b) agent deltas received on WS", saw_agent,
              f"{len(agent_deltas)} agent deltas")

        # ── c) fauna delta payload (bounded viewport subset) ──
        saw_fauna = False
        for m in msgs:
            fauna = m.get("fauna", [])
            if fauna:
                f0 = fauna[0]
                saw_fauna = True
                check("c) fauna delta species/count/individuals",
                      "species" in f0 and "count" in f0
                      and isinstance(f0.get("individuals"), list),
                      str(f0)[:80])
                check("c) fauna individuals bounded (<=8)",
                      len(f0.get("individuals", [])) <= 8,
                      str(len(f0.get("individuals", []))))
                break
        check("c) fauna deltas received on WS", saw_fauna)

        # ── d) event messages ──
        all_events = [e for m in msgs if m.get("type") == "tick"
                      for e in m.get("events", [])]
        check("d) event messages arrive with event_type",
              len(all_events) > 0
              and all(isinstance(e, dict) and e.get("event_type")
                      for e in all_events[:5]),
              f"{len(all_events)} events; "
              f"first: {all_events[0].get('event_type') if all_events else None}")

        # ── e) final snapshot over REST, deserialised with shared schema ──
        snap_raw = http_json(f"http://127.0.0.1:{port}/api/snapshot")
        snap = SnapshotMessage(**snap_raw)
        check("e) GET /api/snapshot deserialises (SnapshotMessage)",
              snap.type == "snapshot"
              and isinstance(snap.agents, list)
              and isinstance(snap.fauna, list),
              f"type={snap.type} agents={len(snap.agents)} "
              f"fauna={len(snap.fauna)}")
        # tick message schema round-trip on a real WS payload
        tick_msgs = [m for m in msgs if m.get("type") == "tick"]
        if tick_msgs:
            tick = TickMessage(**tick_msgs[0])
            check("tick payload deserialises (TickMessage)",
                  tick.tick >= 0 and isinstance(tick.agents, list)
                  and isinstance(tick.fauna, list))
    finally:
        terminate(proc)
        print(f"[e2e] worker terminated (pid {proc.pid})")

    print(f"\n=== {len(PASS)} passed, {len(FAIL)} failed ===")
    if FAIL:
        print("FAILED:", FAIL)
        return 1
    print("ALL GREEN (e2e harness)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
