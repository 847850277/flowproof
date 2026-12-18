"""Bounded OpenAI-compatible Chat Completions client. No fallback model or replay."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from .engine import OFFSETS
from .telemetry import ai_span, compact, message, public_label


class ConfigurationError(ValueError):
    pass


class ModelError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    provider: str
    model: str
    endpoint: str = field(repr=False)
    key: str = field(repr=False)

    @classmethod
    def load(cls):
        provider = public_label(os.getenv("FLOWPROOF_LLM_PROVIDER", "").strip() or "openai")
        model = os.getenv("FLOWPROOF_LLM_MODEL", "").strip()
        base = os.getenv("FLOWPROOF_LLM_BASE_URL", "").strip().rstrip("/")
        if not base:
            if provider != "openai":
                raise ConfigurationError("Set FLOWPROOF_LLM_BASE_URL for this provider")
            base = "https://api.openai.com/v1"
        key = os.getenv("FLOWPROOF_LLM_API_KEY", "").strip()
        parsed = urlsplit(base)
        local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        if not (model and parsed.hostname and (key or local)):
            raise ConfigurationError(
                "Set FLOWPROOF_LLM_MODEL, FLOWPROOF_LLM_BASE_URL, FLOWPROOF_LLM_PROVIDER and FLOWPROOF_LLM_API_KEY (optional on loopback)"
            )
        if (parsed.scheme != "https" and not (local and parsed.scheme == "http")) or (
            parsed.username is not None or parsed.query or parsed.fragment
        ):
            raise ConfigurationError("Use a clean HTTPS base URL or a loopback server")
        if key and (key in model or key in provider):
            raise ConfigurationError("Invalid provider metadata")
        return cls(provider, public_label(model), base + "/chat/completions", key)


SCHEMAS = {
    "plan": {
        "offsets": {
            "type": "array",
            "items": {"type": "integer", "enum": list(OFFSETS)},
            "minItems": 3,
            "maxItems": 3,
        }
    },
    "decision": {"verdict": {"type": "string", "enum": ["GO", "HOLD"]}},
}


def decode(stage: str, content: str) -> dict:
    # Only validated, closed-schema model output is permitted in results or traces.
    data = json.loads(content)
    if not isinstance(data, dict) or data.keys() != SCHEMAS[stage].keys():
        raise ModelError("Unexpected response fields")
    if stage == "plan":
        offsets = data["offsets"]
        if (
            not isinstance(offsets, list)
            or len(offsets) != 3
            or any(type(x) is not int for x in offsets)
            or set(offsets) != set(OFFSETS)
        ):
            raise ModelError("Incomplete plan")
    elif data["verdict"] not in ("GO", "HOLD"):
        raise ModelError("Invalid release recommendation")
    return data


class Model:
    def __init__(self, config: Settings, http: httpx.AsyncClient):
        self.config = config
        self.http = http

    async def chat(self, stage: str, prompt: str, calls: list[dict]) -> dict:
        cfg = self.config
        fields = SCHEMAS[stage]
        schema = {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        }
        body = {
            "model": cfg.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 128,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": stage, "strict": True, "schema": schema},
            },
        }
        headers = {"Authorization": "Bearer " + cfg.key} if cfg.key else {}
        with ai_span(
            "chat",
            f"chat {cfg.model}",
            **{
                "gen_ai.provider.name": cfg.provider,
                "gen_ai.request.model": cfg.model,
                "gen_ai.input.messages": compact([message("user", prompt)]),
                "qa.stage": stage,
            },
        ) as span:
            try:
                response = await self.http.post(cfg.endpoint, headers=headers, json=body)
                if not response.is_success:
                    raise ModelError(f"Model HTTP {response.status_code}")
                result = response.json()
                usage = result["usage"]
                n_in, n_out = usage["prompt_tokens"], usage["completion_tokens"]
                if any(type(x) is not int or x < 0 for x in (n_in, n_out)):
                    raise ModelError("Missing token counts")
                actual = public_label(result["model"])
                if cfg.key and cfg.key in actual:
                    raise ModelError("Invalid response metadata")
                span.set_attributes(
                    {
                        "gen_ai.response.model": actual,
                        "gen_ai.usage.input_tokens": n_in,
                        "gen_ai.usage.output_tokens": n_out,
                    }
                )
                calls.append(
                    {"stage": stage, "model": actual, "input_tokens": n_in, "output_tokens": n_out}
                )
                choice = result["choices"][0]
                if choice["finish_reason"] != "stop":
                    raise ModelError("Model output was not complete")
                value = decode(stage, choice["message"]["content"])
                span.set_attribute(
                    "gen_ai.output.messages", compact([message("assistant", compact(value))])
                )
                return value
            except Exception as exc:
                span.set_attribute("error.type", type(exc).__name__)
                if isinstance(exc, ModelError):
                    raise
                raise ModelError("Model request, usage or schema validation failed") from None
