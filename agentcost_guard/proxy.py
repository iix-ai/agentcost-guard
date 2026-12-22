"""Zero-dependency OpenAI/Responses/Anthropic drop-in HTTP circuit-breaker proxy."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

from .guardrails import BudgetGuardEngine, GuardPolicy, GuardTripError
from .pricing import estimate_tokens

FORWARDED_PATHS = (
    "/v1/chat/completions",
    "/v1/responses",
    "/v1/completions",
    "/v1/messages",
    "/v1/embeddings",
)


def extract_usage_from_response(data: Dict[str, Any]) -> Tuple[int, int, int]:
    """Parse OpenAI Chat, OpenAI Responses API (GPT-6.3 Astra), and Anthropic token usage."""
    usage = data.get("usage")
    if not isinstance(usage, dict):
        # OpenAI Responses API streaming final event may nest response.usage
        resp_obj = data.get("response")
        if isinstance(resp_obj, dict) and isinstance(resp_obj.get("usage"), dict):
            usage = resp_obj["usage"]
        else:
            return 0, 0, 0

    inp = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    cached = 0
    if isinstance(usage.get("prompt_tokens_details"), dict):
        cached = int(usage["prompt_tokens_details"].get("cached_tokens") or 0)
    elif isinstance(usage.get("input_tokens_details"), dict):
        cached = int(usage["input_tokens_details"].get("cached_tokens") or 0)
    elif usage.get("cache_read_input_tokens"):
        cached = int(usage.get("cache_read_input_tokens") or 0)
    return inp, out, cached


def create_proxy_server(
    host: str,
    port: int,
    upstream_base: str,
    engine: BudgetGuardEngine,
    upstream_timeout: int = 120,
) -> ThreadingHTTPServer:
    upstream_root = upstream_base.rstrip("/")

    class GuardProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # silence noisy default stderr
            return

        def _send_json(self, status: int, obj: Dict[str, Any], extra_headers: Optional[Dict[str, str]] = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-AgentCost-Guard", "active")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_text(self, status: int, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
            raw = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path in ("/guard/health", "/health"):
                self._send_json(200, {"status": "ok", "guard": "active", "spent_usd": round(engine.spent_usd, 6)})
                return
            if self.path == "/guard/status":
                self._send_json(200, engine.status())
                return
            if self.path == "/guard/export.csv":
                self._send_text(200, engine.export_csv(), "text/csv; charset=utf-8")
                return
            self._send_json(404, {"error": "Not found. Use /guard/status, /guard/export.csv, or POST /v1/chat/completions or /v1/responses."})

        def do_POST(self) -> None:
            if self.path == "/guard/reset":
                engine.reset()
                self._send_json(200, {"ok": True, "status": engine.status()})
                return

            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON body must be an object")
            except Exception as exc:
                self._send_json(400, {"error": {"message": f"Invalid JSON payload: {exc}", "code": "invalid_json"}})
                return

            try:
                checked_payload, meta = engine.inspect_request(payload, reserve=True)
            except GuardTripError as trip:
                self._send_json(
                    trip.http_status,
                    trip.to_openai_error(),
                    extra_headers={"X-AgentCost-Tripped": trip.code},
                )
                return

            res_id = meta.get("reservation_id")
            settled = False
            try:
                model = str(checked_payload.get("model") or meta.get("model") or "unknown")
                out_bytes = json.dumps(checked_payload).encode("utf-8")
                target_url = f"{upstream_root}{self.path}"

                fwd_headers: Dict[str, str] = {
                    "Content-Type": "application/json",
                    "User-Agent": "AgentCost-Guard/1.1",
                }
                for h in ("Authorization", "x-api-key", "anthropic-version", "anthropic-beta", "OpenAI-Organization", "OpenAI-Project"):
                    val = self.headers.get(h)
                    if val:
                        fwd_headers[h] = val

                req = urllib.request.Request(target_url, data=out_bytes, headers=fwd_headers, method="POST")
                up_host = (urllib.parse.urlparse(target_url).hostname or "").lower()
                opener = (
                    urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    if up_host in ("127.0.0.1", "localhost", "::1")
                    else urllib.request.build_opener()
                )
                try:
                    with opener.open(req, timeout=upstream_timeout) as up_resp:
                        status_code = up_resp.status
                        ctype = up_resp.headers.get("Content-Type", "application/json")
                        resp_body = up_resp.read()
                except urllib.error.HTTPError as exc:
                    err_bytes = exc.read()
                    self.send_response(exc.code)
                    self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
                    self.send_header("Content-Length", str(len(err_bytes)))
                    self.end_headers()
                    self.wfile.write(err_bytes)
                    return
                except Exception as exc:
                    self._send_json(502, {"error": {"message": f"Upstream connection error: {exc}", "code": "upstream_error"}})
                    return

                # Parse token usage from standard JSON or SSE stream chunks
                inp_tok = out_tok = cached_tok = 0
                if "text/event-stream" in ctype.lower():
                    for line in resp_body.decode("utf-8", "replace").splitlines():
                        if line.startswith("data:"):
                            chunk_s = line[5:].strip()
                            if not chunk_s or chunk_s == "[DONE]":
                                continue
                            try:
                                cj = json.loads(chunk_s)
                                i, o, c = extract_usage_from_response(cj)
                                if i or o:
                                    inp_tok, out_tok, cached_tok = i, o, c
                            except Exception:
                                pass
                else:
                    try:
                        rj = json.loads(resp_body.decode("utf-8", "replace"))
                        if isinstance(rj, dict):
                            inp_tok, out_tok, cached_tok = extract_usage_from_response(rj)
                    except Exception:
                        pass

                if inp_tok == 0 and out_tok == 0:
                    inp_tok = int(meta.get("estimated_input_tokens") or 0)
                    out_tok = estimate_tokens(resp_body.decode("utf-8", "ignore")[:20000])

                call_cost = engine.record_usage(model, inp_tok, out_tok, cached_tok, reservation_id=res_id)
                settled = True
                self.send_response(status_code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("X-AgentCost-Call-USD", f"{call_cost:.6f}")
                self.send_header("X-AgentCost-Spent-USD", f"{engine.spent_usd:.6f}")
                self.send_header("X-AgentCost-Reserved-USD", f"{engine.reserved_usd:.6f}")
                if meta.get("redacted_secrets"):
                    self.send_header("X-AgentCost-Secrets-Redacted", str(meta["redacted_secrets"]))
                self.end_headers()
                self.wfile.write(resp_body)
            finally:
                if not settled and res_id:
                    engine.release_reservation(res_id)

    return ThreadingHTTPServer((host, port), GuardProxyHandler)
