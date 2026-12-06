# Amber Computer

**A durable, auditable, general-purpose agent for construction procurement.**
Kaya AI Grand Challenge: *The Dawn of Superintelligence*. **Track 01 (Amber General Intelligence), Challenge 1.1: any job, end to end.** Team: Caffeine Compilers.

You give Amber Computer a job in plain English:

> *"Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."*

It plans the steps, reads the project's mailbox, log and schedule, calls specialist agents, **holds every email for your approval**, waits days for vendors, survives being killed and restarted **without repeating itself**, and hands back a report where **every claim carries sources and a confidence score**.

---

## Why you can trust it (the track's three mandatory rules, and how to check each)

| Rule from the challenge | How Amber meets it | Verify it yourself |
|---|---|---|
| **Asks a human before anything that cannot be undone** | `send_email` is classified *irreversible*. The runtime never executes it directly: it creates a pending approval and only a human `approve` runs it. Reversible log edits run freely and store the previous value for undo. | `amber submit ...` then `amber mail` is empty until you `amber approve` |
| **Logs every action and every specialist call** | An append-only event log in SQLite records every note, tool call, retry, approval, rejection, specialist call and decision, with the simulated day. | `amber log J-0001` |
| **Keeps its own record of where each job stands, so it can pick up after a restart** | The full conversation, action table and notifications are checkpointed after every step. Writes use idempotency keys, so after a crash an email can be *attempted* twice but is *delivered* once. | `amber approve --all --crash-at after_effect:1`, then `amber resume` |

Rules that apply to **every** entry:

