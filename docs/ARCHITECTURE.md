# Architecture notes

## The job loop (`amber/agent/runtime.py`)

A job is a conversation between a **planner** and the **executor**, checkpointed to SQLite after every step.
On any start-up the runtime inspects the tail of the history:

| Tail of the saved history | Meaning | Action |
|---|---|---|
| user message (all results in) | planner owes the next turn | call the planner |
| assistant tool call, no result | crashed mid-step | run the call again (writes are idempotent) |
| assistant `wait_for_events`, no result | job is parked | resume only if a notification or timer is ready |

Job statuses: `RUNNING`, `WAITING`, `COMPLETED`, `FAILED`, `PAUSED` (step budget reached).

## Action lifecycle (`amber/agent/executor.py`)

```
read tool        -> run (retry on transient error) -> log
reversible write -> approved -> executing -> executed         (previous value stored for undo)
irreversible     -> pending_approval --human--> approved -> executing -> executed
                                      \--human--> rejected
                    executing -> failed (after N attempts)
```

* Idempotency key = `job_id:action_id`, passed to the tool; the mail sink de-duplicates on it.
* `recover()` re-runs anything left in `approved` or `executing`, so a crash between "email sent" and "ledger updated" cannot lose or double an action.
* Semantic de-duplication: an identical irreversible action (same tool, same arguments) in the same job is refused, even if a model proposes it twice.

## Crash points (`amber/agent/hooks.py`)

| Hook | Moment | Why it matters |
|---|---|---|
| `turn_planned` | model turn saved, nothing run | resume must run the saved calls, not re-plan |
| `before_effect` | about to touch the outside world | no effect yet; safe to repeat |
| `after_effect` | outside world changed, ledger not told | the dangerous window: must not repeat the effect |
| `after_commit` | ledger up to date | nothing to recover |
| `before_checkpoint` | tools ran, results not yet saved | re-run reads, writes are suppressed |

## Trust pipeline

1. Every tool result has `sources`; the runtime accumulates them per job (`seen_sources`).
2. `submit_report` is validated against a JSON Schema and against `seen_sources`.
3. First failure: the model gets the problems back and may fix them. Second failure: invalid items move to `unverified_items` and into `needs_human`; they are never presented as findings.
4. Confidence below 0.60 is auto-escalated.
5. The runtime attaches ground truth the model cannot alter: the action list with final statuses, open questions, and LLM usage.
6. Specialist output is validated (schema, confidence range, sources exist) before the model sees it.

## Extending

* **A new tool:** add a `ToolSpec` in `amber/tools/` with `effect` of `none`, `reversible` or `irreversible`. The safety behaviour follows from the effect; nothing else to wire up.
* **A new specialist:** return `data` with `confidence` and `sources`, set `specialist=True`.
* **A real system:** replace the function body (e.g. IMAP/SMTP, a project-management API). Keep the envelope and send the idempotency key to systems that support one.
