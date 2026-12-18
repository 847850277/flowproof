"""Explicit AI spans only. None of the SDK's HTTP, subprocess or logging hooks are needed."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

import sentry_sdk as sentry
from dotenv import load_dotenv
from sentry_sdk.ai import set_conversation_id

from . import __version__
from .checkout import CONTRACT
from .client import call
from .memory import CARD_ID

AGENT = "FlowProof QA Agent"
LOCAL_ENVIRONMENTS = {"development", "local", "test"}
USER = "synthetic-harbor-qa"
SAFE_KEYS = {
    "user.id",
    "error.type",
    "sentry.op",
    "sentry.origin",
    "sentry.platform",
    "sentry.segment.id",
    "sentry.segment.name",
    "sentry.segment.name.source",
    "sentry.trace_lifecycle",
    "sentry.environment",
    "sentry.release",
    "sentry.sdk.name",
    "sentry.sdk.version",
}


def load_config():
    load_dotenv(Path.cwd() / ".env", interpolate=False)


def resolve_traces_sample_rate(environment: str) -> float:
    override = os.getenv("SENTRY_TRACES_SAMPLE_RATE", "").strip()
    rate = (
        float(override) if override else (1.0 if environment.lower() in LOCAL_ENVIRONMENTS else 0.1)
    )
    if not 0 <= rate <= 1:
        raise ValueError("Invalid trace sampling rate")
    return rate


def public_label(value: str) -> str:
    # Only public registry aliases, never an endpoint, local path or credential.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,95}", value) or re.search(
        r"//|\.\.|\d+\.\d+\.\d+\.\d+|(?i:sk-|[a-z]{2,8}_tkn_|ghp_|AIza|bearer|sntrys_)|[A-Za-z0-9]{30,}",
        value,
    ):
        raise ValueError("Expected a public service/model label")
    return value


def _sanitize(item, hint):
    # SDK 3 adds host metadata and process arguments even without integrations.
    if "attributes" in item:
        item["attributes"] = {
            k: v
            for k, v in item["attributes"].items()
            if (k in SAFE_KEYS or k.startswith(("qa.", "gen_ai.")))
            and (k != "user.id" or v == USER)
        }
    return item


def init_sentry(*, transport=None) -> dict:
    load_config()
    dsn = os.getenv("SENTRY_DSN", "").strip()
    env = public_label(os.getenv("SENTRY_ENVIRONMENT", "").strip() or "development")
    release = os.getenv("SENTRY_RELEASE", "").strip() or f"flowproof@{__version__}"
    if not re.fullmatch(r"flowproof@[a-zA-Z0-9._+-]{1,40}", release):
        raise ValueError("Invalid FlowProof release")
    rate = resolve_traces_sample_rate(env)
    if dsn or transport is not None:
        sentry.init(
            dsn=dsn if transport is None else "",
            transport=transport,
            server_name="",
            environment=env,
            release=release,
            traces_sample_rate=rate,
            default_integrations=False,
            auto_enabling_integrations=False,
            auto_session_tracking=False,
            send_client_reports=False,
            trace_propagation_targets=[],
            max_breadcrumbs=0,
            data_collection={"gen_ai": {"inputs": False, "outputs": False}},
            before_send=lambda event, hint: None,
            before_send_span=_sanitize,
            before_send_log=_sanitize,
            before_send_metric=_sanitize,
            _experiments={"agent_setup_complete": True},
        )
    return {
        "enabled": bool(dsn or transport),
        "environment": env,
        "release": release,
        "traces_sample_rate": rate,
    }


def compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), allow_nan=False)


def message(role: str, content: str) -> dict:
    return {"role": role, "parts": [{"type": "text", "content": content}]}


def ai_span(op: str, name: str, *, action=None, **extra):
    return sentry.start_span(
        name=name,
        attributes={
            "sentry.op": "gen_ai." + op,
            "gen_ai.operation.name": action or op,
            "gen_ai.agent.name": AGENT,
            **extra,
        },
    )


@contextmanager
def invocation(run: dict, prompt: str):
    with sentry.isolation_scope(), sentry.new_scope():
        sentry.new_trace()
        set_conversation_id(run["conversation_id"])
        sentry.set_user({"id": USER})
        sentry.get_current_scope().set_attribute("qa.run_id", run["run_id"])
        sentry.get_current_scope().set_attribute("qa.mode", run["mode"])
        with ai_span(
            "invoke_agent",
            "invoke_agent " + AGENT,
            **{
                "qa.fixture_variant": run["variant"],
                "qa.contract_version": CONTRACT,
                "qa.mode": run["mode"],
                "qa.boundary_ms": run["ttl_ms"],
                "qa.run_id": run["run_id"],
                "gen_ai.input.messages": compact([message("user", prompt)]),
            },
        ) as root:
            if sentry.is_initialized() and root.sampled:
                run["trace_id"] = root.trace_id
            try:
                yield root
            except Exception as exc:
                root.set_attribute("error.type", type(exc).__name__)
                raise


def summarize(suite: dict) -> dict:
    return {
        **{k: suite[k] for k in ("run_id", "complete", "release_gate", "missing_ids")},
        "cases": [
            {k: v for k, v in c.items() if k not in ("started", "ended")} for c in suite["cases"]
        ],
    }


def evidence_attributes(suite: dict) -> dict:
    return {
        "qa.contract_version": CONTRACT,
        "qa.fixture_variant": suite["variant"],
        "qa.requested_cases": len(suite["requested_ids"]),
        "qa.executed_cases": len(suite["cases"]),
        "qa.runner_invocations": suite["runner_invocations"],
        "qa.boundary_ms": suite["ttl_ms"],
        "qa.missing_case_count": len(suite["missing_ids"]),
        "qa.suite_id": suite["run_id"],
        "qa.coverage_complete": suite["complete"],
        "qa.release_gate": suite["release_gate"],
    }


def case_spans(suite: dict):
    # Import actual child process wall times, not synthetic durations or clock offsets.
    for case in suite["cases"]:
        span = sentry.start_span(
            name="postman-flow " + case["case_id"],
            start_timestamp=case["started"],
            attributes={
                "sentry.op": "qa.case",
                "qa.case_id": case["case_id"],
                "qa.fixture_variant": suite["variant"],
                "qa.boundary_ms": suite["ttl_ms"],
                "qa.elapsed_ms": case["elapsed_ms"],
                "qa.expected_result": case["expected"],
                "qa.observed_result": case["observed"],
                "qa.passed": case["passed"],
                "qa.suite_id": suite["run_id"],
                "qa.http_status": case["http_status"],
            },
        )
        span.end(end_timestamp=case["ended"])


async def instrumented_call(client, name: str, **args) -> dict:
    with ai_span(
        "execute_tool",
        "execute_tool " + name,
        **{
            "gen_ai.tool.name": name,
            "gen_ai.tool.call.arguments": compact(args),
        },
    ) as tool:
        try:
            if name in ("recall_qa_memory", "record_qa_memory"):
                action = "search_memory" if name == "recall_qa_memory" else "upsert_memory"
                with ai_span(
                    "memory.client",
                    action,
                    action=action,
                    **{
                        "gen_ai.memory.store.id": "harbor-synthetic-v1",
                    },
                ) as memory:
                    result = await call(client, name, **args)
                    memory.set_attribute("gen_ai.memory.record.count", len(result["records"]))
                    if result["records"]:
                        memory.set_attribute("gen_ai.memory.record.id", CARD_ID)
            else:
                result = await call(client, name, **args)
            if name == "run_e2e_suite":
                tool.set_attributes(evidence_attributes(result))
                case_spans(result)
                safe = summarize(result)
            elif name == "verify_coverage":
                for control in result.get("controls", []):
                    case_spans(control)
                safe = {k: v for k, v in result.items() if k != "controls"}
                if "mutation_verified" in safe:
                    tool.set_attribute("qa.mutation_verified", safe["mutation_verified"])
            else:
                safe = result
            tool.set_attribute("gen_ai.tool.call.result", compact(safe))
            return result
        except Exception as exc:
            tool.set_attribute("error.type", type(exc).__name__)
            raise
