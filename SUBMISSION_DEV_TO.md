---
title: My AI QA Agent Passed a Broken Checkout. Sentry Showed Me the Missing Millisecond.
published: false
tags: devchallenge, sentrychallenge, ai, testing
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

At 44,999 ms the checkout returned a cached price. At 45,001 ms it fetched a fresh one. Both tests passed. My QA agent approved the release.

What happened at 45,000 ms?

Nobody asked the checkout.

I built **FlowProof** to find out how a release pipeline can lose a test between an AI agent's plan and the code that runs it. It's a controlled fault-injection experiment for people who rely on agents to review API test results.

Harbor Checkout is a tiny HTTP service with a virtual clock. A quote expires the instant its age reaches its time to live. I deliberately changed `elapsed_ms < ttl_ms` to `elapsed_ms <= ttl_ms` in one fixture. That gives us exactly one wrong instant on this integer clock.

A Python supervisor runs **Qwen3-0.6B Q8_0** locally through llama.cpp. The first model call orders three required cases. The second decides whether to release, using the returned test results. The supervisor chooses the MCP tools and applies a separate execution gate. Both have to say GO.

## Demo

[Watch the 102-second terminal recording](https://github.com/847850277/flowproof/releases/download/phase-2/flowproof-demo.mp4) · [English subtitles](https://github.com/847850277/flowproof/releases/download/phase-2/flowproof-demo.srt)

The opening run uses a 90-second TTL. Watch the middle row appear when the adapter is repaired. The service still fails. Only the last run fixes the service too.

At 00:17 I open a benchmark trace with the Sentry CLI. At 01:00 I switch to the held-out 45-second failure. At 01:10 a separate conversation shows a rule crossing a process boundary. I trimmed waiting time from the CLI queries. The opening inference and Rust tests run at their recorded speed.

## Code

[FlowProof on GitHub](https://github.com/847850277/flowproof) · [Benchmark and reproduction guide](https://github.com/847850277/flowproof/blob/main/docs/benchmark-summary.md) · [All 50 measured rows](https://github.com/847850277/flowproof/blob/main/docs/trials.csv)

I reused the MIT-licensed [postman-flow engine in postman-gpui](https://github.com/847850277/postman-gpui/tree/main/crates/postman-flow). Its `postman-g` binary executes a YAML flow that checks the HTTP status, SKU and cache result. The fault belongs to my Python adapter. The Rust runner is unchanged.

For this challenge I built the checkout fixtures, MCP tools, QA agent, tracing, release checks and paired experiment. The local JSON cards take inspiration from the `shrimp-memory` schema. They contain only synthetic Harbor Checkout data.

## How I Traced My Agent with Sentry

I used manual instrumentation with the [Sentry Python SDK](https://docs.sentry.io/platforms/python/agent-tracing/manual-instrumentation/) at version 3.1.0. I assigned each trial a fresh conversation ID and used a synthetic user. I recorded the small, structured model messages and tool inputs and outputs. That let me follow an individual value through four places.

| Span | Question I could answer |
|---|---|
| `gen_ai.invoke_agent` | Did the execution gate, the model and the final decision agree? |
| `gen_ai.chat` | Which offsets did the model return? How many input and output tokens did it use? |
| `gen_ai.execute_tool` | Which offsets reached MCP? Which results came back? |
| `qa.case` | What did the Rust assertion expect and what did the endpoint return? |

I put `qa.requested_cases`, `qa.executed_cases` and `qa.missing_case_count` on the trace. I also recorded the number of actual Rust calls separately. That's how I distinguish a skipped test from a tool dropping a result *after* it ran.

## What the Traces Showed

### The model kept zero

The first chat returned `[-1, 0, 1]`. The tool received `[-1, 0, 1]`. Yet under `run_e2e_suite` I could see only two case spans. That narrowed the search to the adapter. Here's the line I had injected.

```python
selected = [x for x in offsets if x]
```

Zero is false in Python. I had filtered out the one test capable of detecting the inclusive comparison. The baseline gate checked whether the results it received passed. Two passes were enough.

On the 90-second trace, the model still recommended HOLD. If I had stopped there, I could have concluded that the model would catch missing evidence. On all five held-out 45-second baseline runs, it recommended GO.

### I changed what the gate has to prove

1. Keep zero. Give each case an ID based on the TTL and its signed offset.
2. Require the same IDs with the same multiplicities in the contract, request and receipts. Returning a passing test twice can't fill a gap.
3. Replay the plan against a healthy control and two known faults. The boundary mutant must fail at expiry. The unit mutant must fail one millisecond before expiry. A runner crash doesn't count as catching a defect.

The repaired tool exposed an HTTP 200 at 90,000 ms with **expected MISS, observed HIT**. The coverage check succeeded. The business assertion failed. That's exactly what I needed the gate to distinguish.

### What it cost

I ran five repetitions of five fixtures in both modes. Each mode included five healthy runs and twenty runs that required HOLD, including five with deliberately incomplete evidence. I matched all 50 traces and conversations to the local trial log, including token usage and AI span counts.

| Measure | Before | After |
|---|---:|---:|
| Unsafe GO from execution gate | 15/20 | 0/20 |
| Unsafe GO from model alone | 5/20 | 5/20 |
| Unsafe GO in final decision | **5/20** | **0/20** |
| Healthy build held back | 5/5 | 0/5 |
| Median trial latency | 1,044.6 ms | 1,441.9 ms |
| Input tokens | 5,370 | 5,880 |
| Output tokens | 1,170 | 1,165 |

The median trial took **397.3 ms longer**. Sentry measured a median of 342.96 ms for the verification tool itself. The two numbers measure different things. A trial includes both model calls and the other tools, excluding server startup.

The 100 model calls consumed **13,585 tokens**. The after batch used 505 more tokens than the baseline. Inference ran on a local CPU, so there was no per-token API bill. I didn't measure electricity or hardware cost.

## Traces and Screenshots

Below are native Sentry Web UI captures from the `flowproof` project, paired with two Sentry CLI views (the held-out 45-second span tree and the per-tool latency breakdown).

**The release that got through (45-second held-out TTL).** Under the 45-second suite, look for the two `qa.case` names ending in `-1` and `+1`. The zero case is absent.

![Native Sentry CLI span tree for the held-out 45-second failure](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/07-held-out-span-tree.png)

**The plan survived the handoff.** In Sentry's Agent Activity timeline for the 90-second baseline (`038be8837ea6`), `gen_ai.chat` (`Qwen3-0.6B-Q8_0`, 84 input + 31 output = 115 tokens) plans the three required offsets `-1`, `0`, and `+1`.

![Sentry Agent Activity view showing the before gen_ai.chat span and token count](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/02-before-ai-spans-ui.jpg)

**The execution lost a case.** Open the Full Trace waterfall for the same trace (`038be8837ea6`). The right-hand `gen_ai.execute_tool` input clearly shows `offsets: [-1, 0, 1]`, yet the left-hand waterfall under `run_e2e_suite` ran only `price-v1-90000ms-1` and `price-v1-90000ms+1`. There was no HTTP request at `90000ms+0`.

![Sentry Full Trace waterfall showing offsets -1, 0, 1 in tool input but only two qa.case spans executed](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/03-before-full-trace-ui.jpg)

**The repaired adapter caught the checkout bug.** In the after trace (`985635d7ee76`, 21 spans, 1.41 s), `run_e2e_suite` executes all three offsets (`-1`, `+0`, `+1`), `verify_coverage` runs the 9 mutation-control checks across the healthy control and both mutants, and `record_qa_memory` persists the verified rule via `gen_ai.memory.client` (`upsert_memory`).

![Sentry Full Trace waterfall after the fix showing all three cases, mutation checks, and memory upsert](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/04-after-full-trace-ui.jpg)

**The whole 50-trial batch in AI Agents Overview.** Sentry's native dashboard confirms all 100 `Qwen3-0.6B-Q8_0` LLM calls, 13,585 total tokens, and 145 MCP tool calls (`50 recall_qa_memory`, `50 run_e2e_suite`, `25 verify_coverage`, plus `20 record_qa_memory` under Other).

![Sentry AI Agents Overview dashboard for the 50 benchmark runs](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/01-agents-overview-ui.png)

**The latency breakdown.** Across the batch, the model median was 518.26 ms per call, and `verify_coverage` (342.96 ms median) was the slowest MCP tool because it runs real mutation checks against `postman-g`.

![Sentry CLI Explore token totals and individual tool duration medians](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/05-models-and-tools.png)

## Bonus

Could I tell whether a fresh agent process actually received a stored rule? I traced `search_memory` and `upsert_memory` as `gen_ai.memory.client` spans. In a separate demo the second run saved a verified regression rule. The third started a fresh MCP process. In Sentry's native **Conversations** view (`harbor-f8c520796152435198a6bbf12094af2e`), `search_memory` and `recall_qa_memory` surface the exact stored rule (`"At TTL the quote expires. Test offsets -1, 0, +1 ms and require every receipt."`) right inside the first model prompt, followed by all three passing receipts and `verdict: "GO"`.

![Sentry Conversations transcript showing cross-process memory recall and final verdict](https://raw.githubusercontent.com/847850277/flowproof/main/docs/screenshots/06-conversations-memory-ui.png)

That shows the rule reached the model. Measuring whether it helped would require another experiment. Every benchmark trial started with empty memory.

Even at temperature zero, a separate 45-second demo after a restart held both the faulty baseline and the healthy build. In the paired batch the model's five unsafe votes moved from the boundary fixture to the unit fault. The gate caught all five. I now use the trace to answer one question before release. **Can I account for every test I asked the agent to run?**

*AI disclosure — I used Codex to help implement the experiment, check the measurements, produce the demo and draft this article. Kokoro synthesized the English narration. The model decisions, API tests and Sentry results come from actual runs.*
