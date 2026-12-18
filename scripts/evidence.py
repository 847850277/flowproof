"""Terminal projections of real Sentry CLI responses. No saved example responses."""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from statistics import median

from verify_sentry import query

from flowproof.benchmark import ratio
from flowproof.memory import RULE
from flowproof.telemetry import public_label

MINT = "102;236;199"
BLUE = "122;185;255"
LILAC = "190;168;255"
CORAL = "255;153;129"
GOLD = "251;207;107"
DIM = "148;170;198"
WHITE = "235;242;252"
WIDTH = 107


def ink(value, color=WHITE):
    if not sys.stdout.isatty():
        return str(value)
    return f"\x1b[38;2;{color}m{value}\x1b[0m"


def line(text=""):
    print("     " + text if text else "")


def rule():
    line(ink("─" * WIDTH, "55;80;109"))


def title(source, heading, ref):
    line()
    line(ink(f"{'FLOWPROOF   /   ' + source:<65}", MINT) + ink(f"{ref:>42}", DIM))
    rule()
    line()
    line(ink("▌ ", BLUE) + ink(heading))
    line()


def note(text):
    line()
    rule()
    line(ink(text, DIM))
    line()


def check(ok):
    if not ok:
        raise ValueError("Evidence does not match this experiment")


def read_rows(path):
    rows = [json.loads(ln) for ln in Path(path).read_text().splitlines()]
    check(
        rows and all("error" not in r and re.fullmatch("[a-f0-9]{32}", r["trace_id"]) for r in rows)
    )
    check(len({r["trace_id"] for r in rows}) == len(rows))
    return rows


def fetch(rows, op, fields):
    ids = ",".join(row["trace_id"] for row in rows)
    search = f"trace:[{ids}]"
    if op:
        search += f" span.op:gen_ai.{op}"
    flags = [arg for field in fields for arg in ("-F", field)]
    return query(
        ["explore"],
        os.environ["FLOWPROOF_PROJECT"],
        "--dataset",
        "spans",
        "--limit",
        "100",
        "-q",
        search,
        *flags,
        period=os.getenv("FLOWPROOF_PERIOD", "24h"),
    )


def overview(rows):
    stats = fetch(rows, "", ["span.op", "count()", "p50(span.duration)"])
    counts = {r["span.op"]: r["count()"] for r in stats}
    check(counts["gen_ai.invoke_agent"] == len(rows))
    check(counts["gen_ai.chat"] == sum(len(r["calls"]) for r in rows))
    check(counts["gen_ai.execute_tool"] == sum(len(r["tools"]) for r in rows))
    title(
        "SENTRY CLI   /   EXPLORE",
        "FlowProof QA Agent    /    span breakdown",
        f"{len(rows)} benchmark traces",
    )
    line(
        ink(
            "  OPERATION                                   CALLS           P50             RELATIVE VOLUME",
            DIM,
        )
    )
    line()
    for i, op in enumerate(
        [
            "gen_ai.invoke_agent",
            "gen_ai.chat",
            "gen_ai.execute_tool",
            "gen_ai.memory.client",
            "qa.case",
        ]
    ):
        p50 = next(r["p50(span.duration)"] for r in stats if r["span.op"] == op)
        color = (MINT, LILAC, BLUE, GOLD, MINT)[i]
        bars = round(26 * counts[op] / max(counts.values()))
        line(
            f"  {ink(f'{op:<40}', color)}{counts[op]:>9} {p50:>13,.2f} ms          "
            + ink("━" * bars, color)
        )
        line()
    line(
        ink("  SAMPLE     ", BLUE)
        + "One trace per trial. Only the trace IDs in this benchmark are included."
    )
    line(ink("  TIMING     ", BLUE) + "Sentry P50 measures one span of the indicated type.")
    note("sentry explore   /   dataset spans   /   count() and p50(span.duration)")


def models(rows):
    names = [
        "gen_ai.request.model",
        "count()",
        "p50(span.duration)",
        "sum(gen_ai.usage.input_tokens)",
        "sum(gen_ai.usage.output_tokens)",
    ]
    (m,) = fetch(rows, "chat", names)
    tools = fetch(rows, "execute_tool", ["gen_ai.tool.name", "count()", "p50(span.duration)"])
    n_in, n_out = m[names[3]], m[names[4]]
    check(n_in == sum(c["input_tokens"] for r in rows for c in r["calls"]))
    check(n_out == sum(c["output_tokens"] for r in rows for c in r["calls"]))
    title(
        "SENTRY CLI   /   EXPLORE",
        "Model and tool timing    /    " + public_label(m[names[0]]),
        f"{len(rows)} benchmark traces",
    )
    line(
        ink(
            "  MODEL CALLS              INPUT TOKENS              OUTPUT TOKENS             TOTAL TOKENS",
            DIM,
        )
    )
    line(ink(f"  {m[names[1]]:<25,}{n_in:<26,}{n_out:<26,}{n_in + n_out:,}", MINT))
    line()
    line(
        ink(
            "  SPAN                             CALLS          P50           DURATION RELATIVE TO SLOWEST",
            DIM,
        )
    )
    line()
    entries = [("gen_ai.chat", m)] + [
        (k, next(t for t in tools if t["gen_ai.tool.name"] == k))
        for k in ("recall_qa_memory", "run_e2e_suite", "verify_coverage", "record_qa_memory")
    ]
    peak = max(r[names[2]] for _, r in entries)
    for name, t in entries:
        color = LILAC if name == "gen_ai.chat" else BLUE
        check(
            t["count()"]
            == sum(
                len(r["calls"]) if name == "gen_ai.chat" else r["tools"].count(name) for r in rows
            )
        )
        line(
            ink(f"  {name:<29}", color)
            + f"{t['count()']:>9}   {t[names[2]]:>10.2f} ms          "
            + ink("━" * max(1, round(37 * t[names[2]] / peak)), color)
        )
        line()
    note(
        "sentry explore   /   Token counts from model responses. Local CPU inference has no API invoice."
    )


