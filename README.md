# CulinaryMind AI (EECS3311 Stage 2)
AI meal-planning agent with GUI (Tkinter) and CLI sharing one `ServiceController`.

## Setup
1. Python 3.10+ (tkinter and sqlite3 ship with Python). `pip install -r requirements.txt` (pytest only).
2. `cp .env.example .env`, then put your key in `LLM_API_KEY` (never commit `.env`).
   - OpenAI-compatible (OpenAI, Gemini, Groq, OpenRouter, Ollama): set `LLM_PROVIDER=openai`, `LLM_BASE_URL`, `LLM_MODEL`.
   - Anthropic: `LLM_PROVIDER=anthropic`, `LLM_MODEL=<model name>`.

## Run
- CLI: `python -m culinarymind.cli pantry-add milk 1 l --expiry 2026-11-17`
- GUI: `python -m culinarymind.gui` (added in later commits)
- Tests: `pytest`

## CLI examples
    python -m culinarymind.cli pantry-add rice 2 cup
    python -m culinarymind.cli plan-set 1 dinner chicken_stirfry
    python -m culinarymind.cli grocery
    python -m culinarymind.cli export ics plan.ics

## AI agent commands (F02/F03)
    python -m culinarymind.cli plan-generate --days 3 --budget 50 --diet vegetarian --allergen peanut --strategy zero_waste
    python -m culinarymind.cli plan-swap 2 dinner --reason "need a 15 minute option" --max-prep 15
    python -m culinarymind.cli macros
Add `--no-llm` to use the deterministic planner (also used automatically if the LLM call fails).

## All commands
`recipes`, `preferences`, `import-receipt`, `feedback`, `adapt`, `nutrition`, `cook`, `plan-generate`, `plan-swap`, `grocery`, `macros`, `export`.
GUI: `python -m culinarymind.gui` (needs Tkinter; on Homebrew Python: `brew install python-tk`).

---
# Stage 3: AI-Human Collaborative Testing and KUMA Agent Validation

**Architecture.** KUMA starts `java -jar my-agent.jar --eval-session`. The JAR (`java-launcher/src/EvalMain.java`) starts one Python
agent session (`python -m culinarymind.eval_session --eval-session`) and relays the JSON-line protocol. The Python side
(`culinarymind/chat.py`) turns chat text into the same `ServiceController` calls the GUI and CLI use, and keeps pantry, plan
and constraints for the whole Case. Python does not export OpenTelemetry spans, so `telemetry_export_ok` is honestly `false`
and KUMA notes missing trace evidence.

## Setup
1. `pip install -r requirements.txt` (pytest). JDK 17+ and Docker Desktop are needed for the evaluation image.
2. Never commit `.env` or any key. Pass keys with `docker run -e NAME` only.

## Deterministic tests
    python3 -m pytest -q                       # 101 tests, no network
    pip install pytest-cov && python3 -m pytest -q --cov=culinarymind --cov-report=term

## Build the JAR, image and run preflight
    sh java-launcher/build-jar.sh              # creates my-agent.jar
    mkdir -p results
    docker build -t java-agent-eval:course .
    export PREFLIGHT_INPUTS='["add 2 kg rice","plan 2 days under $30, vegetarian, no peanuts","show my grocery list"]'
    docker run --rm -e PREFLIGHT_INPUTS --mount "type=bind,source=$PWD/results,target=/results" java-agent-eval:course python preflight.py

To use the real LLM for planning, also `export LLM_API_KEY LLM_PROVIDER LLM_MODEL LLM_BASE_URL` and add `-e` for each.
Without a key the agent uses its deterministic planner.

## Official KUMA Case (uses credits; run once per Case, ten times)
    read -rsp 'KUMA API key: ' KUMA_API_KEY; echo; export KUMA_API_KEY
    export KUMA_MAX_STEPS=3
    docker run --rm -e KUMA_API_KEY -e LLM_API_KEY -e LLM_PROVIDER -e LLM_MODEL -e LLM_BASE_URL -e KUMA_MAX_STEPS \
      --mount "type=bind,source=$PWD/results,target=/results" java-agent-eval:course
    unset KUMA_API_KEY

## Stage 3: KUMA evaluation (Java launcher + Python agent)
The KUMA runner starts `java -jar my-agent.jar --eval-session`. `java-launcher/src/EvalMain.java` relays the JSON-line protocol to the Python agent (`python -m culinarymind.eval_session --eval-session`), which answers free-text requests through `culinarymind/chat.py`. One session keeps pantry, plan and constraints between turns.

Build and verify (from the repo root; needs JDK 17+, Docker):

    sh java-launcher/build-jar.sh                  # creates my-agent.jar (not committed)
    python -m pytest -q                            # deterministic tests (no network, no key)
    mkdir -p results && docker build -t java-agent-eval:course .
    export PREFLIGHT_INPUTS='["add 2 kg rice","plan 2 days under $30, no peanuts","swap day 1 dinner"]'
    docker run --rm -e PREFLIGHT_INPUTS --mount "type=bind,source=$PWD/results,target=/results" java-agent-eval:course python preflight.py

Official run (uses KUMA credits; enter keys at the prompt, never in files):

    printf 'KUMA API key: '; IFS= read -rs KUMA_API_KEY; echo; export KUMA_API_KEY
    printf 'LLM API key: '; IFS= read -rs LLM_API_KEY; echo; export LLM_API_KEY
    export KUMA_MAX_STEPS=3
    docker run --rm -e KUMA_API_KEY -e LLM_API_KEY -e LLM_PROVIDER=openai -e LLM_MODEL=gemini-3.8-flash \
      -e LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai -e KUMA_MAX_STEPS \
      --mount "type=bind,source=$PWD/results,target=/results" java-agent-eval:course

Behavioural requirements: see `requirement.md` (BR-01..BR-07). Telemetry: the Python agent exports no OpenTelemetry spans, so KUMA reports missing trace evidence; this is stated honestly in the report.
