# Using AgentCost Guard with Claude Code

`agentcost-guard` runs a zero-dependency local HTTP circuit-breaker proxy in front of Anthropic's `/v1/messages` API so long-running or autonomous **Claude Code** sessions cannot exceed a hard USD budget, spin in tight retry loops, or leak `.env` secrets to upstream APIs.

## 1. Hard USD Kill-Switch Proxy (`ANTHROPIC_BASE_URL`)

Start the local proxy pointing upstream to `https://api.anthropic.com`:

```bash
pip install "git+https://github.com/iix-ai/agentcost-guard.git"

agentcost-guard \
  --upstream https://api.anthropic.com \
  --max-usd 10.00 \
  --max-minutes 120 \
  --max-loops 5 \
  --block-secrets \
  --db ./claude_code_ledger.db \
  --port 4100
```

In the terminal where you launch Claude Code:

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:4100
claude
```

All `x-api-key`, `anthropic-version`, and `anthropic-beta` headers pass straight through to Anthropic while `agentcost-guard` tracks input, cache-read, and output tokens atomically (with in-flight reservations for concurrent streaming) and halts with `HTTP 402` once `--max-usd` is reached.

## 2. Inspect Live Spend & Export FinOps CSV

```bash
curl -s http://127.0.0.1:4100/guard/status
curl -s http://127.0.0.1:4100/guard/export.csv -o claude_code_spend.csv
```

## 3. Connect the MCP Server in Claude Code

### Local stdio MCP (zero network calls)

```bash
claude mcp add agentcost-guard -- agentcost-guard-mcp
```

### Remote Streamable HTTP MCP (zero install)

```bash
claude mcp add --transport http agentcost-guard https://guard.ii-x.com/mcp
```

Exposes `simulate_persistent_burn`, `scan_prompt_secrets`, and `list_model_pricing` directly inside Claude Code.

## 4. Secret Leak Protection (`--block-secrets` / `--redact-secrets`)

Before any request body leaves your machine, `agentcost-guard` scans for accidental `.env` credentials (`sk-ant-`, `sk-`, `ghp_`, `AKIA`, Stripe/Creem live keys, PEM private keys, and non-local database URIs) and either blocks the request (`HTTP 400`) or redacts matches inline.