def decision(value):
    check(value in ("GO", "HOLD"))
    return ink(value, MINT if value == "GO" else GOLD)


def trace_view(trace, plan):
    (root,) = trace["spans"]
    d = root["data"]
    check(d["gen_ai.agent.name"] == "FlowProof QA Agent")
    mode = d["qa.mode"]
    check(mode in ("before", "after"))
    spans = root["children"]
    runner = next(s for s in spans if s["data"].get("gen_ai.tool.name") == "run_e2e_suite")
    args = json.loads(runner["data"]["gen_ai.tool.call.arguments"])
    result = json.loads(runner["data"]["gen_ai.tool.call.result"])
    ttl = int(args["ttl_ms"])
    calls = [s for s in spans if s["op"] == "gen_ai.chat"]
    requested = json.loads(
        json.loads(calls[0]["data"]["gen_ai.output.messages"])[0]["parts"][0]["content"]
    )["offsets"]
    check(sorted(requested) == [-1, 0, 1] and requested == args["offsets"])
    cases = {c["elapsed_ms"]: c for c in result["cases"]}
    check(
        {s["data"]["qa.case_id"] for s in runner["children"]}
        == {c["case_id"] for c in cases.values()}
    )
    check(re.fullmatch("[0-9a-f]{32}", trace["traceId"]))
    title(
        "SENTRY CLI   /   TRACE VIEW",
        mode.upper()
        + "    /    "
        + ("AI spans" if plan else "Full trace evidence")
        + "    /    "
        + public_label(args["variant"]),
        "trace  " + trace["traceId"][:12],
    )
    if plan:
        line(
            ink(
                "  CHILD SPAN                                  TIME        TOKENS       START → END WITHIN RUN",
                DIM,
            )
        )
        line()
        for s in spans:
            a = s["data"]
            t = a.get("gen_ai.usage.total_tokens", "-")
            desc = (
                "chat  " + public_label(a["gen_ai.request.model"])
                if s in calls
                else "tool  " + public_label(a["gen_ai.tool.name"])
            )
            color = LILAC if s in calls else BLUE
            begin = round(
                31
                * (s["start_timestamp"] - root["start_timestamp"])
                / (root["end_timestamp"] - root["start_timestamp"])
            )
            size = max(1, round(s["duration"] / root["duration"] * 31))
            line(
                ink(f"  {desc:<38}", color)
                + f"{s['duration']:>10.1f} ms{int(t) if t != '-' else t:>10}          "
                + " " * begin
                + ink("━" * size, color)
            )
            line()
        line(ink("  MODEL PLAN       ", LILAC) + f"offsets = {requested} ms")
        line(ink("  MCP INPUT        ", BLUE) + f"offsets = {args['offsets']} ms")
        line(
            ink("  TOOL OUTPUT      ", CORAL)
            + f"{len(cases)} receipts from {len(requested)} requested times"
        )
    else:
        line(
            ink("  run_e2e_suite    ", BLUE)
            + f"{len(cases)} / {len(requested)} receipts        "
            + ink("TTL  ", DIM)
            + f"{ttl:,} ms        "
            + ink("tool time  ", DIM)
            + f"{runner['duration']:.1f} ms"
        )
        line()
        line(
            ink(
                "  VIRTUAL CLOCK        HTTP       EXPECTED        OBSERVED           RUST CHECK",
                DIM,
            )
        )
        line()
        for offset in requested:
            when = ttl + offset
            c = cases.get(when)
            if c:
                check(c["expected"] in ("HIT", "MISS") and c["observed"] in ("HIT", "MISS"))
                text = (
                    f"  {when:>9,} ms          {int(c['http_status']):<11}{c['expected']:<16}{c['observed']:<19}"
                    + ("PASS" if c["passed"] else "FAIL")
                )
                line(ink(text, MINT if c["passed"] else CORAL))
            else:
                line(
                    ink(
                        f"  {when:>9,} ms          —          —               —                  NO RECEIPT",
                        GOLD,
                    )
                )
            line()
        checks = [s for s in spans if s["data"].get("gen_ai.tool.name") == "verify_coverage"]
        if checks:
            v = json.loads(checks[0]["data"]["gen_ai.tool.call.result"])
            line(
                ink("  verify_coverage   ", BLUE)
                + f"complete = {v['complete']}     mutation_verified = {v['mutation_verified']}     {checks[0]['duration']:.1f} ms"
            )
        else:
            line(ink("  verify_coverage   ", GOLD) + "No verification span in this run.")
        line()
    line()
    line(
        "  Execution gate   "
        + decision(d["qa.release_gate"])
        + "          Model   "
        + decision(d["qa.model_verdict"])
        + "          Final   "
        + decision(d["qa.release_verdict"])
    )
    note(
        f"gen_ai.invoke_agent   /   {len(calls)} model calls   /   {trace['spanCount']} total spans   /   {root['duration']:,.1f} ms in Sentry"
    )


