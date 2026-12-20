"""Deterministic 2026-2027 LLM pricing table & Persistent Mode burn simulator (zero dependencies)."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Optional

# Prices in USD per 1,000,000 tokens: (input_per_m, cached_input_per_m, output_per_m, provider)
MODEL_PRICING: Dict[str, Dict[str, Any]] = {
    "gpt-6.3-astra": {
        "provider": "OpenAI",
        "label": "GPT-6.3 Astra (Persistent Mode Flagship)",
        "input_per_m": 8.00,
        "cached_input_per_m": 0.40,
        "output_per_m": 40.00,
        "context_window": 1000000,
    },
    "gpt-6.3-astra-fast": {
        "provider": "OpenAI",
        "label": "GPT-6.3 Astra Fast",
        "input_per_m": 12.00,
        "cached_input_per_m": 0.60,
        "output_per_m": 60.00,
        "context_window": 1000000,
    },
    "gpt-6.2-astra": {
        "provider": "OpenAI",
        "label": "GPT-6.2 Astra",
        "input_per_m": 6.00,
        "cached_input_per_m": 0.30,
        "output_per_m": 30.00,
        "context_window": 1000000,
    },
    "gpt-5": {
        "provider": "OpenAI",
        "label": "GPT-5",
        "input_per_m": 2.50,
        "cached_input_per_m": 0.25,
        "output_per_m": 10.00,
        "context_window": 400000,
    },
    "gpt-5-mini": {
        "provider": "OpenAI",
        "label": "GPT-5 Mini",
        "input_per_m": 0.30,
        "cached_input_per_m": 0.03,
        "output_per_m": 1.20,
        "context_window": 400000,
    },
    "o3": {
        "provider": "OpenAI",
        "label": "OpenAI o3",
        "input_per_m": 2.00,
        "cached_input_per_m": 0.50,
        "output_per_m": 8.00,
        "context_window": 200000,
    },
    "o4-mini": {
        "provider": "OpenAI",
        "label": "OpenAI o4-mini",
        "input_per_m": 1.10,
        "cached_input_per_m": 0.275,
        "output_per_m": 4.40,
        "context_window": 200000,
    },
    "gpt-4o": {
        "provider": "OpenAI",
        "label": "GPT-4o",
        "input_per_m": 2.50,
        "cached_input_per_m": 1.25,
        "output_per_m": 10.00,
        "context_window": 128000,
    },
    "gpt-4o-mini": {
        "provider": "OpenAI",
        "label": "GPT-4o Mini",
        "input_per_m": 0.15,
        "cached_input_per_m": 0.075,
        "output_per_m": 0.60,
        "context_window": 128000,
    },
    "claude-opus-4-1": {
        "provider": "Anthropic",
        "label": "Claude Opus 4.1",
        "input_per_m": 15.00,
        "cached_input_per_m": 1.50,
        "output_per_m": 75.00,
        "context_window": 200000,
    },
    "claude-sonnet-4-5": {
        "provider": "Anthropic",
        "label": "Claude Sonnet 4.5",
        "input_per_m": 3.00,
        "cached_input_per_m": 0.30,
        "output_per_m": 15.00,
        "context_window": 200000,
    },
    "claude-3-7-sonnet": {
        "provider": "Anthropic",
        "label": "Claude 3.7 Sonnet",
        "input_per_m": 3.00,
        "cached_input_per_m": 0.30,
        "output_per_m": 15.00,
        "context_window": 200000,
    },
    "claude-3-5-haiku": {
        "provider": "Anthropic",
        "label": "Claude 3.5 Haiku",
        "input_per_m": 0.80,
        "cached_input_per_m": 0.08,
        "output_per_m": 4.00,
        "context_window": 200000,
    },
    "gemini-2.5-pro": {
        "provider": "Google",
        "label": "Gemini 2.5 Pro",
        "input_per_m": 1.25,
        "cached_input_per_m": 0.31,
        "output_per_m": 10.00,
        "context_window": 1000000,
    },
    "gemini-2.5-flash": {
        "provider": "Google",
        "label": "Gemini 2.5 Flash",
        "input_per_m": 0.15,
        "cached_input_per_m": 0.0375,
        "output_per_m": 0.60,
        "context_window": 1000000,
    },
    "deepseek-v4-pro": {
        "provider": "DeepSeek",
        "label": "DeepSeek V4 Pro",
        "input_per_m": 0.55,
        "cached_input_per_m": 0.14,
        "output_per_m": 2.19,
        "context_window": 1000000,
    },
    "deepseek-reasoner": {
        "provider": "DeepSeek",
        "label": "DeepSeek Reasoner (R1)",
        "input_per_m": 0.55,
        "cached_input_per_m": 0.14,
        "output_per_m": 2.19,
        "context_window": 128000,
    },
}

DEFAULT_FALLBACK_RATE = {
    "provider": "Custom",
    "label": "Default Fallback Model",
    "input_per_m": 5.00,
    "cached_input_per_m": 0.50,
    "output_per_m": 20.00,
    "context_window": 128000,
}


def resolve_model_rate(model: str, custom_rates: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Resolve pricing record by exact match, provider-stripped match, or longest prefix."""
    raw = (model or "").strip().lower()
    cleaned = raw.split("/", 1)[-1] if "/" in raw else raw

    catalog = dict(MODEL_PRICING)
    if custom_rates:
        for k, v in custom_rates.items():
            catalog[k.strip().lower()] = v

    if cleaned in catalog:
        return {"model_key": cleaned, **catalog[cleaned]}

    # Longest prefix match (e.g. gpt-6.3-astra-2026-12-11 -> gpt-6.3-astra)
    best_key = ""
    for k in catalog:
        if cleaned.startswith(k) and len(k) > len(best_key):
            best_key = k
    if best_key:
        return {"model_key": best_key, **catalog[best_key]}

    # Substring fallback for dated/aliased names
    for k in sorted(catalog.keys(), key=len, reverse=True):
        if k in cleaned:
            return {"model_key": k, **catalog[k]}

    return {"model_key": cleaned or "unknown", **DEFAULT_FALLBACK_RATE}


