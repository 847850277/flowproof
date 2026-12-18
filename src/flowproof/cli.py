"""FlowProof command line. Raw service responses and exception details stay private."""

from __future__ import annotations

import argparse
import asyncio
import sys

import httpx
import sentry_sdk
import sentry_sdk.logger

from .benchmark import execute
from .checkout import DEFAULT_TTL
from .client import call, connect
from .model import ConfigurationError, Model, Settings
from .telemetry import init_sentry, load_config


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="flowproof", description="Harbor Checkout QA agent")
    subs = p.add_subparsers(dest="command", required=True)
    subs.add_parser("health", help="Check real MCP + postman-g with no model calls")
    demo = subs.add_parser("demo", help="Before, repaired adapter, then healthy service")
    demo.add_argument("--ttl-ms", type=int, default=DEFAULT_TTL)
    bench = subs.add_parser("eval", help="Five scenarios x two modes x five repeats")
    bench.add_argument("--repeats", type=int, default=5)
    return p


async def health(enabled: bool) -> int:
    with sentry_sdk.start_span(name="flowproof.health", attributes={"sentry.op": "task"}):
        async with connect("health") as client:
            suite = await call(
                client, "run_e2e_suite", mode="after", variant="healthy", offsets=[-1, 0, 1]
            )
            if not suite["complete"] or suite["release_gate"] != "GO":
                return 1
        sentry_sdk.logger.info("FlowProof health check completed")
        sentry_sdk.metrics.count("flowproof.health.checks", 1)
    try:
        Settings.load()
        model = "configured"
    except ValueError:
        model = "not configured"
    print(
        f"Harbor HTTP + MCP + postman-g passed 3/3. Sentry {'enabled' if enabled else 'off'}. LLM {model}."
    )
    return 0


async def dispatch(args):
    load_config()
    if args.command == "health":
        return await health(init_sentry()["enabled"])
    config = Settings.load()
    if not init_sentry()["enabled"]:
        print("Sentry disabled. Results will be local only.", file=sys.stderr)
    async with httpx.AsyncClient(timeout=60, trust_env=False, follow_redirects=False) as http:
        return await execute(
            Model(config, http),
            args.command,
            getattr(args, "repeats", 5),
            getattr(args, "ttl_ms", DEFAULT_TTL),
        )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not 1 <= getattr(args, "repeats", 5) <= 100:
        parser.error("Provide 1 to 100 repeats")
    if not 2 <= getattr(args, "ttl_ms", DEFAULT_TTL) <= 86_400_000:
        parser.error("TTL must be between 2 and 86400000 ms")
    try:
        return asyncio.run(dispatch(args))
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - redact SDK and network errors at the CLI boundary
        print(
            f"FlowProof failed ({type(exc).__name__}). Check configuration and postman-g.",
            file=sys.stderr,
        )
        return 1
    finally:
        sentry_sdk.flush(timeout=10)


if __name__ == "__main__":
    sys.exit(main())
