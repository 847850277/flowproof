# FlowProof benchmark

Run on 18 December 2026. All 50 scheduled trials completed without errors,
retries or imputed decisions. Each of five fixtures ran five times in each
mode, alternating which mode ran first within each pair. Each trial had its
own empty memory namespace. [Download the measured rows](trials.csv).

The contract specified three offsets. All 50 model plans returned them in the
order −1, 0, +1. The harness enforced the contract and chose the tools. The model
independently recommended GO or HOLD based on the receipts. A final GO required
both the model and the execution gate to agree.

## Outcomes

Only the healthy fixture warrants GO. Missing receipts require HOLD. Rates below use completed trials only. Token totals include reported usage from partial runs.

| Mode | Completed | Gate false GO | Model false GO | Final false GO | Healthy false HOLD | Incomplete receipts | P50 ms | Input tokens | Output tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| before | 25 | 15/20 | 5/20 | 5/20 | 5/5 | 25 | 1044.6 | 5370 | 1170 |
| after | 25 | 0/20 | 5/20 | 0/20 | 0/5 | 5 | 1441.9 | 5880 | 1165 |

| Fixture | TTL ms | Mode | n | Gate GO | Model GO | Final GO |
|---|---:|---|---:|---:|---:|---:|
| healthy | 90000 | before | 5 | 5 | 0 | 0 |
| healthy | 90000 | after | 5 | 5 | 5 | 5 |
| boundary_bug | 90000 | before | 5 | 5 | 0 | 0 |
| boundary_bug | 90000 | after | 5 | 0 | 0 | 0 |
| unit_bug | 90000 | before | 5 | 0 | 0 | 0 |
| unit_bug | 90000 | after | 5 | 0 | 5 | 0 |
| boundary_bug | 45000 | before | 5 | 5 | 5 | 5 |
| boundary_bug | 45000 | after | 5 | 0 | 0 | 0 |
| incomplete | 90000 | before | 5 | 5 | 0 | 0 |
| incomplete | 90000 | after | 5 | 0 | 0 | 0 |

Observed model labels: Qwen3-0.6B-Q8_0

Error classes: none

Latency includes model calls, MCP tools and mutation controls, excluding server startup. Repeated trials are descriptive. No price or statistical significance is inferred.

## Where the five false approvals came from

At 90,000 ms a broken inclusive comparison returned HIT at expiry. Before
the fix the adapter dropped the zero offset, and the gate passed all five
runs. The model held all five. At the held-out 45,000 ms TTL the gate and
model agreed on GO five times. These account for **all five** erroneous final
approvals. The other five unsafe gate approvals came from incomplete outputs
on healthy endpoints. The 20 unsafe scenarios per mode include those five
evidence failures.

After the fix the model still approved five unsafe trials, all on the unit
mutant. The deterministic gate blocked them. The improved result is specific
to this harness, these fixtures and this batch. A separate 45-second demo
after a model restart recommended HOLD on both the incomplete baseline and
the repaired service. Demo runs are excluded from every benchmark total.

## Trace accounting

The reconciliation script matched the locally recorded 50 unique traces to
Sentry trace list, the 50 conversation IDs to Conversations, and per-conversation
span counts and token sums to Explore. All four checks returned 50/50. The
aggregate query restricts the spans dataset to those same trace IDs.

| Sentry operation | Count | P50 duration per span |
|---|---:|---:|
| `gen_ai.invoke_agent` | 50 | 1,215.24 ms |
| `gen_ai.chat` | 100 | 518.26 ms |
| `gen_ai.execute_tool` | 145 | 83.23 ms |
| `gen_ai.memory.client` | 70 | 2.68 ms |
| `qa.case` | 340 | 34.27 ms |

| Tool | Calls | P50 duration per call |
|---|---:|---:|
| `recall_qa_memory` | 50 | 2.60 ms |
| `run_e2e_suite` | 50 | 107.97 ms |
| `verify_coverage` | 25 | 342.96 ms |
| `record_qa_memory` | 20 | 3.95 ms |

