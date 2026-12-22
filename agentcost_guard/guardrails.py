"""Thread-safe AI Agent Circuit Breaker: Hard USD Cap, Persistent-Mode TTL, Loop & Secret Guard."""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import json
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from .pricing import calculate_cost_usd, estimate_tokens

# High-confidence outbound credential patterns (deterministic, zero false-positive noise)
SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("openai_api_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("anthropic_api_key", re.compile(r"\bsk-ant-(?:api\d{2}-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("stripe_or_creem_secret", re.compile(r"\b(?:rk_live_|sk_live_|creem_live_|whsec_)[A-Za-z0-9_-]{16,}\b")),
    ("apify_api_token", re.compile(r"\bapify_api_[A-Za-z0-9]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private_key_pem", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("db_password_uri", re.compile(r"\b(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:[^@\s]{6,}@")),
]


def scan_and_redact_secrets(payload_text: str) -> Tuple[List[Dict[str, str]], str]:
    """Detect high-confidence secrets in outbound prompt text and produce a safely redacted copy."""
    findings: List[Dict[str, str]] = []
    redacted = payload_text or ""
    for rule_name, pattern in SECRET_PATTERNS:
        matches = list(pattern.finditer(redacted))
        for m in matches:
            raw = m.group(0)
            masked = raw[:6] + "..." + raw[-4:] if len(raw) > 12 else "***"
            findings.append({"rule": rule_name, "preview": masked})
        if matches:
            redacted = pattern.sub(f"[REDACTED:{rule_name}]", redacted)
    return findings, redacted


class GuardTripError(Exception):
    """Raised whenever a circuit breaker blocks an outbound LLM request."""

    def __init__(self, code: str, message: str, http_status: int = 402, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.details = details or {}

    def to_openai_error(self) -> Dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": "agentcost_guard_circuit_breaker",
                "code": self.code,
                "guard_details": self.details,
            }
        }


@dataclass
class GuardPolicy:
    name: str = "default-agent"
    max_usd: float = 10.0
    max_single_call_usd: float = 3.0
    max_minutes: float = 120.0  # Kills runaway 24h Persistent Mode sessions
    max_identical_calls: int = 5
    loop_window_seconds: int = 60
    max_rpm: int = 60
    secret_mode: str = "block"  # "block" | "redact" | "off"
    blocked_models: List[str] = field(default_factory=list)
    webhook_url: str = ""
    reserve_inflight: bool = True
    inflight_output_tokens: int = 1024

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _is_safe_webhook_url(url: str) -> bool:
    """Prevent SSRF on outbound alert webhooks."""
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        if host in ("localhost", "metadata.google.internal") or host.endswith(".local"):
            return False
        for info in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80)):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except Exception:
        return False


