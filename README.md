# ai-test-harness

[![checks](https://github.com/tomduca/ai-test-harness/actions/workflows/checks.yml/badge.svg)](https://github.com/tomduca/ai-test-harness/actions/workflows/checks.yml)

An AI-powered test harness built with **LangGraph** and **Playwright** (Python). LLM agents turn
Gherkin acceptance criteria into executable test plans, run them against a real browser and API,
and classify every failure as a **product bug**, a **test defect** or an **infrastructure error**,
retrying automatically when the test itself was wrong. Plans that a human has reviewed and approved
are replayed deterministically, so the daily run costs almost no LLM tokens.

System under test: [www.lu2met.ar](https://www.lu2met.ar), the author's amateur radio website
(LU2MET). The harness is target-agnostic: a site is a folder under `targets/`.

## How it works

```mermaid
flowchart LR
    target[/"targets/&lt;name&gt;/<br/>target.toml · specs · openapi.yaml · plans"/] --> cli["CLI<br/>ai-test-harness run"]
    cli --> loader["Spec loader<br/>gherkin-official → pickles<br/>no match → exit 2"]
    loader --> preflight{"Pre-flight<br/>probe the target<br/>3 attempts"}
    preflight -->|no answer| unreachable(["exit 3<br/>target unreachable"])
    preflight -->|up · one run per scenario| planner
    subgraph harness["LangGraph — per-scenario graph"]
        planner["🧠 Planner<br/>approved → cache → LLM<br/>+ bounded self-correction"]
        executor["🎭 Executor<br/>deterministic Playwright<br/>browser + API"]
        evaluator["⚖️ Evaluator<br/>deterministic rules"]
        planner --> executor --> evaluator
        evaluator -->|"test_defect<br/>(attempts &lt; max)"| planner
    end
    evaluator -->|"pass · product_bug · infra_error"| report[("Verdicts + evidence<br/>reports/&lt;target&gt;/")]
```

| Stage | What it does | LLM? |
|---|---|---|
| **Spec loader** | Parses `.feature` files with the official Cucumber parser. Expands Scenario Outlines, prepends Backgrounds, assigns stable IDs (`feature::scenario[row]`). A filter that selects nothing is a usage error, never an empty green run. | No |
| **Pre-flight** | Probes the target (`preflight_path`, e.g. `/api/health`) up to 3 times. If it does not answer, the run stops with exit code 3 instead of reporting the same outage once per scenario. | No |
| **Planner** | Produces a `TestPlan` in a **closed action vocabulary** (UI: `goto`, `click`, `fill`, `expect_items`…; API: `api_get`, `expect_status`, `expect_contract`, `expect_json`), validated by Pydantic. Uses an approved plan or a cached one when available; otherwise asks the LLM, with the target's API contract as context. A semantic layer checks the plan fits the scenario and asks the LLM to self-correct, up to a bound. | Only when no approved or cached plan exists |
| **Executor** | Dispatches each action to Playwright (browser or `APIRequestContext`). Waits for `aria-busy` regions to settle before page checks. Failed interactions and unexpected HTTP statuses stop the run; other assertions are soft. Saves `plan.json`, `execution.json`, a Playwright trace and a screenshot per attempt. | No |
| **Evaluator** | Classifies the result from Playwright's error signatures. Only `test_defect` loops back to the planner, with the concrete failure as feedback. | No |

The LLM is fenced in by deterministic layers on both sides: schema and semantic validation before
execution, rule-based evaluation after it.

## Plans: approved, cached, generated

```mermaid
flowchart TD
    scenario["Scenario"] --> approved{"Approved plan in plans/<br/>with the same scenario hash?"}
    approved -->|yes| run["Execute"]
    approved -->|no| cache{"Proven plan in the cache?<br/>same scenario, prompt,<br/>vocabulary and contracts"}
    cache -->|yes| run
    cache -->|no| llm["LLM plans it<br/>schema + semantic validation"]
    llm --> run
    run -->|pass| save["Cached for the next run"]
    run -.->|"--record"| record["Written to targets/&lt;name&gt;/plans/"]
    record -.-> pr["Human review in a PR<br/>merge = approval"]
    pr -.-> approved
```

- **Approved plans** are JSON files committed to the target's `plans/` folder. Each one stores the
  `scenario_hash` it was planned for, the outcome it had when recorded and the model that wrote it.
  Editing a scenario changes its hash, so its approved plan goes stale automatically and the
  scenario is planned again.
- **Committing a plan is approving it.** Plans are recorded with `--record`, reviewed in a pull
  request against a checklist, and become the source of truth when the PR is merged. A plan
  recorded as `product_bug` is never approved: that would freeze a bug as expected behavior.
- **The cache** keeps plans that passed, keyed by the scenario and the planner's fingerprint
  (prompt, action vocabulary, contracts). It saves tokens between runs but needs no review.

```bash
uv run ai-test-harness run --target lu2met --only log-check --record
git status --short targets/lu2met/plans/       # ?? = new, not approved yet
# review each plan, then open a PR with the ones that pass the checklist
```

Review checklist: the recorded outcome is `pass`; the hash matches the current spec; every `Then`
step asserts exactly what the spec says, quoted values included; locators are named and scoped.

## Targets

```text
targets/lu2met/
├── target.toml      # base URL, language, planner hints, settle timeout, preflight path
├── specs/           # Gherkin acceptance criteria (the input)
├── openapi.yaml     # API contract (OpenAPI 3.1)
└── plans/           # human-approved plans
```

Adding a site means adding a folder: the core harness does not change. `BASE_URL` overrides the
target's URL (for example, to run against a staging site); the pre-flight probes that URL too.

## API testing and contracts

The QSO lookup feature tests the site's public API and its UI from the same Gherkin file:

```gherkin
  @api
  Scenario Outline: Base and portable forms of a callsign find each other's QSOs
    When I look up the callsign "<callsign>" through the API
    Then the response says the station was found
    And the response contains a QSO logged as "<logged_as>"
```

- **Contracts as code and as context.** `openapi.yaml` is validated with JSON Schema Draft 2020-12
  (`additionalProperties: false`, formats, `if/then` rules such as "not found ⇒ no QSOs"). The same
  document is given to the planner for API scenarios, so specs never mention endpoints or fields.
- **Shape vs content.** `expect_contract` validates the whole response; `expect_json` checks
  scenario-specific content with a closed set of operations (`equals`, `any_item_has`,
  `all_items_have`, `younger_than_hours`…).
- **No assertions on third-party data.** LoTW confirmation status is owned by LoTW: the contract
  checks its type, never its value.
- **Versioned with a changelog.** When the site added QSL card data, the contract scenarios failed
  on the new fields; the contract moved to v0.3.0 with explicit patterns (`HH:MM` times; a report
  that is either an RST like `59` or a signed SNR like `-15`), each covered by tests.

## What it found

Real issues found in the system under test:

| Finding | How it showed up | Status |
|---|---|---|
| Redundant "Mapa"/"Map" menu item, in both languages | `expect_items` on the navigation menu | Open |
| The API accepts `333AAAZZZ` (200) while the UI rejects it | `expect_status` gate on an invalid callsign | Open |
| Undocumented `call_logged` field in API responses | Contract validation (`additionalProperties: false`) | Documented in contract v0.2.0 |
| `/log-check` could hang forever on "Buscando en el log…" | The `aria-busy` settle wait never completed | Reported to the site |
| New "UTC" and "QSL" columns and API fields, forgotten by the site's author | UI and contract scenarios failed together (spec drift) | Intended: spec and contract v0.3.0 updated through an approval PR |

Bugs found in the harness itself, each fixed with a regression test:

- **Substring matching:** a click on "EN" matched "En el aire". Names are now matched as whole text.
- **Cascading failures:** a wrong HTTP status made every body check fail too. `expect_status` is
  now a gate that skips the checks after it.
- **An outage reported as 17 bugs:** transient DNS failures (`EAI_AGAIN`) were not recognized as
  network errors. Fixed, plus the pre-flight check.
- **An empty run reported as green:** a mistyped `--only` selected nothing and exited 0.
- **A plan that passed against an outdated spec:** caught in human review, not by a rule (see
  Known limitations).

Full log with rationale in [`docs/design-notes.md`](docs/design-notes.md).

## A real run

```text
$ uv run ai-test-harness run --target lu2met
pass         navigation::each-menu-item-takes-the-visitor-to-its-content[1]  (attempts: 1, plan: approved)
...                                                       (5 navigation scenarios omitted, all pass)
product_bug  navigation::the-main-menu-offers-exactly-the-expected-items  (attempts: 1, plan: approved)
             step 1 expect_items: the check ran on a real response or element and failed.
             Locator expected to have text '['Proyectos', 'En el aire', 'QSOs', 'Taller', 'Directorio']'
             Actual value: ['Proyectos', 'En el aire', 'Mapa', 'QSOs', 'Taller', 'Directorio']
product_bug  navigation::switching-the-site-language-to-english  (attempts: 1, plan: approved)
             step 3 expect_items: the check ran on a real response or element and failed.
             Actual value: ['Projects', 'On the air', 'Map', 'QSOs', 'Workshop', 'Directory']
pass         qso_lookup::lookup-responses-follow-the-qso-lookup-contract[1]  (attempts: 1, plan: approved)
...                                                       (14 QSO lookup scenarios omitted, all pass)
product_bug  qso_lookup::an-invalid-callsign-is-rejected[2]  (attempts: 1, plan: approved)
             step 1 expect_status: the check ran on a real response or element and failed.
             expected HTTP 400, got 200: {"call":"333AAAZZZ","found":false,"qsos":[]}
pass         qso_lookup::looking-up-a-station-from-the-log-shows-its-qsos  (attempts: 1, plan: approved)
...                                                       (2 UI scenarios omitted, all pass)

28 scenarios: 25 pass, 3 product_bug, 0 test_defect, 0 infra_error
```

All three failures are the open bugs above. Every plan was approved, so the run made no LLM calls.

## Command line

```bash
uv run ai-test-harness targets                               # list targets
uv run ai-test-harness scenarios --target lu2met             # list scenario ids (no LLM)
uv run ai-test-harness run --target lu2met                   # run every scenario
uv run ai-test-harness run --target lu2met --only main-menu  # scenarios whose id contains "main-menu"
uv run ai-test-harness run --target lu2met --record          # also write plans for review
uv run playwright show-trace reports/lu2met/<run-id>/<scenario>/attempt-1/trace.zip
```

| Exit code | Meaning |
|---|---|
| `0` | Every scenario passed |
| `1` | Findings: at least one scenario did not pass |
| `2` | Usage or configuration error, including a filter that selects no scenarios |
| `3` | Target unreachable: the pre-flight probe got no usable answer |

## Design decisions

Highlights (full log with rationale in [`docs/design-notes.md`](docs/design-notes.md)):

- **Closed action vocabulary, not generated code.** No `exec()` of LLM output; every action is
  validated, auditable and has exactly one deterministic handler (enforced by a test).
- **Guardrails in the schema.** Site-relative paths only; a small set of ARIA roles; accessible
  locators preferred over CSS; whole-text, case-insensitive name matching.
- **Humans approve, machines replay.** The LLM proposes plans; a reviewed, merged plan is what
  runs every day. LLM output never becomes the source of truth without a human in the loop.
- **Provider-agnostic, observable LLM chain.** `LLM_MODELS` is an ordered list of `provider:model`
  entries (Groq, Gemini). Each model fails fast; the chain reports every failure and records which
  model answered. Requests are paced client-side.
- **Four outcomes, not two.** `pass`, `product_bug`, `test_defect`, `infra_error`, so a provider
  outage or a bad locator never shows up as "the site is broken". Unknown failures are flagged as
  unclassified for human review instead of guessed.
- **Everything bounded.** Timeouts per action and per LLM call; bounded self-corrections, graph
  retries and pre-flight attempts.
- **Evidence first.** Every attempt keeps its plan, its result and a Playwright trace; most
  harness bugs in this project were found by diffing that evidence.
- **Quota-aware.** Provider failures are classified (daily quota, rate limit, unavailable);
  transient ones are retried once, exhausted daily quotas never.

## Project structure

```text
src/ai_test_harness/
├── cli.py              # commands, exit codes, pre-flight wiring
├── graph.py            # LangGraph wiring and retry routing
├── state.py            # per-scenario graph state (TypedDict)
├── runner.py           # runs the graph over the selected scenarios + CI job summary
├── target.py           # target configuration (target.toml)
├── preflight.py        # probes the target before a run
├── llm.py              # provider-agnostic model chain with fallbacks
├── specs_loader.py     # Gherkin → validated, traceable scenarios
├── contracts.py        # OpenAPI 3.1 → JSON Schema validation
├── plan_cache.py       # proven plans, keyed by scenario and planner fingerprint
├── approved_plans.py   # human-approved plans, keyed by scenario hash
├── nodes/              # planner, executor, evaluator
└── schemas/            # Pydantic models: scenario, plan, results
targets/lu2met/         # the system under test: config, specs, contract, approved plans
tests/                  # the harness's own test suite (no network, no LLM)
docs/design-notes.md    # decisions, limitations, findings
.github/workflows/      # checks (every push) and e2e (scheduled)
```

## Getting started

Requirements: [uv](https://docs.astral.sh/uv/) and free API keys from
[Groq](https://console.groq.com/keys) and/or [Google AI Studio](https://aistudio.google.com).
API keys are only needed when a scenario has no approved or cached plan.

```bash
git clone https://github.com/tomduca/ai-test-harness.git
cd ai-test-harness
uv sync
uv run playwright install chromium
uv run pre-commit install   # lint + format on every commit
cp .env.example .env        # then add your API keys
uv run ai-test-harness run --target lu2met
```

## Testing the harness itself

The test suite validates the harness; the CLI validates the site.

```bash
uv run pytest            # 190 tests: no network, no LLM
uv run pytest -m live    # contract tests against the real LLM (uses quota)
```

- The executor and evaluator run against a fake website served through Playwright's
  `context.route()`, with real Chromium, and against a local HTTP server for the API.
- Evaluator rules are pinned to **real** Playwright and network error messages.
- LLMs are replaced by fakes; the pre-flight's waits are injected, so retries are tested without
  sleeping.

## Continuous integration

Two workflows with different meanings:

| Workflow | Runs on | What it checks | Red means |
|---|---|---|---|
| [`checks`](.github/workflows/checks.yml) | every push and PR | ruff (format + lint) and the harness test suite, on Linux | the **harness code** is broken |
| [`e2e`](.github/workflows/e2e.yml) | daily schedule + manual | every scenario against the live site | the **site** has bugs, or the target was unreachable (exit 3) |

The e2e workflow stays red while the site has open bugs: that is the signal working, not noise.

| Daily e2e run | Duration |
|---|---|
| Every scenario planned by the LLM | about 20 min |
| Proven plans restored from the cache | about 2 min |
| Approved plans (current) | about 1.5 min |

- **Evidence:** every e2e run uploads `reports/` (plan, execution result, Playwright trace and
  screenshot per attempt) as an artifact, even when it fails.
- **Job summary:** a verdict table with the plan source of each scenario on the run page.
- **Secrets** (`GROQ_API_KEY`, `GOOGLE_API_KEY`) live in GitHub; non-secret settings
  (`LLM_MODELS`, `LLM_REQUESTS_PER_MINUTE`) are repository variables.
- **Injection-safe inputs:** the manual `only` filter reaches the shell through an environment
  variable, never interpolated into the command.
- **Local gate:** pre-commit runs the project's own ruff (locked in `uv.lock`) on every commit.
  Dependabot keeps actions and dependencies updated; its PRs go through `checks`.

```bash
gh workflow run e2e.yml                    # all scenarios
gh workflow run e2e.yml -f only=main-menu  # a subset
gh run download <run-id> -D ci-reports     # evidence, then: uv run playwright show-trace <trace.zip>
```

## Known limitations

- A removed element and a wrong locator produce the same signal ("no elements") and are classified
  as `test_defect`. This is the motivating case for the LLM-as-judge stage.
- Semantic plan validation checks that every step is covered, not that the step's quoted values
  appear in the plan. A plan recorded against an outdated spec still passed; human review caught it.
- Network failures are recognized by known error strings; a new failure shape is reported as
  unclassified until its marker is added.
- Scheduled runs are best effort on GitHub Actions: a missed daily run is possible.
- See [`docs/design-notes.md`](docs/design-notes.md) for the full list.

## Roadmap

- [x] MVP: planner → executor → deterministic evaluator, with retry loop and evidence
- [x] GitHub Actions CI: lint gate, harness tests, scheduled runs with reports as artifacts
- [x] API testing: QSO lookup endpoint with contract validation and JSON assertions
- [x] Multi-target: per-site folder with specs, OpenAPI contract and human-approved plans
- [x] Pre-flight check and explicit exit codes
- [ ] Contract owned by the site repo; site deploys trigger the e2e run
- [ ] Agent-assisted onboarding of a new target (proposes specs; a human approves)
- [ ] LLM-as-judge for ambiguous failures and cascades (trace + page snapshot as evidence)
- [ ] Planner with ARIA snapshot, measured against the blind planner
- [ ] Executor via the Playwright MCP server
- [ ] Parallel scenarios with LangGraph `Send` and an HTML report
