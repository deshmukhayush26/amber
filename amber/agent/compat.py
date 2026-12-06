"""Planner for any OpenAI-compatible chat endpoint with tool calling.

Lets Amber run on free tiers (for example Google's Gemini API) instead of a paid Anthropic key.
Amber stores conversations in Anthropic's block format; this module translates to and from the
OpenAI chat-completions format on every call.

    AMBER_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
    AMBER_API_KEY=<your key>
    AMBER_MODEL=<a model that supports function calling>
"""
from __future__ import annotations

import json
import os
import time
import uuid
from typing import Callable

from .planner import SYSTEM_PROMPT, Turn

RETRY_STATUS = {429, 500, 502, 503, 504}
_DROP_KEYS = {"additionalProperties", "pattern"}  # not accepted by every provider; Amber validates arguments itself


def clean_schema(node):
    """Recursively remove JSON-Schema keywords some providers reject."""
    if isinstance(node, dict):
        return {k: clean_schema(v) for k, v in node.items() if k not in _DROP_KEYS}
    if isinstance(node, list):
        return [clean_schema(x) for x in node]
    return node


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": clean_schema(t["input_schema"])}} for t in tools]


def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        if m["role"] == "user":
            if isinstance(m["content"], str):
                out.append({"role": "user", "content": m["content"]})
                continue
            for b in m["content"]:
                if b["type"] == "tool_result":
                    out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": b["content"]})
                elif b["type"] == "text":
                    out.append({"role": "user", "content": b["text"]})
        else:
            text = "".join(b["text"] for b in m["content"] if b["type"] == "text")
            calls = []
            for b in m["content"]:
                if b["type"] == "tool_use":
                    call = {"id": b["id"], "type": "function",
                            "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                    if b.get("extra_content"):  # e.g. Gemini "thought signatures" must be echoed back
                        call["extra_content"] = b["extra_content"]
                    calls.append(call)
            msg: dict = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
    return out


def from_openai_message(msg: dict) -> list[dict]:
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    blocks: list[dict] = []
    if content and content.strip():
        blocks.append({"type": "text", "text": content})
    used: set[str] = set()
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", {})
        try:
            args = json.loads(fn.get("arguments") or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments are not an object")
        except ValueError:
            args = {"_unparsed_arguments": str(fn.get("arguments"))[:500]}
        cid = tc.get("id")
        if not cid or cid in used:
            cid = f"call_{uuid.uuid4().hex[:12]}"
        used.add(cid)
        block = {"type": "tool_use", "id": cid, "name": fn.get("name", ""), "input": args}
        if tc.get("extra_content"):
            block["extra_content"] = tc["extra_content"]
        blocks.append(block)
    return blocks or [{"type": "text", "text": "(no output)"}]


def _default_post(url: str, headers: dict, payload: dict):
    import httpx

    r = httpx.post(url, headers=headers, json=payload, timeout=180)
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:500]}
    return r.status_code, body, dict(r.headers)


class OpenAICompatPlanner:
    name = "compat"

    def __init__(self, model: str, base_url: str, api_key: str, post: Callable | None = None,
                 max_tokens: int | None = None, sleep: Callable[[float], None] = time.sleep,
                 min_interval_s: float | None = None, max_attempts: int = 8):
        self.model, self.api_key = model, api_key
        # Thinking models (e.g. Gemini 2.5) spend part of this budget on reasoning, so leave room.
        self.max_tokens = max_tokens or int(os.getenv("AMBER_MAX_TOKENS", "16384"))
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.post = post or _default_post
        self.sleep, self.max_attempts = sleep, max_attempts
        self.min_interval_s = float(os.getenv("AMBER_MIN_INTERVAL_S", "0")) if min_interval_s is None else min_interval_s
        self._last_call = 0.0

    def next_turn(self, job: dict, messages: list[dict], tools: list[dict]) -> Turn:
        payload = {"model": self.model, "messages": to_openai_messages(SYSTEM_PROMPT, messages),
                   "tools": to_openai_tools(tools), "tool_choice": "auto", "max_tokens": self.max_tokens}
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        t0 = time.perf_counter()
        for attempt in range(1, self.max_attempts + 1):
            self._pace()
            status, body, resp_headers = self.post(self.url, headers, payload)
            if status == 200:
                break
            if status in RETRY_STATUS and attempt < self.max_attempts:
                wait = self._retry_after(resp_headers) or min(3 * 2 ** (attempt - 1), 60)
                self.sleep(wait)
                continue
            raise RuntimeError(f"LLM endpoint returned HTTP {status}: {json.dumps(body)[:400]}")
        latency_ms = (time.perf_counter() - t0) * 1000
        msg = body["choices"][0]["message"]
        usage = body.get("usage") or {}
        return Turn(from_openai_message(msg), {"model": self.model, "input_tokens": usage.get("prompt_tokens", 0),
                                              "output_tokens": usage.get("completion_tokens", 0),
                                              "latency_ms": round(latency_ms, 1)})

    def _pace(self) -> None:
        wait = self._last_call + self.min_interval_s - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        self._last_call = time.monotonic()

    @staticmethod
    def _retry_after(headers: dict) -> float | None:
        for k, v in (headers or {}).items():
            if k.lower() == "retry-after":
                try:
                    return min(float(v), 90.0)
                except ValueError:
                    return None
        return None


def list_models(base_url: str, api_key: str, get: Callable | None = None) -> list[str]:
    import httpx

    r = (get or httpx.get)(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {api_key}"}, timeout=60)
    r.raise_for_status()
    return sorted(m["id"].split("/")[-1] for m in r.json().get("data", []))
