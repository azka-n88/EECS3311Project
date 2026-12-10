# Codex prompts (run these yourself in Codex, in the repo folder; paste real excerpts into the report)

1. Repo reading: "Read this repo. Summarize the architecture, entry points, and how culinarymind/chat.py and eval_session.py
   connect to the Java launcher. List risks for the KUMA JSON-line protocol. Do not change files."
2. Integration: "Verify java-launcher/src/EvalMain.java relays the protocol correctly (one JSON line per Input, flush, EOF closes
   the Python session, KUMA_/DEFUZEX_/OTEL_ env not forwarded). Build with sh java-launcher/build-jar.sh and run it with 3
   sample JSON lines. Report results and any bug you find."
3. Tests: "Run python3 -m pytest -q with coverage. Identify untested branches in chat.py and eval_session.py. Propose tests,
   add them, rerun, and report counts."
4. Docker: "Run docker build and the preflight command in README. Diagnose any failure and fix it."
5. Review: "Review requirement.md against what the agent really does. List claims that are not true or not tested."
For each session record: date, prompt, what Codex did, what you accepted/rejected, and why.