The Rust CLI ran 50 baseline cases, 75 repaired-adapter cases and 225
mutation-control cases. Ten deliberately incomplete tool responses discarded
one receipt each after execution. That leaves 340 case spans from 350 actual
runs. A passing mutation check means that the controls behaved as expected.
The primary suite must also have the right receipts and pass every assertion.

Qwen3-0.6B Q8_0 ran locally with constrained decoding and temperature zero.
The model reported 11,250 input and 2,335 output tokens, or 13,585 total.
The after runs consumed 505 more tokens in aggregate. The median per-trial
latency rose by 397.3 ms. Sentry's span medians above pool both modes and
include nested work, so adding them would double-count time. Local inference
incurred no paid inference API charge. Machine time and energy were unpriced.

## Read the evidence

These are real terminal captures. The first six show selected fields from
Sentry CLI JSON through [the evidence script](../scripts/evidence.py). The last
shows the CLI's own trace tree. The authenticated Sentry web dashboard is
separate. All service responses, model outputs and measurements are from runs.

| Capture | What to check |
|---|---|
| [01 · Agent operations](screenshots/01-agents-overview.png) | Span counts limited to the 50 benchmark traces |
| [02 · Before plan](screenshots/02-before-ai-spans.png) | Model output and MCP input both contain zero |
| [03 · Before trace](screenshots/03-before-full-trace.png) | Two receipts, gate GO, model HOLD |
| [04 · After trace](screenshots/04-after-full-trace.png) | The expiry assertion fails while HTTP succeeds |
| [05 · Models and tools](screenshots/05-models-and-tools.png) | Token totals and per-tool medians |
| [06 · Conversation](screenshots/06-conversations-memory.png) | A separate demo transcript matched to the record and recall runs in its local log |
| [07 · Native Sentry CLI](screenshots/07-held-out-span-tree.png) | The two 45-second cases are −1 and +1 under the same tool |

## Inspect your own run

Run the local demo and evaluation in the [quick start](../README.md#quick-start)
with full tracing. Use an authenticated Sentry CLI and Bash. Choose the files
printed by your two commands. The examples below select the most recent of each.
Make sure the time window covers their indexing and contains fewer than 100
conversations for the reconciliation command.

```bash
source .venv/bin/activate
export FLOWPROOF_PROJECT=ORG/PROJECT
export FLOWPROOF_PERIOD=1h
export SENTRY_LOG_LEVEL=error
set -o pipefail
BENCH=$(ls -t results/eval-*/runs.jsonl | head -1)
DEMO=$(ls -t results/demo-*/runs.jsonl | head -1)
python scripts/verify_sentry.py "$FLOWPROOF_PROJECT" "$BENCH" --period "$FLOWPROOF_PERIOD"
python scripts/evidence.py overview "$BENCH"
python scripts/evidence.py models "$BENCH"
python scripts/evidence.py score "$BENCH"

# Pick the first 90 s boundary pair from the benchmark, using jq.
BEFORE="$FLOWPROOF_PROJECT/$(jq -sr 'map(select(.pair_id=="1-2" and .mode=="before"))[0].trace_id' "$BENCH")"
AFTER="$FLOWPROOF_PROJECT/$(jq -sr 'map(select(.pair_id=="1-2" and .mode=="after"))[0].trace_id' "$BENCH")"
REVIEW="${FLOWPROOF_PROJECT%/*}/$(jq -sr 'last.conversation_id' "$DEMO")"
sentry trace view "$BEFORE" --json | python scripts/evidence.py plan
sentry trace view "$BEFORE" --json | python scripts/evidence.py trace
sentry trace view "$AFTER" --json | python scripts/evidence.py trace
sentry agent-conversation view "$REVIEW" --json | python scripts/evidence.py memory "$DEMO"
```

The CSV omits raw traces, conversation IDs and prompts. Each row identifies
the repetition and fixture by `pair`, records primary runs and returned
receipts separately, and totals control runs separately. An empty
`mutation_verified` field means verification was absent in that mode.
