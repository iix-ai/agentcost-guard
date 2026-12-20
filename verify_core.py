"""Zero-dependency offline self-test for AgentCost Guard open-source core, proxy & MCP server."""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from agentcost_guard import (
    BudgetGuardEngine,
    GuardPolicy,
    GuardTripError,
    calculate_cost_usd,
    simulate_persistent_burn,
)
from agentcost_guard.mcp_server import handle_rpc
from agentcost_guard.proxy import create_proxy_server


def main() -> int:
    # 1. Exact GPT-6.3 Astra math
    c = calculate_cost_usd("gpt-6.3-astra", input_tokens=2_000_000, output_tokens=500_000, cached_input_tokens=1_000_000)
    assert abs(c - 28.40) < 1e-6, c
    sim = simulate_persistent_burn("gpt-6.3-astra", hours=24, max_usd_cap=25.0)
    assert sim["usd_saved_on_runaway"] > 1000, sim

    # 2. All 5 circuit breakers
    clock_now = [0.0]
    eng = BudgetGuardEngine(
        GuardPolicy(name="self-test", max_usd=1.0, max_minutes=60.0, max_identical_calls=2, secret_mode="block"),
        clock=lambda: clock_now[0],
    )
    # Secret block
    try:
        eng.inspect_request({"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "sk-proj-1234567890abcdefghijklmnop"}]})
        raise AssertionError("Secret not blocked")
    except GuardTripError as e:
        assert e.http_status == 400 and e.code == "agentcost_secret_leak_blocked"

    # Loop block
    eng.inspect_request({"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "loop"}]})
    eng.inspect_request({"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "loop"}]})
    try:
        eng.inspect_request({"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "loop"}]})
        raise AssertionError("Loop not blocked")
    except GuardTripError as e:
        assert e.http_status == 429 and e.code == "agentcost_runaway_loop_detected"

    # Budget block
    eng.record_usage("gpt-6.3-astra", 100_000, 10_000, 0)  # $1.20 > $1.00
    try:
        eng.inspect_request({"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "new prompt"}]})
        raise AssertionError("Budget not enforced")
    except GuardTripError as e:
        assert e.http_status == 402 and e.code == "agentcost_budget_exceeded"

    # Duration kill switch
    eng.reset()
    clock_now[0] += 61 * 60
    try:
        eng.inspect_request({"model": "gpt-6.3-astra", "messages": [{"role": "user", "content": "late call"}]})
        raise AssertionError("Duration not enforced")
    except GuardTripError as e:
        assert e.http_status == 429 and e.code == "agentcost_max_duration_exceeded"

    # 3. Live mock proxy round-trip
    class MockUp(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or "0")
            self.rfile.read(ln)
            body = json.dumps({"usage": {"input_tokens": 100_000, "output_tokens": 10_000}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    up = HTTPServer(("127.0.0.1", 0), MockUp)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    prx_eng = BudgetGuardEngine(GuardPolicy(name="prx", max_usd=1.0, max_single_call_usd=5.0))
    prx = create_proxy_server("127.0.0.1", 0, f"http://127.0.0.1:{up.server_address[1]}", prx_eng)
    threading.Thread(target=prx.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{prx.server_address[1]}/v1/responses",
            data=json.dumps({"model": "gpt-6.3-astra", "input": "step 1"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=10) as r:
            assert r.status == 200 and float(r.headers["X-AgentCost-Call-USD"]) == 1.2
        try:
            opener.open(req, timeout=10)
            raise AssertionError("2nd call should trip 402")
        except urllib.error.HTTPError as exc:
            assert exc.code == 402
    finally:
        prx.shutdown()
        prx.server_close()
        up.shutdown()
        up.server_close()

    # 4. MCP stdio RPC
    res = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert len(res["result"]["tools"]) == 3

    print("AGENTCOST_GUARD_CORE_VERIFY: PASS (0 external dependencies)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
