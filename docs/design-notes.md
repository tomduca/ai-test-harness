# Design notes

Running log of design decisions, known limitations and findings. The README summarizes it.

## Decisions

- **Python + uv, src layout, Python 3.14.** Local dev on macOS (Intel); CI on Linux.
- **Provider-agnostic LLM chain.** `LLM_MODELS` is an ordered `provider:model` list with
  fallbacks across providers, bounded timeouts and retries. Groq is primary: the Gemini free
  tier allowed only 20 requests/day for gemini-3.8-flash and returned frequent 503s.
- **Gherkin parsed with the official Cucumber parser** into pickles; stable scenario IDs
  (`feature::scenario[row]`) for traceability across runs; duplicate scenario names rejected.
- **One graph run per scenario.** `TypedDict` state with Pydantic payloads; bounded retry loop
  (`MAX_ATTEMPTS`) from evaluator back to planner on `test_defect` only.
- **Closed action vocabulary** (Pydantic discriminated union) instead of LLM-generated code.
  Site-relative paths only. The vocabulary grows only when a spec needs it.
- **Blind planner** (no DOM) for the MVP, so the impact of an ARIA snapshot can be measured later.
- **Two validation layers in the planner:** schema (Pydantic) + semantic checks (step coverage,
  outcome steps asserted) with bounded self-correction.
- **Executor:** deterministic dispatcher; stops on failed interactions, soft assertions otherwise;
  Playwright trace + final screenshot per attempt; 5 s action timeout. Tested against an in-memory
  fake site via `context.route()`.
- **Evaluator:** deterministic rules on Playwright error signatures. Priority
  infra_error > test_defect > product_bug; unknown failures become "unclassified" product bugs.
- **Fallback models must be qualified for the schema, not just available.** With full error
  reporting, qwen3.8-27b turned out to invent its own locator schema and gemini-3.5-flash-lite
  produced invalid plans; both were removed from the chain. Rate limiting is per request, but
  the binding Groq limit is tokens per minute (each call carries the full JSON schema).
- **Two quality gates.** pre-commit runs the project's own ruff (from `uv.lock`) on staged files;
  the `checks` workflow runs lint + all harness tests on Linux for every push and PR. CI caught a
  file committed before the hook existed. Dependabot keeps actions and dependencies updated, and
  every update PR goes through `checks`.
- **Infra errors are retried once per run, after 60 s; nothing else ever is.** A run in CI ended
  in `infra_error` because Groq hit its tokens-per-minute limit while Gemini returned 503. Retried
  scenarios are flagged in the output and the job summary. Product bugs are never retried, so
  intermittent bugs stay visible.
- **API contracts double as LLM context.** `@api` scenarios get the target's API contract in the
  planner prompt, so specs stay free of endpoints and field names. All 17 API scenarios passed
  on the first attempt with a blind planner.
- **expect_status is a gate.** An unexpected status skips the body checks that follow: their
  failures would be cascades of the real finding.
- **Proven-plan cache.** A plan that passed is reused while the scenario, the prompt, the
  vocabulary and the contracts are unchanged (hash key); retries always replan. Only `pass`
  plans are cached: a product_bug plan may be a misclassified test defect, and caching it would
  repeat the mistake daily. Motivated by a CI run where 17 of 28 scenarios hit the Groq
  tokens-per-day limit. In CI the cache is restored/saved separately (`if: always()`), because
  the e2e job fails by design when it finds bugs. Daily runs went from about 20 min to about 2 min.
- **One contract, three uses.** The target's OpenAPI 3.1 document is the documentation, the
  planner's API context and the executable validation (JSON Schema 2020-12 via `jsonschema`).
  Contract names come from `components/schemas`, checked by a semantic planner rule. It replaced
  a markdown contract plus a Pydantic copy that could drift apart.
- **Patterns over `format` for non-standard values.** In JSON Schema, `format: time` means a full
  RFC 3339 time (`22:41:00Z`), and format checks may be skipped silently when an optional package
  is missing. `time_utc` (`HH:MM`) and `rst_sent` (an RST like `59`, or a signed SNR like `-15`
  for digital modes) use explicit `pattern`s, each covered by accept/reject tests.
- **Approved plans (human in the loop).** `run --record` writes passing / product_bug plans to
  `targets/<name>/plans/`; reviewing the diff and merging it in a PR is the approval. Lookup order:
  approved → cache → LLM; every result records its `plan_source`, and every approved plan its
  `recorded_by` model. Approved plans are pinned to a hash of their scenario (a spec change makes
  them stale) but not to the prompt: what a human approved does not depend on the LLM. A plan
  recorded as product_bug is never approved: it would freeze a bug as expected behavior.
- **Assertions wait for a signal, not for time.** Before page checks the executor waits until
  nothing reports `aria-busy="true"` (per-target `settle_timeout_ms`, default 20 s). Functional
  correctness and performance are separate concerns: a response-time budget, if needed, belongs
  in its own scenario with an explicit number.
- **Pre-flight check.** Before running, the CLI probes the target's `preflight_path` (lu2met:
  `/api/health`; default `/`) up to 3 times, 10 s apart, with the standard library (no browser).
  Any HTTP answer below 500 means the server is up; whether a 4xx is right is for the scenarios to
  judge. If it does not answer, the run stops with exit code 3 and a line in the job summary,
  instead of reporting one outage as 28 failures (about 10 minutes became about 20 seconds).
- **Explicit exit codes.** 0 all pass, 1 findings, 2 usage or configuration error, 3 target
  unreachable. A run that selects no scenarios is a usage error (2): an empty run is never green.
