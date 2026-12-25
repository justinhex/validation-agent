# Validation Agent

An AI agent that does a test engineer's job — requirements in, tested product out. The focus is HIL validation on real hardware, starting with embedded systems. The ultimate vision is to test everything — pure software, apps, games, any product that needs validation.

> Work in progress. The requirements parser, input loader, model layer (LangChain ChatOpenAI), config layer, multi-agent state, CI, and the demo DUT core (ECU, DoorControlModule, BodyControlModule, window_api) are done; the LangGraph multi-agent graph, test generation, the Python bench, and log triage are on the roadmap below.

## The problem

Validation is slow because a test engineer does the same mechanical work on every program: read the requirement, write the test, write the glue code, run the bench, read the log, find the fault. On a HIL bench, that work is slow, expensive, and repetitive — and it is all automatable.

The goal of this project is to automate the test engineer's entire job with AI, starting with HIL validation: requirements in, tested product out, no human in the loop for the mechanical parts.

## What this will do

1. **Requirements → BDD tests** — feed in a requirements document, get permanent pytest-bdd feature files. An LLM writes the test cases like a test developer: one scenario per behavior, Given-When-Then, every scenario tagged with its requirement ID.
2. **BDD → test automation scripts** — the feature files are turned into executable test scripts (pytest-bdd step definitions driving the bench) automatically, so the tests run without hand-writing glue code.
3. **Run the tests** — run the generated pytest suite on the bench (simulated DUT now, real hardware later) and get a pass/fail report with logs.
4. **Log triage** — feed in a test log, get a ranked list of anomalies with a suspected root cause and a suggested next check.

The agent's capabilities are packaged as agent skills in `skills/` — one skill per capability.

## Status