class BudgetGuardEngine:
    """Stateful circuit-breaker engine enforcing budget, duration, loop, model, and secret rules."""

    def __init__(self, policy: GuardPolicy, db_path: Optional[str] = None, clock=None):
        self.policy = policy
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic
        self.started_mono: float = self._clock()
        self.started_at_utc: str = datetime.now(timezone.utc).isoformat()
        self.spent_usd: float = 0.0
        self.reserved_usd: float = 0.0
        self._inflight: Dict[str, float] = {}
        self.total_requests: int = 0
        self.blocked_requests: int = 0
        self.redacted_requests: int = 0
        self.total_input_tokens: int = 0
        self.total_output_tokens: int = 0
        self.total_cached_tokens: int = 0
        self.tripped_reason: Optional[str] = None
        self._recent_timestamps: Deque[float] = deque()
        self._recent_hashes: Deque[Tuple[float, str]] = deque()
        self._events: List[Dict[str, Any]] = []
        self._db_path = db_path
        if db_path:
            self._init_db(db_path)

    def _init_db(self, db_path: str) -> None:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS guard_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    policy_name TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT,
                    input_tokens INTEGER DEFAULT 0,
                    cached_tokens INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    cost_usd REAL DEFAULT 0.0,
                    cumulative_usd REAL DEFAULT 0.0
                )
                """
            )

    def _record_event(
        self,
        model: str,
        status: str,
        reason: str = "",
        inp: int = 0,
        cached: int = 0,
        out: int = 0,
        cost: float = 0.0,
    ) -> None:
        ev = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "policy_name": self.policy.name,
            "model": model,
            "status": status,
            "reason": reason,
            "input_tokens": inp,
            "cached_tokens": cached,
            "output_tokens": out,
            "cost_usd": round(cost, 6),
            "cumulative_usd": round(self.spent_usd, 6),
        }
        self._events.append(ev)
        if len(self._events) > 500:
            self._events = self._events[-500:]
        if self._db_path:
            try:
                with sqlite3.connect(self._db_path) as conn:
                    conn.execute(
                        """
                        INSERT INTO guard_ledger
                        (ts_utc, policy_name, model, status, reason, input_tokens, cached_tokens, output_tokens, cost_usd, cumulative_usd)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ev["ts_utc"], ev["policy_name"], ev["model"], ev["status"], ev["reason"],
                            ev["input_tokens"], ev["cached_tokens"], ev["output_tokens"],
                            ev["cost_usd"], ev["cumulative_usd"],
                        ),
                    )
            except Exception:
                pass

    def _fire_webhook_async(self, code: str, message: str, details: Dict[str, Any]) -> None:
        url = (self.policy.webhook_url or "").strip()
        if not url or not _is_safe_webhook_url(url):
            return

        def _send() -> None:
            payload = {
                "text": f"[AgentCost Guard TRIPPED] {self.policy.name}: {code} — {message}",
                "content": f"[AgentCost Guard TRIPPED] {self.policy.name}: {code} — {message}",
                "policy": self.policy.name,
                "code": code,
                "message": message,
                "details": details,
                "ts_utc": datetime.now(timezone.utc).isoformat(),
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "AgentCost-Guard/1.0"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req, timeout=8)
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()

    def _extract_prompt_text(self, payload: Dict[str, Any]) -> str:
        parts: List[str] = []
        if isinstance(payload.get("messages"), list):
            for m in payload["messages"]:
                if isinstance(m, dict):
                    c = m.get("content")
                    parts.append(c if isinstance(c, str) else json.dumps(c, sort_keys=True))
        if payload.get("input") is not None:
            inp = payload["input"]
            parts.append(inp if isinstance(inp, str) else json.dumps(inp, sort_keys=True))
        if isinstance(payload.get("system"), str):
            parts.append(payload["system"])
        if isinstance(payload.get("prompt"), str):
            parts.append(payload["prompt"])
        return "\n".join(parts)

    def _redact_payload_obj(self, obj: Any) -> Tuple[Any, int]:
        """Recursively redact strings inside a parsed JSON payload."""
        count = 0
        if isinstance(obj, str):
            findings, cleaned = scan_and_redact_secrets(obj)
            return cleaned, len(findings)
        if isinstance(obj, list):
            out = []
            for item in obj:
                c_item, n = self._redact_payload_obj(item)
                out.append(c_item)
                count += n
            return out, count
        if isinstance(obj, dict):
            out_d = {}
            for k, v in obj.items():
                c_v, n = self._redact_payload_obj(v)
                out_d[k] = c_v
                count += n
            return out_d, count
        return obj, 0

    def inspect_request(
        self, payload: Dict[str, Any], *, reserve: bool = False
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Run all 5 deterministic pre-flight circuit breakers before forwarding to the LLM API.

        When reserve=True (used by the HTTP proxy), atomically reserves worst-case in-flight USD
        under self._lock so simultaneous streaming requests near the remaining budget cannot
        race past max_usd before final usage arrives.
        """
        model = str(payload.get("model") or "unknown").strip()
        prompt_text = self._extract_prompt_text(payload)
        now = self._clock()

        with self._lock:
            # 1. Persistent-Mode Max Duration Kill Switch
            elapsed_min = (now - self.started_mono) / 60.0
            if self.policy.max_minutes > 0 and elapsed_min > self.policy.max_minutes:
                self.blocked_requests += 1
                msg = (
                    f"Persistent-mode duration cap exceeded ({elapsed_min:.1f}m > "
                    f"{self.policy.max_minutes:.1f}m limit). Reset guard to resume."
                )
                self.tripped_reason = "agentcost_max_duration_exceeded"
                details = {"elapsed_minutes": round(elapsed_min, 2), "max_minutes": self.policy.max_minutes}
                self._record_event(model, "BLOCKED", self.tripped_reason)
                self._fire_webhook_async(self.tripped_reason, msg, details)
                raise GuardTripError(self.tripped_reason, msg, http_status=429, details=details)

            # 2. Blocked model check
            blocked_lower = {m.strip().lower() for m in self.policy.blocked_models if m.strip()}
            if model.lower() in blocked_lower or any(model.lower().startswith(b) for b in blocked_lower):
                self.blocked_requests += 1
                msg = f"Model '{model}' is blocked by guardrail policy '{self.policy.name}'."
                details = {"model": model, "blocked_models": self.policy.blocked_models}
                self._record_event(model, "BLOCKED", "agentcost_model_blocked")
                raise GuardTripError("agentcost_model_blocked", msg, http_status=403, details=details)

            # 3. Hard USD Budget Cap + Concurrent In-Flight Streaming Reservation check
            est_in = estimate_tokens(prompt_text)
            explicit_out = payload.get("max_tokens") or payload.get("max_completion_tokens") or payload.get("max_output_tokens")
            est_out = int(explicit_out or self.policy.inflight_output_tokens or 1024)
            est_out = min(max(est_out, 64), 16384)
            est_call_usd = calculate_cost_usd(model, est_in, est_out, cached_input_tokens=0)
            effective_spent = self.spent_usd + self.reserved_usd

            if self.policy.max_usd > 0 and effective_spent >= self.policy.max_usd:
                self.blocked_requests += 1
                code = "agentcost_inflight_budget_exhausted" if self.spent_usd < self.policy.max_usd else "agentcost_budget_exceeded"
                msg = (
                    f"Hard USD budget cap reached (spent=${self.spent_usd:.4f}, reserved=${self.reserved_usd:.4f}, "
                    f"cap=${self.policy.max_usd:.2f}). Outbound agent request halted before incurring further spend."
                )
                if self.spent_usd >= self.policy.max_usd:
                    self.tripped_reason = "agentcost_budget_exceeded"
                details = {
                    "spent_usd": round(self.spent_usd, 6),
                    "reserved_usd": round(self.reserved_usd, 6),
                    "inflight_requests": len(self._inflight),
                    "max_usd": self.policy.max_usd,
                }
                self._record_event(model, "BLOCKED", code)
                self._fire_webhook_async(code, msg, details)
                raise GuardTripError(code, msg, http_status=402, details=details)

            if self.policy.max_single_call_usd > 0 and est_call_usd > self.policy.max_single_call_usd:
                self.blocked_requests += 1
                msg = (
                    f"Estimated single-call cost (${est_call_usd:.4f}) exceeds max_single_call_usd "
                    f"(${self.policy.max_single_call_usd:.2f}) for model '{model}'."
                )
                details = {
                    "estimated_call_usd": round(est_call_usd, 6),
                    "max_single_call_usd": self.policy.max_single_call_usd,
                    "estimated_input_tokens": est_in,
                }
                self._record_event(model, "BLOCKED", "agentcost_single_call_cap_exceeded")
                self._fire_webhook_async("agentcost_single_call_cap_exceeded", msg, details)
                raise GuardTripError("agentcost_single_call_cap_exceeded", msg, http_status=402, details=details)

            reserve_usd = 0.0
            if reserve and self.policy.reserve_inflight and self.policy.max_usd > 0:
                reserve_out = min(est_out, 4096) if explicit_out is None else est_out
                reserve_usd = calculate_cost_usd(model, est_in, reserve_out, cached_input_tokens=0)
                if self.policy.max_single_call_usd > 0:
                    reserve_usd = min(reserve_usd, self.policy.max_single_call_usd)
                if effective_spent + reserve_usd > self.policy.max_usd and (len(self._inflight) > 0 or self.spent_usd > 0):
                    self.blocked_requests += 1
                    msg = (
                        f"Insufficient unreserved budget for concurrent request "
                        f"(spent=${self.spent_usd:.4f} + reserved=${self.reserved_usd:.4f} + "
                        f"est_call=${reserve_usd:.4f} > cap=${self.policy.max_usd:.2f})."
                    )
                    details = {
                        "spent_usd": round(self.spent_usd, 6),
                        "reserved_usd": round(self.reserved_usd, 6),
                        "requested_reserve_usd": round(reserve_usd, 6),
                        "remaining_unreserved_usd": round(max(0.0, self.policy.max_usd - effective_spent), 6),
                        "inflight_requests": len(self._inflight),
                        "max_usd": self.policy.max_usd,
                    }
                    self._record_event(model, "BLOCKED", "agentcost_inflight_budget_exhausted")
                    self._fire_webhook_async("agentcost_inflight_budget_exhausted", msg, details)
                    raise GuardTripError("agentcost_inflight_budget_exhausted", msg, http_status=402, details=details)

            # 4. Rate Limit (RPM) + Runaway Identical Loop Detector
            while self._recent_timestamps and (now - self._recent_timestamps[0]) > 60.0:
                self._recent_timestamps.popleft()
            if self.policy.max_rpm > 0 and len(self._recent_timestamps) >= self.policy.max_rpm:
                self.blocked_requests += 1
                msg = f"Rate limit tripped ({len(self._recent_timestamps)} requests in 60s; limit={self.policy.max_rpm} RPM)."
                details = {"rpm_current": len(self._recent_timestamps), "max_rpm": self.policy.max_rpm}
                self._record_event(model, "BLOCKED", "agentcost_rpm_exceeded")
                raise GuardTripError("agentcost_rpm_exceeded", msg, http_status=429, details=details)

            win = max(5, int(self.policy.loop_window_seconds))
            while self._recent_hashes and (now - self._recent_hashes[0][0]) > win:
                self._recent_hashes.popleft()
            sig = hashlib.sha256(f"{model}|{prompt_text.strip()}".encode("utf-8", "ignore")).hexdigest()[:24]
            same_count = sum(1 for _, h in self._recent_hashes if h == sig)
            if self.policy.max_identical_calls > 0 and same_count >= self.policy.max_identical_calls:
                self.blocked_requests += 1
                msg = (
                    f"Runaway agent loop detected: identical prompt sent {same_count + 1} times within {win}s "
                    f"(limit={self.policy.max_identical_calls})."
                )
                self.tripped_reason = "agentcost_runaway_loop_detected"
                details = {"identical_count": same_count + 1, "window_seconds": win, "signature": sig}
                self._record_event(model, "BLOCKED", self.tripped_reason)
                self._fire_webhook_async(self.tripped_reason, msg, details)
                raise GuardTripError(self.tripped_reason, msg, http_status=429, details=details)

            # 5. Outbound Secret Leak Guard (block or redact)
            secret_mode = (self.policy.secret_mode or "block").lower()
            redacted_count = 0
            final_payload = payload
            if secret_mode in ("block", "redact"):
                findings, _ = scan_and_redact_secrets(prompt_text)
                if findings:
                    if secret_mode == "block":
                        self.blocked_requests += 1
                        rules = sorted({f["rule"] for f in findings})
                        msg = f"Outbound secret leak blocked before reaching {model}: detected {', '.join(rules)}."
                        details = {"findings": findings[:5], "rules": rules}
                        self._record_event(model, "BLOCKED", "agentcost_secret_leak_blocked")
                        self._fire_webhook_async("agentcost_secret_leak_blocked", msg, details)
                        raise GuardTripError("agentcost_secret_leak_blocked", msg, http_status=400, details=details)
                    else:
                        final_payload, redacted_count = self._redact_payload_obj(payload)
                        self.redacted_requests += 1

            res_id: Optional[str] = None
            if reserve and self.policy.reserve_inflight and reserve_usd > 0:
                res_id = uuid.uuid4().hex[:16]
                self._inflight[res_id] = reserve_usd
                self.reserved_usd = round(sum(self._inflight.values()), 8)

            self._recent_timestamps.append(now)
            self._recent_hashes.append((now, sig))
            self.total_requests += 1

        return final_payload, {
            "model": model,
            "estimated_input_tokens": est_in,
            "redacted_secrets": redacted_count,
            "reservation_id": res_id,
            "reserved_usd": round(reserve_usd, 6),
        }

    def release_reservation(self, reservation_id: Optional[str]) -> float:
        """Release an in-flight budget reservation (e.g., on upstream failure or disconnect)."""
        if not reservation_id:
            return 0.0
        with self._lock:
            released = self._inflight.pop(reservation_id, 0.0)
            self.reserved_usd = round(sum(self._inflight.values()), 8)
            return released

    def record_usage(
        self,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
        reservation_id: Optional[str] = None,
    ) -> float:
        """Atomically settle any in-flight reservation and record actual billed token usage."""
        cost = calculate_cost_usd(model, input_tokens, output_tokens, cached_input_tokens)
        with self._lock:
            if reservation_id:
                self._inflight.pop(reservation_id, None)
                self.reserved_usd = round(sum(self._inflight.values()), 8)
            self.spent_usd += cost
            self.total_input_tokens += max(0, int(input_tokens))
            self.total_output_tokens += max(0, int(output_tokens))
            self.total_cached_tokens += max(0, int(cached_input_tokens))
            self._record_event(
                model=model,
                status="ALLOWED",
                inp=input_tokens,
                cached=cached_input_tokens,
                out=output_tokens,
                cost=cost,
            )
            if self.policy.max_usd > 0 and self.spent_usd >= self.policy.max_usd:
                self.tripped_reason = "agentcost_budget_exceeded"
                self._fire_webhook_async(
                    "agentcost_budget_exceeded",
                    f"Budget cap ${self.policy.max_usd:.2f} reached (spent ${self.spent_usd:.4f}). Next request will halt.",
                    {"spent_usd": round(self.spent_usd, 6), "max_usd": self.policy.max_usd},
                )
        return cost

    def reset(self) -> None:
        with self._lock:
            self.started_mono = self._clock()
            self.started_at_utc = datetime.now(timezone.utc).isoformat()
            self.spent_usd = 0.0
            self.reserved_usd = 0.0
            self._inflight.clear()
            self.tripped_reason = None
            self._recent_timestamps.clear()
            self._recent_hashes.clear()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            elapsed_min = round((self._clock() - self.started_mono) / 60.0, 2)
            effective = self.spent_usd + self.reserved_usd
            rem = max(0.0, self.policy.max_usd - effective) if self.policy.max_usd > 0 else None
            pct = round(100.0 * self.spent_usd / self.policy.max_usd, 2) if self.policy.max_usd > 0 else 0.0
            return {
                "policy": self.policy.to_dict(),
                "started_at_utc": self.started_at_utc,
                "elapsed_minutes": elapsed_min,
                "spent_usd": round(self.spent_usd, 6),
                "reserved_usd": round(self.reserved_usd, 6),
                "effective_spent_usd": round(effective, 6),
                "inflight_requests": len(self._inflight),
                "remaining_usd": round(rem, 6) if rem is not None else None,
                "budget_used_pct": pct,
                "tripped": self.tripped_reason is not None,
                "tripped_reason": self.tripped_reason,
                "total_requests": self.total_requests,
                "blocked_requests": self.blocked_requests,
                "redacted_requests": self.redacted_requests,
                "tokens": {
                    "input": self.total_input_tokens,
                    "cached_input": self.total_cached_tokens,
                    "output": self.total_output_tokens,
                },
                "recent_events": self._events[-20:],
            }

    def export_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "ts_utc", "policy_name", "model", "status", "reason",
            "input_tokens", "cached_tokens", "output_tokens", "cost_usd", "cumulative_usd",
        ])
        with self._lock:
            for ev in self._events:
                writer.writerow([
                    ev["ts_utc"], ev["policy_name"], ev["model"], ev["status"], ev["reason"],
                    ev["input_tokens"], ev["cached_tokens"], ev["output_tokens"],
                    ev["cost_usd"], ev["cumulative_usd"],
                ])
        return buf.getvalue()
