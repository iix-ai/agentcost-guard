# AgentCost Guard

[![AgentCost Guard Protected](https://guard.ii-x.com/api/v1/badge.svg?cap=25&mode=block)](https://guard.ii-x.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Dependencies: 0](https://img.shields.io/badge/runtime%20deps-0-10b981.svg)](#quick-start)

<a href="https://glama.ai/mcp/servers/iix-ai/agentcost-guard">
  <img width="380" height="200" src="https://glama.ai/mcp/servers/iix-ai/agentcost-guard/badge" alt="AgentCost Guard MCP server" />
</a>

**Zero-dependency open-source circuit breaker & USD budget firewall for GPT-6.3 Astra Persistent Mode, Codex, Claude Code, Gemini, and DeepSeek AI agents.**

OpenAI's **GPT-6.3 Astra** (`$8.00 / 1M` input, `$0.40 / 1M` cached, `$40.00 / 1M` output) and 24-hour **Persistent Mode** make autonomous engineering real — and make a single stuck retry loop capable of burning **$1,500–$5,000 overnight** before you wake up.

**AgentCost Guard** sits between your agent and the LLM API with **zero external runtime dependencies** (pure Python 3.9+ stdlib) and halts runaway spend deterministically before the next token leaves your machine.

- **Live Burn Simulator & Hosted Cloud Gateway**: [https://guard.ii-x.com](https://guard.ii-x.com)
- **VS Code Marketplace (Official)**: [IIXLab.agentcost-guard](https://marketplace.visualstudio.com/items?itemName=IIXLab.agentcost-guard)
- **Open VSX (Cursor / Windsurf / VSCodium)**: [iix-ai.agentcost-guard](https://open-vsx.org/extension/iix-ai/agentcost-guard)
- **Interactive API Docs**: [https://guard.ii-x.com/docs](https://guard.ii-x.com/docs)

---

## 5 Deterministic Circuit Breakers (Zero LLM Latency)

| Guardrail | What It Stops | Enforcement Action |
|---|---|---|
| **Hard USD Budget Cap + In-Flight Reservations (v1.1)** (`--max-usd`) | Overnight bill shock and concurrent SSE streaming races near the remaining budget across `/v1/responses`, `/v1/chat/completions`, `/v1/messages` | Reserves in-flight budget atomically under lock; halts with OpenAI-compatible `HTTP 402` (`agentcost_budget_exceeded` / `agentcost_inflight_budget_exhausted`) |
| **Persistent Mode TTL** (`--max-minutes`) | 24-hour autonomous tasks drifting beyond your intended window | Wall-clock kill switch (`HTTP 429`) |
| **Runaway Loop Detector** (`--max-loops`) | Agents retrying the same failing test/tool call in a tight error loop | SHA-256 60s sliding-window halt (`HTTP 429`) |
| **Single-Call Spike & Model Cap** | Accidental 500k-token context dumps or unapproved flagship models | Pre-flight block (`HTTP 402` / `403`) |
| **Outbound Secret Leak Guard** (`--block-secrets` / `--redact-secrets`) | Coding agents leaking `.env` keys (`sk-`, `sk-ant-`, `ghp_`, `AKIA`, Stripe/Creem, Apify, DB URIs, PEM keys) to LLM providers | Blocks (`HTTP 400`) or redacts inline (`[REDACTED:rule]`) |

---

## Quick Start (10 Seconds, Zero Dependencies)

```bash
pip install "git+https://github.com/iix-ai/agentcost-guard.git"

# Start local budget firewall on port 4100 ($10 hard cap, 2h max runtime, loop + secret guard)
agentcost-guard \
  --max-usd 10.00 \
  --max-minutes 120 \
  --max-loops 5 \
  --block-secrets \
  --db ./agent_ledger.db \
  --port 4100
```

Point **Claude Code** (Anthropic `/v1/messages`) at the local firewall with a hard USD cap and secret-leak blocker:

```bash
agentcost-guard \
  --upstream https://api.anthropic.com \
  --max-usd 10.00 \
  --max-minutes 120 \
  --max-loops 5 \
  --block-secrets \
  --db ./claude_code_ledger.db \
  --port 4100

export ANTHROPIC_BASE_URL=http://127.0.0.1:4100
claude
```

Or point any OpenAI SDK, Codex, LangGraph, CrewAI, or Responses API client at the proxy:

```bash
export OPENAI_BASE_URL=http://127.0.0.1:4100/v1
```

See [`docs/CLAUDE_CODE.md`](docs/CLAUDE_CODE.md) for dedicated Claude Code proxy, MCP (`claude mcp add`), and `.claude/settings.json` configurations.

Inspect live spend or export FinOps audit CSV at any time:

```bash
curl http://127.0.0.1:4100/guard/status
curl http://127.0.0.1:4100/guard/export.csv -o audit.csv
```

### Run an Offline Burn Simulation Immediately

```bash
agentcost-guard --simulate --model gpt-6.3-astra --hours 24 --max-usd 25
```

---

## MCP Server (Claude Desktop / Cursor / Windsurf)

`agentcost-guard` ships with a zero-dependency stdio MCP server (`agentcost-guard-mcp`) exposing `simulate_persistent_burn`, `scan_prompt_secrets`, and `list_model_pricing`:

```json
{
  "mcpServers": {
    "agentcost-guard": {
      "command": "agentcost-guard-mcp"
    }
  }
}
```

---

## Open-Core vs Pro / Cloud Team Plans

- **Open Source (MIT — `$0`)**: Full local proxy, all 5 circuit breakers, SQLite ledger, CSV export, and stdio MCP server.
- **Indie Pro (`$29` one-time)** & **Team Cloud Gateway (`$49/mo`)** & **Enterprise Docker OEM (`$199/mo`)**: Hosted team policies, real-time Slack/Discord/PagerDuty kill alerts, SOC2 audit retention, and custom rate cards at [https://guard.ii-x.com/#pricing](https://guard.ii-x.com/#pricing).

## License

MIT — see [LICENSE](LICENSE).
