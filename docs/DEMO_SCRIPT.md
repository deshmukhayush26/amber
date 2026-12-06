# Demo video script (max 5:00)

Record the terminal at a large font. Use the LLM planner (`ANTHROPIC_API_KEY` set) so jobs are not scripted.
Pre-flight: `amber init`, close other windows, run each command once beforehand to know the output.

| Time | Show | Say (about) |
|---|---|---|
| 0:00-0:25 | Title card, then terminal | "Procurement teams lose weeks to late submittals and chasing vendors. Amber Computer takes a job in plain English and carries it through, over days, safely." |
| 0:25-1:25 | `amber submit "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."` then `amber pending` | "It found the submittals more than a week late, looked up vendors, drafted emails. Nothing has been sent. Irreversible actions wait for me." Show `amber mail` is empty. |
| 1:25-2:45 | `amber approve --all --crash-at after_effect:1` | "Now I kill the process at the worst moment: right after an email goes out, before it writes that down." Show the CRASH line. `amber mail` (1 email). `amber resume`, `amber log J-0001 \| grep RECOVERED`, `amber mail` (still 1). "It recovered and did not send twice." |
| 2:45-3:35 | `amber approve --all`, `amber advance 2`, `amber pending` (a question), `amber answer ...` | "Vendors replied days later. One reply had no date, so Amber asked me instead of guessing." |
| 3:35-4:05 | A job it was never built for: `amber submit "Give me a per-vendor summary of overdue submittals: how many each vendor has overdue and the total days overdue. Do not contact anyone."` | "Same agent, different job, no new code." |
| 4:05-4:35 | `amber report J-0001`, `amber poison schedule_risk`, risk job | "Every finding has sources and a confidence. A specialist that cites a record that doesn't exist is rejected, and the item goes to a human." |
| 4:35-5:00 | Terminal: `python -m eval.run_chaos` result table (or slide) | "We kill it at every crash point, hundreds of times: every run ends in exactly the same state, no duplicate emails. It is also an MCP server, so Amber can call it." |

Tips: keep each command's output on screen for 2 to 3 seconds; do not narrate typing; cut dead time.
If you run offline (no key), use `amber submit "Chase every late submittal and tell me which ones will delay the project."` and skip the unseen-job segment.