def estimate_tokens(text: str) -> int:
    """Fast deterministic token estimator (~4 chars/token for ASCII, ~1.5 chars for multibyte)."""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    est = (ascii_chars / 4.0) + (non_ascii / 1.5)
    return max(1, int(round(est)))


def calculate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
    custom_rates: Optional[Dict[str, Dict[str, Any]]] = None,
) -> float:
    """Calculate exact USD cost using Decimal arithmetic (6 decimal precision)."""
    rate = resolve_model_rate(model, custom_rates=custom_rates)
    inp = max(0, int(input_tokens or 0))
    cached = max(0, min(inp, int(cached_input_tokens or 0)))
    uncached = inp - cached
    out = max(0, int(output_tokens or 0))

    million = Decimal("1000000")
    cost = (
        (Decimal(uncached) * Decimal(str(rate["input_per_m"])) / million)
        + (Decimal(cached) * Decimal(str(rate["cached_input_per_m"])) / million)
        + (Decimal(out) * Decimal(str(rate["output_per_m"])) / million)
    )
    return float(cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))


def simulate_persistent_burn(
    model: str = "gpt-6.3-astra",
    hours: float = 24.0,
    calls_per_hour: int = 60,
    avg_input_tokens: int = 45000,
    avg_output_tokens: int = 3500,
    cache_hit_rate: float = 0.65,
    max_usd_cap: float = 25.0,
    runaway_multiplier: float = 4.0,
) -> Dict[str, Any]:
    """Model normal vs runaway overnight agent burn and quantify circuit-breaker savings."""
    hours = max(0.25, min(168.0, float(hours)))
    calls_per_hour = max(1, min(3600, int(calls_per_hour)))
    avg_input_tokens = max(100, min(1000000, int(avg_input_tokens)))
    avg_output_tokens = max(50, min(200000, int(avg_output_tokens)))
    cache_hit_rate = max(0.0, min(0.99, float(cache_hit_rate)))
    max_usd_cap = max(0.50, min(100000.0, float(max_usd_cap)))
    runaway_multiplier = max(1.5, min(20.0, float(runaway_multiplier)))

    rate = resolve_model_rate(model)
    cached_tok = int(round(avg_input_tokens * cache_hit_rate))
    cost_per_call = calculate_cost_usd(model, avg_input_tokens, avg_output_tokens, cached_tok)
    # In a runaway loop, cache often busts or context balloons -> lower effective cache (20%) + 1.5x output
    runaway_cached = int(round(avg_input_tokens * min(cache_hit_rate, 0.20)))
    runaway_call_cost = calculate_cost_usd(
        model,
        min(int(avg_input_tokens * 1.5), int(rate.get("context_window", 1000000))),
        int(avg_output_tokens * 1.5),
        runaway_cached,
    )

    total_calls = int(round(hours * calls_per_hour))
    normal_total_usd = round(cost_per_call * total_calls, 2)
    runaway_calls = int(round(total_calls * runaway_multiplier))
    runaway_total_usd = round(runaway_call_cost * runaway_calls, 2)

    hourly_normal = cost_per_call * calls_per_hour
    hourly_runaway = runaway_call_cost * calls_per_hour * runaway_multiplier

    trip_hour_normal = round(max_usd_cap / hourly_normal, 2) if hourly_normal > 0 else None
    trip_hour_runaway = round(max_usd_cap / hourly_runaway, 2) if hourly_runaway > 0 else None

    protected_usd = min(runaway_total_usd, round(max_usd_cap, 2))
    usd_saved_runaway = round(max(0.0, runaway_total_usd - protected_usd), 2)

    if runaway_total_usd >= 1000:
        risk_level = "CRITICAL"
    elif runaway_total_usd >= 200:
        risk_level = "HIGH"
    elif runaway_total_usd >= 50:
        risk_level = "ELEVATED"
    else:
        risk_level = "LOW"

    return {
        "model": rate["model_key"],
        "label": rate["label"],
        "provider": rate["provider"],
        "rates_per_1m_usd": {
            "input": rate["input_per_m"],
            "cached_input": rate["cached_input_per_m"],
            "output": rate["output_per_m"],
        },
        "inputs": {
            "hours": hours,
            "calls_per_hour": calls_per_hour,
            "avg_input_tokens": avg_input_tokens,
            "avg_output_tokens": avg_output_tokens,
            "cache_hit_rate": cache_hit_rate,
            "max_usd_cap": max_usd_cap,
            "runaway_multiplier": runaway_multiplier,
        },
        "cost_per_call_usd": round(cost_per_call, 5),
        "hourly_burn_usd": round(hourly_normal, 2),
        "normal_session_usd": normal_total_usd,
        "runaway_worst_case_usd": runaway_total_usd,
        "protected_max_usd": protected_usd,
        "usd_saved_on_runaway": usd_saved_runaway,
        "trip_hour_normal": trip_hour_normal if (trip_hour_normal and trip_hour_normal <= hours) else None,
        "trip_hour_runaway": trip_hour_runaway if (trip_hour_runaway and trip_hour_runaway <= hours) else None,
        "risk_level": risk_level,
        "cli_command": (
            f"agentcost-guard --max-usd {max_usd_cap:.2f} "
            f"--max-minutes {int(round(hours * 60))} --max-loops 5 --block-secrets --port 4100"
        ),
    }
