"""Zero-dependency CLI entrypoint for AgentCost Guard."""
from __future__ import annotations

import argparse
import json
import sys

from .guardrails import BudgetGuardEngine, GuardPolicy
from .pricing import simulate_persistent_burn
from .proxy import create_proxy_server


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agentcost-guard",
        description="Zero-dependency circuit breaker & USD budget firewall for GPT-6.3 Astra Persistent Mode and AI agents.",
    )
    p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=4100, help="Listen port (default: 4100)")
    p.add_argument("--upstream", default="https://api.openai.com", help="Upstream LLM API base URL")
    p.add_argument("--name", default="local-agent", help="Policy / agent name")
    p.add_argument("--max-usd", type=float, default=10.0, help="Hard USD budget cap (0 = disabled)")
    p.add_argument("--max-single-call-usd", type=float, default=3.0, help="Max estimated USD for a single call")
    p.add_argument("--max-minutes", type=float, default=120.0, help="Max session duration in minutes (Persistent Mode kill-switch)")
    p.add_argument("--max-loops", type=int, default=5, help="Max identical prompts within loop window before halting")
    p.add_argument("--max-rpm", type=int, default=60, help="Max requests per minute")
    p.add_argument("--block-secrets", action="store_true", help="Block outbound calls containing leaked API keys/secrets")
    p.add_argument("--redact-secrets", action="store_true", help="Redact outbound secrets in-place instead of blocking")
    p.add_argument("--blocked-models", default="", help="Comma-separated model names/prefixes to block")
    p.add_argument("--webhook-url", default="", help="Optional Slack/Discord/JSON webhook URL for kill-switch alerts")
    p.add_argument("--db", default="", help="Optional SQLite ledger path for audit logging")
    p.add_argument("--simulate", action="store_true", help="Run a Persistent Mode burn simulation and exit")
    p.add_argument("--model", default="gpt-6.3-astra", help="Model for --simulate mode")
    p.add_argument("--hours", type=float, default=24.0, help="Hours for --simulate mode")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.simulate:
        res = simulate_persistent_burn(model=args.model, hours=args.hours, max_usd_cap=args.max_usd)
        print(json.dumps(res, indent=2))
        return 0

    secret_mode = "redact" if args.redact_secrets else ("block" if args.block_secrets else "off")
    policy = GuardPolicy(
        name=args.name,
        max_usd=args.max_usd,
        max_single_call_usd=args.max_single_call_usd,
        max_minutes=args.max_minutes,
        max_identical_calls=args.max_loops,
        max_rpm=args.max_rpm,
        secret_mode=secret_mode,
        blocked_models=[m.strip() for m in args.blocked_models.split(",") if m.strip()],
        webhook_url=args.webhook_url,
    )
    engine = BudgetGuardEngine(policy, db_path=args.db or None)
    srv = create_proxy_server(args.host, args.port, args.upstream, engine)
    print(
        f"AgentCost Guard listening on http://{args.host}:{args.port} -> {args.upstream}\n"
        f"  Policy: max_usd=${policy.max_usd:.2f} | max_minutes={policy.max_minutes}m | "
        f"max_loops={policy.max_identical_calls} | secrets={policy.secret_mode}\n"
        f"  Set OPENAI_BASE_URL=http://{args.host}:{args.port}/v1 (Status: http://{args.host}:{args.port}/guard/status)",
        flush=True,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nAgentCost Guard stopped cleanly.", file=sys.stderr)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
