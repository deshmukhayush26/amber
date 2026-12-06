# Devpost submission checklist (deadline Sun 6 Dec 2026, 11:45 pm IST; aim for 6 pm)

- [ ] Track: **Track 01, Amber General Intelligence**. Challenge: **1.1 Amber Computer: any job, end to end**.
- [ ] Division chosen correctly (Students only if every member is a student).
- [ ] 2 to 4 team members added to the Devpost project; names and affiliations listed.
- [ ] Repository is **public** (or shared with the organisers) and the link works in a private browser window.
- [ ] README renders; measured blocks are filled (functional, chaos, LLM metrics). No `_Run ..._` placeholders left.
- [ ] No API keys committed (`git log -p | grep sk-ant` returns nothing; `.env` is ignored).
- [ ] Fresh-machine test: clone, `pip install -e ".[dev]"`, `amber init`, `python -m pytest -q`, one real job.
- [ ] Demo video: 5:00 or less, uploaded (YouTube unlisted or similar), link opens without login.
- [ ] Pitch deck: 8 to 10 slides, uploaded as PDF.
- [ ] Models named with cost and response time per run (README section filled from `eval.run_llm_eval`; a free provider is fine, state it).
- [ ] Data disclosure present (README "Data" section).
- [ ] Submitted, then re-opened the Devpost page to confirm it shows as submitted, not draft.
