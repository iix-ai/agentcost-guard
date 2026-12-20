"""Zero-dependency stdio JSON-RPC 2.0 MCP Server for AgentCost Guard."""
from __future__ import annotations

import json
import sys
from typing import Any, Dict

from . import __version__
from .guardrails import scan_and_redact_secrets
from .pricing import MODEL_PRICING, calculate_cost_usd, estimate_tokens, simulate_persistent_burn

TOOLS = [
    {
        "name": "simulate_persistent_burn",
        "description": "Simulate worst-case overnight burn for GPT-6.3 Astra Persistent Mode (or Claude/Gemini/DeepSeek) and generate an exact circuit-breaker budget policy.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {"type": "string", "default": "gpt-6.3-astra"},
                "hours": {"type": "number", "default": 24},
                "calls_per_hour": {"type": "integer", "default": 60},
                "avg_input_tokens": {"type": "integer", "default": 45000},
                "avg_output_tokens": {"type": "integer", "default": 3500},
                "cache_hit_rate": {"type": "number", "default": 0.65},
                "max_usd_cap": {"type": "number", "default": 25.0},
            },
        },
    },
    {
        "name": "scan_prompt_secrets",
        "description": "Deterministically scan an outbound AI agent prompt for leaked OpenAI, Anthropic, GitHub, AWS, Stripe, Creem, Apify, DB password, or PEM private key secrets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "model": {"type": "string", "default": "gpt-6.3-astra"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "list_model_pricing",
        "description": "Return the built-in 2026-2027 deterministic pricing table (input, cached input, output USD per 1M tokens) for GPT-6.3 Astra, Claude 4, Gemini, and DeepSeek.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def handle_rpc(msg: Dict[str, Any]) -> Dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agentcost-guard-mcp", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        if name == "simulate_persistent_burn":
            out = simulate_persistent_burn(
                model=str(args.get("model", "gpt-6.3-astra")),
                hours=float(args.get("hours", 24)),
                calls_per_hour=int(args.get("calls_per_hour", 60)),
                avg_input_tokens=int(args.get("avg_input_tokens", 45000)),
                avg_output_tokens=int(args.get("avg_output_tokens", 3500)),
                cache_hit_rate=float(args.get("cache_hit_rate", 0.65)),
                max_usd_cap=float(args.get("max_usd_cap", 25.0)),
            )
        elif name == "scan_prompt_secrets":
            txt = str(args.get("text", ""))
            model = str(args.get("model", "gpt-6.3-astra"))
            findings, redacted = scan_and_redact_secrets(txt)
            toks = estimate_tokens(txt)
            out = {
                "safe": len(findings) == 0,
                "secret_count": len(findings),
                "findings": findings,
                "estimated_input_tokens": toks,
                "estimated_input_cost_usd": calculate_cost_usd(model, toks, 0, 0),
                "redacted_preview": redacted[:500],
                "cloud_dashboard": "https://guard.ii-x.com",
            }
        elif name == "list_model_pricing":
            out = {"models": MODEL_PRICING, "simulator_url": "https://guard.ii-x.com"}
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]},
        }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            resp = handle_rpc(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