- **Plans must use the scenario's literal values.** Every quoted value and data table cell of a
  step must appear in that step's actions (case-insensitive), and an `expect_items` must list
  exactly the step's values, in order. Containment alone would not have caught the real case:
  a plan checked the site's 7 columns while the outdated spec listed 5, so all 5 were present.
  A prototype run against the 28 approved plans found no false positives before the rule was
  written, and the suite now checks every approved plan against every planner rule.

## Known limitations

- A removed element and a wrong locator look the same ("no elements"): classified as
  `test_defect`. Motivates the LLM-as-judge stage.
- Console-error checks include third-party embeds (YouTube, Clublog): needs a domain filter.
- Lazy-loaded images are not checked unless they were loaded.
- LLM plans are not deterministic: the same scenario can get different locators on different
  runs. Each attempt's plan.json is kept as evidence; approved plans remove the variation.
- Free-tier rate limits: runs are paced client-side (`LLM_REQUESTS_PER_MINUTE`). Results can vary
  between runs when providers are saturated; such failures are reported as `infra_error`.
- **Error classification depends on known error strings.** Network failures are recognized by
  markers in the error text (`net::ERR_`, `getaddrinfo`, `ECONNREFUSED`, ...). A new failure
  shape falls back to "unclassified product_bug" until its marker is added.
- Scheduled runs are best effort on GitHub Actions: a missed daily run is possible.

## Findings on the system under test

- "Mapa" menu item is redundant: `#mapa` points to an `<h3>` inside "En el aire". Detected
  by the harness on its first real run. Same in English ("Map").
- `/api/qso` returned an undocumented `call_logged` field (contract v0.1); documented in v0.2.0.
- The home page takes ~5 s to reach the `load` event (third-party embeds).
- First full run: 8 scenarios, 6 pass, 2 product_bug (one was a harness false positive, see below).
- The API accepts `333AAAZZZ` as a callsign (200, not found) while the UI rejects it: the API
  validation is looser than the UI's.
- `/log-check` could hang forever on "Buscando en el log…": the request stayed pending and the
  page had no client-side timeout. Found while adding the `aria-busy` settle wait.
- **Spec drift (2026-12).** The on-demand QSL card service added "UTC" and "QSL" columns to
  `/log-check` and `time_utc`/`rst_sent` to the API. The UI scenario and the contract scenarios
  (`additionalProperties: false`) both reported it as product_bug. The author did not remember
  making the change, and the new time column contradicted the page's own privacy note ("no time
  is exposed"). A human decided the change was intended: the spec, the contract (v0.3.0) and the
  privacy note were updated, and the new plans were approved in a PR.
- A Dependabot PR failed CI because its branch predated a formatting fix on `main`, not because of
  the update itself. Confirmed from the CI log, then regenerated with `@dependabot recreate`.
  Release notes for checkout v7 reviewed: the breaking change (fork PRs in `pull_request_target`)
  does not affect this repo, which uses `pull_request`.

## Bugs found in the harness itself

- The site-path regex accepted `"/\n"`; found from real LLM output, fixed with a regression test.
- Locators used Playwright's substring matching (`exact=False`): "EN" clicked "En el aire" on the
  real site, and the wrong URL two steps later was reported as a product bug (cascading false
  positive). Fixed: whole-text, case-insensitive matching; regression tests on the fake site.
- `action` had a default, so it was optional in the JSON schema; gpt-oss in `json_schema` mode
  omitted it and plans could not be parsed. Fixed: required in the LLM-facing schema only.
- Cascading misclassification (second occurrence): 333aaazzz returned 200; the check for the
  `error` field then failed, was classified as test_defect and won over the real product bug.
  Fixed by making expect_status a gate. Deterministic rules judge failures one by one and miss
  cause-effect chains: a core motivation for the LLM-as-judge stage.
- First plan review: a recorded plan for the English menu checked the `<nav>` container as one
  element against five items, so it would fail forever (a permanent false product_bug that
  happened to coincide with a real bug). Fixed by hand in review, and turned into a planner rule.
  Human review caught what schema, semantic rules and the evaluator could not.
- Race on async UI results: /log-check sometimes takes several seconds, so 5 s assertions ran
  while the region was still `aria-busy`. Recorded as a product_bug (3/3 with the same approved
  plan) and as a test_defect (the results table "did not exist" yet). Rejected in plan review;
  fixed by waiting for the ARIA busy state to clear.
- **A site outage was reported as 17 product bugs (2026-12-10).** The site went down during a
  CI run: the runner got transient DNS failures (`getaddrinfo EAI_AGAIN`) and the browser got
  timeouts. Browser failures were classified as infra_error, but the API ones fell through to
  "unclassified product_bug": the network markers covered `ENOTFOUND` and `ECONNREFUSED`, not
  `EAI_AGAIN`. The report read "17 new bugs" when there was a single outage. The fallback worked
  as designed (unknown → flagged for human review), and the review found the gap. Fixed by
  matching `getaddrinfo` (any DNS failure) and `EAI_AGAIN`; every network marker now has a
  parametrized test for both page and API failures. The red phase was confirmed afterwards by
  removing the fix temporarily (a manual mutation check). Led to the pre-flight check.
- **An empty run was reported as green.** A mistyped `--only` selected no scenarios and exited 0
  (`all([])` is true), so a manual CI run could pass without testing anything. Fixed: no selected
  scenarios is a usage error (exit 2), checked before the pre-flight.