- [x] Requirements parser — reads a requirements doc into Requirement objects (`src/validation_agent/helpers/requirements_parser.py`)
- [x] Input loader — loads the files a planner lists into memory (`src/validation_agent/helpers/input_loader.py`): parses the planner JSON, validates each path stays inside the pack root and exists, returns `{relative_path: file_contents}`; `ValueError` on malformed JSON, escaping paths, or empty/missing `files`; `FileNotFoundError` only when a file is genuinely missing inside the pack
- [x] Demo requirements — power-window requirements (`input/requirements/requirements_power_window.md`)
- [x] Model layer — LangChain ChatOpenAI factory (`src/validation_agent/model.py`): `create_chat_model` builds a configured ChatOpenAI per agent (base URL, model, key, temperature, max_tokens, num_ctx, timeout); points at the local Ollama endpoint or any OpenAI-compatible API
- [x] Config layer — loads settings from `.env` (`src/validation_agent/config.py`): `Settings` holds a `models` dict keyed by lowercase role name, so each LLM role gets its own endpoint (`<ROLE>_BASE_URL` / `<ROLE>_MODEL` / `<ROLE>_API_KEY`); roles are discovered by scanning for `*_BASE_URL`, so adding a role is three lines in `.env` with no code change; shared parameters (temperature, max_tokens, num_ctx, timeout) are read once and shared by all roles; missing required values raise `ValueError`; reads are isolated per call (`dotenv_values`), so tests never pollute each other
- [x] Multi-agent state — shared graph state (`src/validation_agent/state.py`): `AgentState` (TypedDict) with pack_root, requirements, plan, generated_files, review, review_attempts, human_decision, manifest, extra_context, current_step, test_results, triage, triage_attempts
- [x] Supervisor routing — code-based routing (`src/validation_agent/routing.py`): `decide_next` returns a LangGraph `Command` per the routing table; Phase 1 rows 1–10, Phase 2 rows 11–14 (executor/triage, plus the environment verdict row and the suite-passed row), and the row 15 fallback are done; Phase 2 rows match before the generation rows so a Flow B entry state (no plan, `current_step="execute"`) reaches the executor, not the planner
- [x] Prompt engineer — builds the prompt for each task from the pack, compresses it, checks it against the context window, and picks which LLM runs it (`src/validation_agent/prompt_engineering.py`)
- [x] Platform tests — pytest suite for the agent itself (`test_agent/`): input-loader + model + PromptEngineering + requirements_parser + config + routing + graph + nodes + driver + manifest + reports + mcp-manager + retrieval + runner + executor/triage, 139 tests passing; runs in CI via the `test-agent` job
- [x] CI (GitHub Actions) — builds the C++ DUT, compile-checks the Python code, and runs the platform tests (`test_agent/`) on every PR and push to main; `build-dut`, `check-python`, and `test-agent` are required status checks
- [x] Demo DUT core — simulated window controller in C++ (ECU, DoorControlModule, BodyControlModule, WindowMotor, HallSensor, CurrentSensor, WindowSwitch, DoorHandle, CanBus; anti-pinch implemented in the DCM; `window_api` C layer exposes the DUT to the Python bench)
- [x] Minimal graph — LangGraph `StateGraph` topology (`src/validation_agent/graph.py` + supervisor node in `nodes.py`): supervisor is the only router (via `Command`), workers return to it on static edges
- [x] Planner + generator nodes — planner reads the pack and returns a shape-validated plan; generator runs one task per prompt (one requirement, skill as system prompt), writes the file atomically with the generated-file header, and consumes retry feedback (`src/validation_agent/nodes.py`, `skills.py`, `errors.py`)
- [x] Reviewer node — judges the latest generated file against its requirement(s) with a fixed checklist (real condition constructed, exact numbers asserted, real effect checked), writes the `review` verdict and counts failed attempts per file so the retry loop escalates to a human after 3 fails instead of looping forever; malformed reviewer output raises instead of fake-passing (`src/validation_agent/nodes.py`, checklist in `prompt_engineering.py`)
- [x] Human checkpoint + driver — `human_checkpoint` stops the graph with an interrupt payload (step, summary, generated files, review) and resumes on approve / redo (with direction) / stop; `driver.py` runs the invoke/resume loop on a SQLite checkpointer, so a stopped run resumes by run id in a new process (`src/validation_agent/driver.py`, `nodes.py`)
- [x] Step reports + manifest sync — driver writes a fixed six-section report per checkpoint and at the end of a run (`output/reports/NN-<step>.md`, path carried in the checkpoint payload) and keeps `output/manifest.json` as the record of what output/ contains: generated files recorded with hash, step and requirement IDs, checkpoint decisions recorded, and a sync preflight that refuses to start when a durable file (features / automation / ci) was hand-edited, added or deleted until a person resolves each one (adopt / revert from snapshot / delete / accept deletion) (`src/validation_agent/reports.py`, `manifest.py`, `driver.py`)
- [x] MCP manager + retrieval (interface-first, zero new dependencies) — `MCPManager` is the sole MCP entry point (`src/validation_agent/mcp_manager.py`): calls are serialized under a lock, capped by a per-run budget (default 20, from `MCP_CALL_BUDGET`) and a 30s per-call timeout, arguments are validated against the tool's input schema before sending, and every failure returns as structured data (`{"ok": False, "error": ...}`) instead of raising into a node; the transport client is injected behind a protocol, so no MCP SDK is needed yet and a pack carrying `input/mcp.json` fails loud until a real transport lands. Retrieval (`src/validation_agent/retrieval.py`) is a `Retriever` interface with a pure-Python BM25 implementation over the pack's requirements/instruction/context files; the planner retrieves before planning and writes hits with source paths into `extra_context["rag"]`, and planner/generator prompts cite those sources — no retriever or no hits, and planning works exactly as before
- [ ] Test generator — LLM writes pytest-bdd `.feature` files from requirements
- [ ] Test automation scripts — generate executable pytest-bdd step definitions from the `.feature` files
- [x] Bench API (C layer) — `window_api` exposes the DUT to the bench (`window_create` / `window_destroy` + press, release, tick, position, current, vent, power cycle)
- [ ] Python bench — drives the DUT through the C API via `ctypes` (SIL now, real hardware/HIL later — same test cases, only the backend swaps); generated by the LLM via the `generate-bench` skill, never hand-written
- [x] Test execution (Flow B) — `validation-agent test` runs the generated pytest suite (`src/validation_agent/runner.py`: subprocess pytest on `output/automation`, timeout from `PYTEST_TIMEOUT_S`, full log + JUnit counts under `output/logs/`, structured `test_results`; a missing/empty suite, zero collected tests, or a timeout is a failure, never a fake pass)
- [x] BodyControlModule — listens to the DCM's CAN position broadcasts, forwards vent commands
- [x] Log triage — on a failed run the triage node judges the results + log tail against the requirements and returns one verdict (`test_bug` / `dut_bug` / `environment`, strict shape, report under `output/triage/`): a test bug is regenerated and re-reviewed before the suite reruns, capped per file so the loop escalates to a human checkpoint instead of spinning; a DUT bug or environment problem stops at the human checkpoint (with `--yes` it ends failed for CI)
- [ ] Jenkins monitor
- [ ] Bazel build

