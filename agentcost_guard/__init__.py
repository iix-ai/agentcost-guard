"""AgentCost Guard — Zero-dependency circuit breaker & budget firewall for AI agents."""

__version__ = "1.1.0"

from .guardrails import BudgetGuardEngine, GuardPolicy, GuardTripError, scan_and_redact_secrets
from .pricing import MODEL_PRICING, calculate_cost_usd, estimate_tokens, simulate_persistent_burn

__all__ = [
    "__version__",
    "BudgetGuardEngine",
    "GuardPolicy",
    "GuardTripError",
    "MODEL_PRICING",
    "calculate_cost_usd",
    "estimate_tokens",
    "scan_and_redact_secrets",
    "simulate_persistent_burn",
]
