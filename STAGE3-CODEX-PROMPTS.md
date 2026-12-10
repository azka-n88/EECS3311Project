# Codex prompts for Stage 3 (paste one at a time; save each prompt and Codex's reply for the report)

Open Terminal in the repo folder, start Codex there, then:

1. READ: "Read this repository. Summarise how the Stage 3 evaluation path works: Dockerfile, requirement.md, java-launcher/src/EvalMain.java, culinarymind/eval_session.py, culinarymind/chat.py. List any bug or mismatch you see between them and the KUMA protocol in java_session.py and evaluate.py. Do not change files yet."
2. BUILD: "Build my-agent.jar with sh java-launcher/build-jar.sh, then run python -m pytest -q. Report the exact commands, test counts and any failure."
3. DOCKER: "Run docker build -t java-agent-eval:course . and fix only Dockerfile/.dockerignore problems. Show the diff."
4. PREFLIGHT: "Run the preflight command from the README with PREFLIGHT_INPUTS set. Do not print or ask for any API key. Report PASS/FAIL and the capture notes."
5. VERIFY: "Review my git diff and tell me if anything secret (keys, .env, results/) would be committed."

Never paste API keys into Codex. Screenshot or copy each exchange.