## Usage

### Run the platform tests

```bash
pip install -r requirements.txt
pytest test_agent/ -v
```

139 tests: input-loader (8) + model (3) + PromptEngineering (4) + requirements_parser (3) + config (6) + routing (27) + graph (8) + nodes (21) + driver (12) + manifest (9) + reports (3) + mcp-manager (7) + retrieval (9) + runner (5) + executor/triage (14). The same suite runs in CI via the `test-agent` job.

### Parse a requirements document

```python
from validation_agent.helpers.requirements_parser import parse_requirements

reqs = parse_requirements("input/requirements/requirements_power_window.md")
for req in reqs:
    print(f"{req.req_id}: {req.description} (from {req.path})")
```

The parser reads `- **PW-001**: ...` bullets from a markdown file and returns a list of `Requirement` objects (`req_id`, `description`, `path`), in document order.

The LLM layer (model + prompt engineer) is in place and configured via `.env` — see Tech stack below. Test generation and the Python bench are on the roadmap and not yet usable end to end.

### Run the generated suite (Flow B)

```bash
pip install .
validation-agent test --pack-root .        # add --yes for CI (no human checkpoints)
```

Runs the generated pytest suite under `output/automation`, writes the log to `output/logs/`, and triages failures: a test bug is regenerated, re-reviewed, and rerun (capped, then a human checkpoint); a DUT bug or environment problem stops at a human checkpoint for approve / redo / stop. Exit code is 0 only when the suite really passed.

## Build the DUT

```bash
cmake -S input/dut -B input/dut/build -G "Visual Studio 18 2026" -A x64
cmake --build input/dut/build --config Release
```

On Windows, double-click `input/dut/dut_build.bat` for the same build.

Builds `window_dut.dll`, the simulated window system (ECU, DoorControlModule, BodyControlModule, motor, Hall and current sensors, switch, door handle, CAN bus, plus the `window_api` C layer for the Python bench). Requires Visual Studio 2026 with the Desktop development with C++ workload and CMake 4.2+.

The DUT is a shared library: the same test cases drive the simulated DUT (SIL) now and real hardware on a bench (HIL) later — only the bench backend changes.

## Project layout

