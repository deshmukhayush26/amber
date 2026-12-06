# Pitch deck outline (8 to 10 slides)

1. **Title.** Amber Computer: the colleague who does the chasing, and never repeats itself. Team Caffeine Compilers. Track 01 / 1.1. Division.
2. **Problem.** Late submittals and vendor chasing quietly eat schedule float. Today a person does every step across email, logs and schedules. Quote the cost of one missed item.
3. **What we built.** One sentence, one screenshot of `amber report` with sources and confidence.
4. **How a job runs.** Plan, tools, hold irreversible actions for approval, wait days, wake on reply or timer, report. Use the architecture diagram.
5. **Trust by construction.** Three guarantees: asks before irreversible actions; every claim cites a source the tools actually returned; unsure means ask a human (confidence below 0.60 auto-escalates).
6. **Survives restarts.** Idempotency keys, two databases, the `after_effect` crash window. Show the demo moment.
7. **Proof.** Insert the measured tables from the README: functional scenarios and crash-recovery results (every crash point, identical final state, 0 duplicate emails). Mention mutation tests prove the test can fail.
8. **Generality.** Same agent on jobs it was never built for (LLM planner), plus specialists via a standard contract and validated output. Callable as an MCP server.
9. **Cost and speed.** Insert the measured table from `eval.run_llm_eval`: model, tokens, response time, cost per job.
10. **Round 2 and roadmap.** Real mailbox/IMAP and project-system adapters, more specialists (bid leveling, compliance), approvals by phone, using the Kaya specialist contract.

Design tips: one idea per slide, big numbers, screenshots of real terminal output, no stock imagery.