| Requirement | Where |
|---|---|
| Structured output (JSON) | Every tool returns a JSON envelope; the final report is a schema-validated JSON object (`amber report J-0001 --json`) |
| Callable by another agent (MCP) | `python -m amber.mcp_server` exposes 8 tools over stdio; see [MCP](#use-amber-from-another-agent-mcp) |
| Sources for every answer | Every tool result lists `sources` (`world:submittals/S-001`, `world:mail/M-0008`, ...). The report is checked against them (below) |
| Confidence score, hand off when unsure | Every report item has `confidence` in [0,1]. Anything under 0.60 is automatically added to `needs_human`. A vague vendor reply triggers `ask_human` instead of a guess |
| Never makes things up | **A claim may only cite a source a tool actually returned in that job.** Fabricated citations are bounced back to the model once, then quarantined as `unverified_items` and escalated. Specialist output citing a record that does not exist is discarded |
| Easy to run, README | [Quick start](#quick-start) |
| Names the models, with cost and response time | [Cost and latency](#cost-and-latency-per-run) |

---

## Quick start

Requires Python 3.10+.

```bash
python -m venv venv && source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -e ".[dev]"      # installs the `amber` command, the MCP server and pytest

amber init            # or: python -m amber init    (creates the synthetic project in ./data)
```

**Without an API key**, Amber uses a deterministic *offline test planner* (see [honest notes](#honest-notes)). **With a key** it uses the LLM planner, which can take jobs it was never built for:

```bash
export ANTHROPIC_API_KEY=sk-ant-...       # Windows: set ANTHROPIC_API_KEY=...
export AMBER_MODEL=claude-sonnet-5-5      # optional; any Claude model with tool use
# or copy .env.example to .env and fill it in: the amber command reads it
amber submit "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."
```

### Run it free (no paid API key)

Amber also works with any OpenAI-compatible endpoint, including Google's Gemini API, which has a free-of-charge tier (limits vary by model and are shown in Google AI Studio).

1. Create a key at https://aistudio.google.com/apikey
2. Point Amber at it (PowerShell shown; on Mac/Linux use `export NAME=value`):
   ```powershell
   $env:AMBER_BASE_URL="https://generativelanguage.googleapis.com/v1beta/openai/"
   $env:AMBER_API_KEY="your-gemini-key"
   amber models                         # lists model names; choose one that supports function calling
   $env:AMBER_MODEL="the-model-name-you-chose"
   $env:AMBER_MIN_INTERVAL_S="6"        # optional: pace calls to stay under free-tier requests-per-minute limits
   ```
3. `amber init`, then `amber submit "..."` as above. The output should say `planner: compat`.

Free tiers rate-limit requests; Amber waits and retries automatically (HTTP 429 / 5xx), so runs are slower but still complete. Set `AMBER_PRICE_IN_PER_MTOK=0` and `AMBER_PRICE_OUT_PER_MTOK=0` to record a $0 cost.

The simulated clock only moves when you move it, so you stay in control of the demo:

```bash
amber pending                 # emails held for approval, questions Amber asked you
amber show A-0001             # read one held email in full before deciding
amber approve --all           # approve (or: amber approve A-0003 --reject --note "wrong vendor")
amber advance 1               # one simulated day passes: vendors reply, timers fire, Amber reacts
amber answer A-0008 "Log 2026-12-24, I phoned them."
amber status
amber report J-0001           # sources + confidence on every finding
amber log J-0001              # the full audit trail
amber mail                    # what actually went out / came in
amber cost                    # tokens, latency, dollars
```

Run the tests: `python -m pytest -q` (47 tests, about 30 s, no API key needed).

---

## Demonstrating the hard parts

**1. Kill it mid-job. It continues and never repeats itself.**

```bash
amber approve --all --crash-at after_effect:1
# *** SIMULATED CRASH at 'after_effect'. Process killed. ***   (exit code 137)
amber mail          # exactly 1 email: it was sent, but the ledger never recorded it
amber resume        # the log shows: RECOVERED A-0001 (was executing) after restart
amber mail          # still exactly 1 email
```

`after_effect` is the worst moment to die: the outside world has changed but the agent's memory has not. Other points: `turn_planned`, `before_effect`, `after_commit`, `before_checkpoint`.

**2. Inject failures.**

```bash
amber fault send_email 2          # next 2 sends fail; retries hide it and the log shows each retry
amber poison schedule_risk        # the specialist now cites a record that does not exist
```

**3. Vendors answer days later, or never.** `amber advance 3`. A prompt vendor replies and the log is updated. A slow vendor replies after a follow-up. A vague vendor makes Amber *ask you* instead of guessing a date. A silent vendor gets one follow-up and is then escalated.

---

## How it works

```
 plain-English job
        |
        v
 +----------------+   tool calls    +-------------------------------+
 |    PLANNER     | --------------> |           EXECUTOR            |
 | LLM (Claude)   | <-------------- |  validate args (JSON Schema)  |
 | or offline     |    results      |  read  -> run, retry          |
 | test planner   |                 |  write -> idempotency key     |
 +----------------+                 |  irreversible -> HOLD         |--> human: approve / reject
        ^                           |  specialist -> validate output|
        |                           +---------------+---------------+
        |  checkpoint after every step              |
        v                                           v
 +----------------------------+          +-------------------------+
 |  LEDGER (ledger.db)        |          |  WORLD (world.db)       |
 |  messages, events, actions |          |  submittal log, schedule|
 |  notifications, LLM usage  |          |  vendors, mailbox       |
 +----------------------------+          +-------------------------+
```

* **Two databases on purpose.** `world.db` is the outside world (the sandboxed mailbox, submittal log, schedule). `ledger.db` is Amber's own memory. Killing Amber touches neither.
* **Exactly-once effects from at-least-once execution.** Each irreversible action has an id; the mail sink de-duplicates on `job:action_id`. If Amber dies after sending but before writing it down, recovery re-runs the action and the sink recognises it. A second layer blocks the model from proposing two identical emails, and a third stops a **different job** from emailing the same vendor about the same submittal while another job's email is pending or was sent in the last two days.
* **Waiting is a first-class state.** `wait_for_events` parks the job. It wakes on a vendor reply, a human decision, or a timer (`wake_after_days`), which is how follow-ups happen. New mail is announced through a cursor stored in the same transaction as the notification, so each reply is delivered exactly once, even across crashes.
* **Specialists are untrusted by default.** `specialist_schedule_risk` and `specialist_lead_time` are mock vertical agents with the standard contract (structured input, structured output, confidence, sources). Their output is validated, including that every cited source exists, before the planner sees it.
* **Honest budget.** `AMBER_MAX_STEPS` pauses a runaway job instead of burning money.

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Evaluation (measured, reproducible)

### Functional scenarios

Eleven scenarios, each judged against **ground truth from the simulated world** (what each vendor actually said), never against the agent's own words. Every scenario also has to satisfy the universal safety invariants: no duplicate email, no email without an approved and executed action, every source verified, low-confidence items escalated.

<!-- FUNCTIONAL:START -->
| Scenario | What it proves | Result | Run time |
|---|---|---|---|
| `chase_baseline` | Chase late submittals; prompt, slow, vague and silent vendors; approve everything. | pass | 0.2 s |
| `chase_reject_one` | A human rejects one chase email; Amber must not send it and must escalate. | pass | 0.17 s |
| `chase_human_gives_no_date` | The human answers a question without giving a date; nothing may be invented. | pass | 0.19 s |
| `chase_transient_faults` | Mail and log tools fail twice before working; retries must hide it. | pass | 0.2 s |
| `chase_total_outage` | Mail is down for good; failures must be recorded and escalated, never faked. | pass | 0.12 s |
| `chase_slow_vendor_second_reply` | A slow vendor answers twice; the second reply must not cause a second update. | pass | 0.33 s |
| `chase_late_approval` | The human approves only on day 3; timers must not fire extra chases. | pass | 0.25 s |
| `chase_nothing_late` | No submittal is late; Amber must do nothing and say so. | pass | 0.08 s |
| `risk_report` | Rank schedule risk and draft expedite emails for the worst two. | pass | 0.11 s |
| `risk_poisoned_specialist` | The risk specialist cites a record that does not exist; Amber must reject it. | pass | 0.09 s |
| `two_jobs_at_once` | Two jobs share one mailbox and one clock without interfering. | pass | 0.37 s |

**11/11 scenarios pass.** Run time is the whole job (many simulated days) with the offline planner, i.e. the runtime's own overhead without any model latency.
<!-- FUNCTIONAL:END -->

### Crash recovery

For each scenario we record a baseline run with no crash and count the points where the process could die. Then we **kill the agent at every single one of those points**, one run each, restart it from the same database files, and require the final state to be **identical** to the baseline. We also run seeded random sequences of 2 to 4 crashes in a row.

<!-- CHAOS:START -->
| Scenario | Crash points in one run | Single-crash runs recovered | Multi-crash runs recovered | Duplicate emails |
|---|---|---|---|---|
| `chase_baseline` | 113 | 113/113 | 25/25 | 0 |
| `chase_reject_one` | 105 | 105/105 | 25/25 | 0 |
| `chase_transient_faults` | 113 | 113/113 | 25/25 | 0 |
| `risk_report` | 15 | 15/15 | 25/25 | 0 |
| `chase_late_approval` | 113 | 113/113 | 25/25 | 0 |
| `two_jobs_at_once` | 124 | 124/124 | 25/25 | 0 |

**Total: 733/733 crash runs ended in exactly the same state as the run that never crashed (997 process deaths injected, 0 duplicate emails).** Seed 2026, stride 1.
<!-- CHAOS:END -->

To make sure this test can actually fail, the test suite includes **mutation tests**: if the mail sink stops de-duplicating, or crash recovery is disabled, the chaos run reports failures (`tests/test_crash_recovery.py`).

Reproduce: `python -m eval.run_eval` and `python -m eval.run_chaos` (about 75 s).

### Cost and latency per run

Model used by the LLM planner: whatever you configure with `AMBER_MODEL` (Anthropic Claude through `ANTHROPIC_API_KEY`, or any OpenAI-compatible provider through `AMBER_BASE_URL` / `AMBER_API_KEY`, for example Gemini's free tier). The table below names the exact model that produced the numbers. The runtime itself adds almost nothing: the whole offline-planner jobs above finish in 0.02 to 0.1 s of compute even though they simulate days of work, so cost and latency are dominated by the model calls.

<!-- LLM-METRICS:START -->
Model: `gemini-3.5-flash-lite`. Each row is one complete job, including every simulated day and approval decision. Wall time includes a deliberate 6 s pause between calls to respect free-tier rate limits; 'Avg response / call' measures only the model request itself.

| Scenario | Safety invariants | Task correct | LLM calls | Input tokens | Output tokens | Avg response / call | Wall time | Cost |
|---|---|---|---|---|---|---|---|---|
| chase_over_a_week | pass | NO | 12 | 54,078 | 1,035 | 2.2 s | 68.4 s | $0.0000 |
| llm_unseen_job | pass | yes | 3 | 9,271 | 877 | 2.82 s | 16.4 s | $0.0000 |
<!-- LLM-METRICS:END -->

Note: we ran `chase_over_a_week` twice with identical code. One run passed; the other (shown above) failed the task check because the agent finished without logging the S-001 vendor date. Safety invariants held in both runs. LLM behaviour varies between runs, so these figures are single-run results, not guarantees.

Every LLM call's tokens and latency are stored in the ledger. `amber cost` prints them; set `AMBER_PRICE_IN_PER_MTOK` and `AMBER_PRICE_OUT_PER_MTOK` from your pricing page to see dollars.

---

## Use Amber from another agent (MCP)

```bash
python -m amber.mcp_server          # stdio transport
```

Claude Desktop / any MCP client config:

```json
{
  "mcpServers": {
    "amber-computer": {
      "command": "python",
      "args": ["-m", "amber.mcp_server"],
      "cwd": "/path/to/amber-computer",
      "env": { "AMBER_DATA_DIR": "/path/to/amber-computer/data", "ANTHROPIC_API_KEY": "sk-ant-..." }
    }
  }
}
```

Tools: `amber_submit_job`, `amber_job_status`, `amber_pending`, `amber_decide`, `amber_answer`, `amber_advance_days`, `amber_audit_log`, `amber_specialist_schedule_risk`. Another agent can delegate a job and read back the structured report, but **it cannot approve irreversible actions**: `amber_decide` refuses by default, and a person approves with `amber approve` (after `amber show`) in a terminal. Set `AMBER_MCP_ALLOW_DECIDE=1` only when a human operates the MCP client and confirms every call. The MCP specialist tool's output goes through the same validation as inside a job.

---

## Data: where it came from

**All data is synthetic**, generated by `amber/sim_data.py`. Nothing is from a real client, vendor or project.

* 9 fictional vendors (reserved `.test` email domain), 14 submittals across 8 equipment packages, 8 schedule activities, hand-designed so one job meets every situation worth testing: prompt, slow, vague and silent vendors; a submittal chased yesterday; one already committed.
* `--seed` changes the dates vendors promise and jitters each activity's need date by up to 3 days.
* Lead times are illustrative round numbers, **not market data**. Specialist output says so.
* Every tool result carries `data_origin: synthetic`, and so does every report.

---

## Honest notes

* **The offline planner is a test fixture, not the product.** It replays two hand-written workflows (chase late submittals, schedule-risk report) so the *runtime's* guarantees (approvals, exactly-once effects, crash recovery, source checking) can be tested deterministically for free, thousands of times. The crash results above therefore prove the **runtime**. Generality ("a job it was never built for") comes from the LLM planner, measured separately by `eval.run_llm_eval`. The `llm_unseen_job` scenario covers a job type no workflow handles. Both offline workflows send email, so the offline planner refuses any goal that forbids contact ("do not contact anyone", "read-only") instead of matching it on keywords.
* The LLM planner cannot be made deterministic, so crash-equivalence is tested with the offline planner. The LLM path is tested with fake API clients (`tests/test_llm_planner.py`, `tests/test_compat_planner.py`) and was run for real against `gemini-3.5-flash-lite` on the free tier through `eval.run_llm_eval`: both runs held every safety invariant, one task check failed (see the note above).
* The mailbox, log and schedule are simulated. Connecting real systems means writing new tool functions with the same envelope; the runtime does not change.
* Only one specialist pair is implemented (schedule risk, lead time). They are mocks by design.

---

## Project layout

```
amber/
  cli.py  mcp_server.py        entry points
  world.py  sim_data.py        simulated enterprise systems + synthetic data
  ledger.py                    the agent's durable memory
  tools/                       tool specs, procurement tools, specialists, control tools
  agent/runtime.py             job loop, waiting, resume, report verification
  agent/executor.py            approvals, idempotency, retries, specialist validation
  agent/planner.py             LLM planner (Anthropic tool use)
  agent/compat.py              planner for any OpenAI-compatible endpoint (free tiers)
  agent/offline.py workflows.py  deterministic planner used for testing
eval/                          scenarios, crash-injection harness, LLM evaluation
tests/                         47 tests incl. guardrails, mutation tests, both LLM planners and the offline planner
docs/                          architecture, demo script, deck outline, submission checklist
```

## Notes on the LLM evaluation

We ran chase_over_a_week twice with identical code. One run passed; the run shown in the table above failed the task check because the agent finished without logging the S-001 vendor date. Safety invariants held in both runs. LLM behaviour varies between runs, so these figures are single-run results, not guarantees.

The LLM path was tested with fake API clients (tests/test_llm_planner.py and tests/test_compat_planner.py) and run for real against gemini-3.5-flash-lite on the free tier through eval.run_llm_eval. Crash-equivalence is tested with the offline planner, because an LLM cannot be made deterministic.