```text
README.md
.github/
  pull_request_template.md       # PR description template
  workflows/ci.yml               # GitHub Actions: build the DUT + check Python syntax + run platform tests
input/
  main_instruction.md            # pack entry point: the planner LLM reads it to understand the task, decide which skills and files are needed, and summarize them into a prompt; also holds overview, output rules, pointers to instructions
  pack.yaml                      # pack manifest: name, version, path overrides
  requirements/
    requirements_power_window.md # power-window requirements
  dut/
    CMakeLists.txt               # builds window_dut (shared library)
    include/                     # ecu.h, door_control_module.h, body_control_module.h, window_api.h
    src/                         # ecu.cpp, door_control_module.cpp, body_control_module.cpp, window_api.cpp
    simulate/
      include/                   # window_motor.h, hall_sensor.h, current_sensor.h, window_switch.h, door_handle.h, can_bus.h
      src/                       # window_motor.cpp, hall_sensor.cpp, current_sensor.cpp, window_switch.cpp, door_handle.cpp, can_bus.cpp
    build/                       # (ignored) CMake output, window_dut.dll
    dut_build.bat                # double-click build (Windows)
  context/                       # user environment background (CI design, environment, version control)
  instruction/                   # project-specific steps (flash, failure handling, tools, JIRA)
skills/
  generate-tests/SKILL.md        # agent skill: LLM writes BDD test cases from requirements
  generate-bench/SKILL.md        # agent skill: LLM writes the Python bench (bench.py) from the DUT header + requirements
  generate-scripts/SKILL.md      # (coming) agent skill: generate test automation scripts from .feature files
src/validation_agent/
  __init__.py
  helpers/
    __init__.py
    requirements_parser.py       # parse a requirements doc into Requirement objects
    input_loader.py              # load the files a planner lists into memory (load_inputs)
  model.py                       # ChatOpenAI factory: create_chat_model builds a configured ChatOpenAI per agent (base URL, model, key, temperature, max_tokens, num_ctx, timeout)
  config.py                      # load settings from .env: Settings + AgentModelConfig, per-role LLM endpoints discovered from *_BASE_URL
  prompt_engineering.py          # build, compress, and size-check prompts; pick the LLM per task (PromptEngineering class); planner/generator/reviewer prompt builders, incl. the reviewer checklist
  state.py                       # AgentState (TypedDict): shared multi-agent state (pack_root, requirements, plan, generated_files, review, review_attempts, human_decision, manifest, extra_context, current_step, test_results, triage, triage_attempts)
  routing.py                     # supervisor routing: decide_next returns a LangGraph Command per the routing table
  nodes.py                       # node factories + GraphDeps (dependency injection); supervisor, planner, generator, reviewer, human_checkpoint, executor, triage done
  graph.py                       # build_graph: StateGraph topology only, supervisor routes via Command
  driver.py                      # run orchestration: deps from settings, SqliteSaver checkpointer, stream/resume loop, sync preflight, reports + manifest
  manifest.py                    # output/manifest.json: hash baseline, sync four states (ok/modified/added/deleted), adopt/revert
  reports.py                     # fixed six-section step reports to output/reports/
  mcp_manager.py                 # MCPManager: sole MCP entry point — lock, call budget, schema validation, structured errors, injected client protocol
  retrieval.py                   # Retriever interface + pure-Python BM25 over pack requirements/instruction/context, source-attributed hits
  runner.py                      # Flow B hands: subprocess pytest on output/automation, timeout, log + JUnit counts to output/logs/, structured result, never a fake pass
  cli.py                         # argparse only: `validation-agent test` wires the terminal to driver.run_test (pyproject.toml console entry point)
test_agent/                      # platform tests (pytest): input-loader + model + PromptEngineering + requirements_parser + config + routing + graph + nodes + driver + manifest + reports + mcp-manager + retrieval + runner + executor/triage, 139 tests
tests/                           # (coming) pytest-bdd feature files + step definitions
```

## Tech stack

Python 3.10+ for the parser and model layer; C++17, CMake, and Visual Studio 2026 for the demo DUT. pytest is in use for the platform test suite (`test_agent/`, pinned in `requirements.txt`); pytest-bdd is planned for the generated test suite. The LLM layer is LangChain's ChatOpenAI (`langchain-openai`), and the multi-agent orchestration is LangGraph (`langgraph`) — one stack, pinned in `requirements.txt`. Each LLM role has its own base URL, model, and key in `.env`, loaded by `config.py` into a per-role `AgentModelConfig` (never hardcoded), so the same code runs with a third-party LLM (OpenAI, DeepSeek), a local model (Ollama), or an LLM fine-tuned and trained on this platform for validation work — and each role can point at a different LLM. The base URL points to a validation-specialized LLM; fine-tuning and training that model is a future goal of the project.

## Contributing

Direct pushes to `main` are blocked — all changes go through a pull request:

1. Create a branch from `main` (`git checkout -b <branch-name>`).
2. Make your change. Commit with an area prefix, for example `DUT: ...`, `Test: ...`, `CI: ...`, `Docs: ...`.
3. Push the branch and open a pull request. Fill in the PR template (PR Content / Added / Design notes / Verification / What's next).
4. CI must be green before merge: `build-dut` (C++ DUT build), `check-python` (Python syntax check), and `test-agent` (platform tests) are required status checks on `main`.

5. At least one member's review and approval is required before merge.

Check locally before pushing:

```bash
cmake -S input/dut -B input/dut/build -G "Visual Studio 18 2026" -A x64
cmake --build input/dut/build --config Release
python -m compileall src
```

## License

MIT. Sample data is fictional.