def memory(conv, path):
    rows = read_rows(path)
    writer, reader = rows[-2:]
    check(
        reader["conversation_id"] == conv["conversationId"]
        and writer["trace_id"] != reader["trace_id"]
    )
    check("record_qa_memory" in writer["tools"] and reader["recalled"] == 1)
    check(RULE in conv["turns"][0]["userContent"])
    check(conv["traceIds"] == [reader["trace_id"]])
    title(
        "SENTRY CLI   /   CONVERSATION",
        "Fresh MCP process    /    Harbor Checkout",
        f"conversation  {reader['conversation_id'][:19]}",
    )
    line(
        ink("  WRITE    ", GOLD)
        + writer["trace_id"][:12]
        + "    record_qa_memory    "
        + ink("verified regression card", DIM)
    )
    line()
    line(
        ink("  READ     ", MINT)
        + reader["trace_id"][:12]
        + "    recall_qa_memory    "
        + ink("1 card read before planning", DIM)
    )
    line()
    line(ink("  TURN 1   /   EXCERPT FROM THE MODEL INPUT", LILAC))
    line()
    line(ink("  “" + RULE + "”", WHITE))
    line()
    for turn in conv["turns"]:
        names = "  →  ".join(public_label(t["name"]) for t in turn["toolCalls"])
        line(
            ink(f"  TURN {int(turn['turn'])}   ", BLUE)
            + f"{int(turn['totalTokens']):>4} tokens     "
            + (names or "model response")
        )
        line()
    last = json.loads(conv["turns"][-1]["assistantContent"])["verdict"]
    line(
        "  Model   "
        + decision(last)
        + "            Final   "
        + decision(reader["verdict"])
        + f"            {int(conv['totalTokens'])} tokens"
    )
    note("Sentry transcript matched to the demo JSONL   /   Isolated synthetic store")


def score(rows):
    title(
        "EVALUATION   /   LOCAL JSONL", "Which unsafe releases got through?", f"{len(rows)} trials"
    )
    line(ink("  MEASURE                                     BEFORE                 AFTER", DIM))
    line()
    groups = [[r for r in rows if r["mode"] == m] for m in ("before", "after")]

    def pair(label, fn):
        a, b = map(fn, groups)
        line(f"  {label:<44}" + ink(f"{a:<23}", GOLD) + ink(b, MINT))
        line()

    pair("Execution gate  /  false GO", lambda g: ratio(g, "gate", True))
    pair("Model alone     /  false GO", lambda g: ratio(g, "recommendation", True))
    pair("Final decision  /  false GO", lambda g: ratio(g, "verdict", True))
    pair("Healthy build   /  false HOLD", lambda g: ratio(g, "verdict", False))
    pair(
        "Held-out 45 s   /  false GO",
        lambda g: ratio([r for r in g if r["ttl_ms"] == 45000], "verdict", True),
    )
    pair("Median end-to-end latency", lambda g: f"{median(r['duration_ms'] for r in g):,.1f} ms")
    pair(
        "Total model tokens",
        lambda g: f"{sum(c['input_tokens'] + c['output_tokens'] for r in g for c in r['calls']):,}",
    )
    note("Synthetic fixtures   /   Repeated runs, not a production failure-rate estimate")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("view", choices=["plan", "trace", "memory", "models", "overview", "score"])
    p.add_argument("path", type=Path, nargs="?")
    args = p.parse_args()
    if args.view in ("plan", "trace", "memory"):
        data = json.load(sys.stdin)
        payload = data.get("data", data)
        if args.view == "memory":
            memory(payload, args.path)
        else:
            trace_view(payload, args.view == "plan")
    else:
        {"overview": overview, "models": models, "score": score}[args.view](read_rows(args.path))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, IndexError, StopIteration, OSError):
        sys.exit(
            "Evidence unavailable or inconsistent. Check the trace selection and CLI response."
        )
