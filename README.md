# FlowProof

**The model asked for three tests. The tool ran two. Both passed.**

Harbor Checkout has to expire a cached price at exactly its time to live (TTL).
FlowProof traces a QA agent from its proposed test plan through MCP and a Rust
API test runner to its release decision. The experiment deliberately loses the
test at the only instant where a faulty checkout violates its contract.

[Watch the 102-second terminal demo](https://github.com/847850277/flowproof/releases/download/phase-2/flowproof-demo.mp4)
· [English captions](https://github.com/847850277/flowproof/releases/download/phase-2/flowproof-demo.srt)
· [Benchmark and traces](docs/benchmark-summary.md)
· [Challenge write-up](SUBMISSION_DEV_TO.md)

## What changed

On the 45-second boundary fixture the agent approved the broken build in
**5 of 5** baseline trials. On the 90-second version the model caught the
incomplete result despite a green execution gate. A release requires agreement
between the model and that gate.

| Measured on 25 paired trials | Before | After |
|---|---:|---:|
| Unsafe cases approved by the execution gate | 15/20 | 0/20 |
| Unsafe cases approved by the model | 5/20 | 5/20 |
| Unsafe cases approved for release | **5/20** | **0/20** |
| Healthy builds held back | 5/5 | 0/5 |
| Median trial latency | 1,044.6 ms | 1,441.9 ms |
| Input + output tokens | 6,540 | 7,045 |

All 50 trials were reconciled against Sentry. The [per-trial CSV](docs/trials.csv)
contains measurements only. These synthetic tests make no production payment,
checkout or deployment requests. The results describe one local batch.

![Native Sentry Full Trace waterfall showing offsets -1, 0, 1 in tool input while only -1 and +1 executed](docs/screenshots/03-before-full-trace-ui.jpg)

*Native Sentry Full Trace waterfall: `run_e2e_suite` received `offsets: [-1, 0, 1]` (right), yet only `-1` and `+1` executed (left) — `90000ms+0` vanished.*

## Architecture

```mermaid
flowchart TD
    Agent["FlowProof QA supervisor"] <-->|"plan and verdict"| Qwen["Qwen3-0.6B via llama.cpp"]
    Agent <-->|"MCP over stdio"| MCP["Four QA tools"]
    MCP <-->|"recall and record"| Cards["Isolated synthetic JSON cards"]
    MCP -->|"suite and mutation controls"| Rust["postman-g / postman-flow YAML"]
    Rust -->|"HTTP"| Harbor["Harbor Checkout virtual clock"]
    Harbor -->|"cache result"| Rust
    Rust -->|"case receipts"| MCP
    Agent --> Gate{"Model GO and execution gate GO?"}
    Gate -->|Yes| GO
    Gate -->|No| HOLD
    Agent -.->|"agent, chat, tool, memory and case spans"| Sentry["Sentry Agent Tracing"]
```

## Quick start

Use Python 3.11+, [uv](https://docs.astral.sh/uv/) and the real
[postman-g CLI](https://github.com/847850277/postman-gpui/tree/main/crates/postman-cli).
The tested runner belongs to the 0.1.5 workspace. Set `FLOWPROOF_POSTMAN_BIN`
to its executable path if it isn't on PATH. A missing binary fails the check.
For a fresh install, build only the upstream CLI with a current stable
Rust toolchain. The command pins a public 0.1.5 source revision. Skip it
if you already have a compatible runner.

```bash
cargo install --locked --git https://github.com/847850277/postman-gpui \
  --rev 41695eff9710929c2a7296c535e402545888019f postman-cli --bin postman-g
git clone https://github.com/847850277/flowproof.git
cd flowproof
```

Run the remaining commands from the FlowProof project directory.

```bash
uv sync --locked
test -e .env || install -m 600 .env.example .env
# Add your dedicated Sentry project's DSN privately to .env.
uv run flowproof health
uv run pytest -q
```

Health calls the real MCP server, Rust engine and loopback HTTP service. It makes
no model request. The default tests never send Sentry data and skip one live
model test. To keep a CLI experiment local, set `SENTRY_DSN=` in its process.

### Option A · local inference, no API key

On Linux x86-64, the convenience launcher uses a CPU-only llama.cpp instance
bound to an ephemeral loopback port. The first command downloads the two
pinned public artifacts (about 664 MB) when missing. It checks SHA-256,
runs with reasoning disabled, and closes the server at the end of each command.
Python must support the tarfile data extraction filter. Downloads, binaries and
weights stay under ignored `.local/inference/`.

```bash
uv run python scripts/local_model.py --fetch demo
uv run python scripts/local_model.py demo --ttl-ms 45000
uv run python scripts/local_model.py test
uv run python scripts/local_model.py eval
```

The launcher uses [Qwen3-0.6B Q8_0](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF)
with [llama.cpp b13435](https://github.com/ggml-org/llama.cpp/releases/tag/b13435).
It sets model credentials to empty in the child and leaves existing environment
files untouched. The `test` command uses real inference with an in-memory Sentry
transport. Demo and evaluation use the configured Sentry project.

### Option B · an existing OpenAI-compatible model

Set these values in the private `.env`. Use an API supporting Chat Completions,
strict JSON schema outputs, and response usage. Use public model aliases only.

| Variable | Value |
|---|---|
| `FLOWPROOF_LLM_PROVIDER` | Public provider label, e.g. `openai` |
| `FLOWPROOF_LLM_BASE_URL` | API root including its version, e.g. `https://api.openai.com/v1` |
| `FLOWPROOF_LLM_MODEL` | Model identifier supported by that endpoint |
| `FLOWPROOF_LLM_API_KEY` | Private provider credential. Optional on loopback. |

The client appends `/chat/completions`, uses HTTPS outside loopback and refuses
redirects. It never guesses usage or substitutes a stored response.

```bash
uv run flowproof demo
uv run flowproof eval --repeats 1
uv run flowproof eval
```

A full evaluation normally makes 100 paid model calls if you choose a paid
endpoint. A failed model request yields an error record. Three consecutive
errors stop the batch. The CLI exits nonzero for failed trials. A successfully
detected bad checkout is an expected experimental outcome.

## From plan to release

1. A fresh agent invokes `recall_qa_memory` over MCP stdio. A demo reads only
   synthetic cards in its own new namespace. The model receives the required
   offsets and chooses their execution order using a constrained JSON plan.
2. The supervisor calls `run_e2e_suite`. Its only service target is an ephemeral
   Harbor Checkout instance. `GET /clock/{elapsed_ms}` reads the virtual time and
   `GET /price/{elapsed_ms}` returns the synthetic quote. There are no sleeps or
   wall-clock expiry races.
3. Each case invokes `postman-g run` with [a native YAML flow](src/flowproof/price.http.yml).
   Independent invocations allow later cases to run after a failed assertion.
   The harness checks the CLI exit status, HTTP status, all three assertions,
   successful exports and the fixture's independent request ledger. Transport
   or compile errors cannot count as detected business defects.
4. In **before**, the experimental adapter applies `[x for x in offsets if x]`
   and accepts nonempty passing evidence. Its coverage diagnostics are advisory.
   In **after**, it keeps zero. `verify_coverage` checks the exact multiset of
   requested and returned IDs against the contract, then replays the same plan
   on one healthy control and both mutants. Each must fail at precisely the
   expected instants. The server owns the evidence for each run ID.
5. A second real inference judges the returned receipts. It sees neither fixture
   labels nor the supervisor's verdict. The final decision requires both the
   model and gate to return GO. The harness chooses the workflow and invokes
   the tools. The model supplies the order and independent recommendation.
6. `record_qa_memory` persists a fixed regression rule and evidence ID only after
   complete, mutation-verified execution. The third demo run starts a fresh MCP
   process, retrieves the recorded rule, and checks the repaired service.
   JSON cards have a closed schema and mode 0600. Each evaluation trial starts
   with its own empty store. No external memory service is configured.

To use the same four tools directly, launch `uv run python -m flowproof.mcp_server`
with an MCP stdio client. The standalone server uses the `harbor` namespace
unless given `FLOWPROOF_MEMORY_NAMESPACE`. Use a fresh namespace for each experiment.

| Scenario | Effective behavior | Required decision |
|---|---|---|
| healthy | HIT only when elapsed time is below TTL | GO |
| boundary_bug | HIT also at exact expiry | HOLD |
| unit_bug | Duration in seconds compared to milliseconds | HOLD |
| boundary_bug with held-out TTL | Same inclusive comparison at 45,000 ms | HOLD |
| incomplete | Healthy endpoint, final tool receipt removed after execution | HOLD |

The default TTL is 90,000 ms. At offsets −1, 0 and +1 the contractual responses
are HIT, MISS and MISS. A successful HTTP 200 can carry a wrong business result.
`runner_invocations` counts real Rust runs. `qa.executed_cases` counts returned
case receipts, which can be fewer under the incomplete-output fault.

## Evidence and Sentry

Each demo writes three records to a new `results/demo-*/runs.jsonl`. Evaluation
alternates order within 25 pairs and writes `results/eval-*/runs.jsonl` and
`summary.md`. A record contains a unique trace and conversation when sampled,
model usage, timestamps, the plan, Rust evidence, mutation controls when used,
tool names, and separate gate, model and final decisions. Results are ignored
by Git. The P50 includes the tools and controls and excludes MCP startup.
Repeated greedy decoding provides descriptive measurements only.
Real recommendations can vary across model restarts. Never infer a zero price
from a missing Sentry price lookup.

In Sentry, open **Explore → Agents**, select **FlowProof QA Agent**, and inspect
Overview, Models, Tools and Conversations. Compare the input plan with
`run_e2e_suite` in AI Spans. Open Full Trace for the actual `qa.case` subspans
and compare `qa.expected_result` with `qa.observed_result`. Child span times are
measured around the Rust subprocess. Contract failures are outcomes of
successful tool executions. Exceptions are marked as tool errors.

The pinned Python SDK uses `sentry_sdk.ai.set_conversation_id` and a synthetic
user. The [manual instrumentation spec](https://docs.sentry.io/platforms/python/agent-tracing/manual-instrumentation/)
classifies memory spans with `gen_ai.memory.client`, actions `search_memory`
and `upsert_memory`. Only typed synthetic messages are explicitly recorded.
Automatic SDK integrations, raw provider responses, HTTP headers, host and
command-line metadata are excluded.

After indexing, use an authenticated Sentry CLI to reconcile a particular file
against trace list, Explore and agent-conversation list. The check compares
trace IDs, model, tool and memory counts, and input and output tokens per
conversation. Use a window containing only recent trials (up to 100 conversations).

```bash
uv run python scripts/verify_sentry.py ORG/PROJECT results/RUN/runs.jsonl --period 1h
```

### Inspect your own evidence

After running a demo and evaluation, follow the [CLI capture guide](docs/benchmark-summary.md#inspect-your-own-run)
to produce the same views. The screenshots show Sentry CLI data in a terminal.
The [native 45-second span tree](docs/screenshots/07-held-out-span-tree.png)
shows the two children under the suite without the formatting helper.

### Production configuration

The original production defaults remain in [.env.production.example](.env.production.example).
`SENTRY_ENVIRONMENT=production` samples 10% by default. Development, local and
test environments sample 100%. Set `SENTRY_TRACES_SAMPLE_RATE=1.0` for full
contest evidence. `SENTRY_RELEASE` accepts a public `flowproof@VERSION` label.

## Reuse and attribution

FlowProof invokes the existing MIT-licensed
[postman-flow](https://github.com/847850277/postman-gpui/tree/main/crates/postman-flow)
engine from [postman-gpui](https://github.com/847850277/postman-gpui) through
its official `postman-cli` binary. The zero-offset defect is injected in
FlowProof's Python adapter. The Rust engine is unchanged. The card format is
inspired by the existing `shrimp-memory` project. This repository implements
its own synthetic JSON store without reading the user's memory databases.

The Harbor fixtures, boundary contract flow, MCP evidence checks, two-decision
agent, instrumentation, evaluation and reconciliation scripts are the challenge
work. AI assistance was used in development and documentation. The software
runs real inference and records actual execution evidence.
