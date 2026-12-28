"""Planner node: turns a Gherkin scenario into a validated TestPlan using an LLM."""

import hashlib
import json
import re
from collections.abc import Callable, Iterator

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable

from ai_test_harness.approved_plans import PlanStore
from ai_test_harness.contracts import ContractSet
from ai_test_harness.llm import get_llm
from ai_test_harness.plan_cache import PlanCache
from ai_test_harness.schemas.plan import TestPlan
from ai_test_harness.schemas.scenario import Scenario, Step
from ai_test_harness.state import ScenarioState
from ai_test_harness.target import Target

MAX_SELF_CORRECTIONS = 2

# Actions that target ONE element.
SINGLE_TARGET_ACTIONS = {"click", "fill", "expect_visible", "expect_text"}
# Roles that usually appear many times on a page: without a name they are ambiguous.
# Landmarks and regions such as status, main or a single table are fine without one.
REPEATABLE_ROLES = {
    "link",
    "button",
    "heading",
    "listitem",
    "row",
    "cell",
    "columnheader",
    "option",
    "img",
    "textbox",
    "combobox",
}
API_ASSERTIONS = {"expect_status", "expect_contract", "expect_json"}

# Roles that wrap other elements: a page usually has one of each. expect_items compares one
# text per matched element, so it must match the items inside them, not the container.
CONTAINER_ROLES = {
    "navigation",
    "main",
    "banner",
    "contentinfo",
    "region",
    "status",
    "list",
    "table",
}

# A quoted text in a step: the literal value the scenario commits to.
QUOTED = re.compile(r'"([^"]*)"')

# Generic web-testing guidance only. Site-specific hints come from the target.
BASE_PROMPT = """\
You are a senior QA automation engineer. Translate ONE Gherkin scenario into a
test plan, using ONLY the actions defined in the output schema.

General rules:
- Implement every step with at least one action, and set `step` to that step's [index].
- Outcome steps (Then/And after Then) must be implemented with expect_* actions.
- Do not add checks the scenario does not ask for.

Browser (UI) rules:
- "I am on the home page" means: goto "/". For other pages, goto the path quoted in the step.
- Prefer locators by role + accessible name. Use css only as a last resort.
- Menus usually live inside the "navigation" landmark: scope them with within.role="navigation".
- To type into a field, use fill and locate the field by its label.
- "No X is shown" means expect_hidden.
- Use the literal texts quoted in the scenario, symbols included.

API rules (steps that say "through the API" or talk about responses):
- Call the endpoint with api_get. expect_status, expect_contract and expect_json always
  check the LAST api_get response, so they must come after it.
- Use the API reference below for paths, query parameters, response fields and contracts.
- Pass quoted values exactly as written, including spaces and letter case.
- expect_json values must use real JSON types: true/false for booleans, numbers for numbers.
- "every X" -> all_items_have; "a X logged as" -> any_item_has; "at least one" -> not_empty;
  "no X" -> empty; "less than N hours ago" -> younger_than_hours.
- Paths are site-relative and start with "/".
"""


class PlannerError(RuntimeError):
    """Raised when the LLM cannot produce a plan consistent with the scenario."""


def system_prompt(target: Target | None = None) -> str:
    if target is None:
        return BASE_PROMPT
    hints = [f"- The UI is in {target.language}."]
    hints += [f"- {hint}" for hint in target.planner_hints]
    return (
        f"{BASE_PROMPT}\nSite under test ({target.name}):\n" + "\n".join(hints) + "\n"
    )


def render_scenario(scenario: Scenario) -> str:
    lines = [f"Feature: {scenario.feature}", f"Scenario: {scenario.name}", "Steps:"]
    for index, step in enumerate(scenario.steps):
        lines.append(f"[{index}] ({step.type}) {step.text}")
        for row in step.data_table or []:
            lines.append("      | " + " | ".join(row) + " |")
    return "\n".join(lines)


def api_reference(target: Target | None = None) -> str:
    """The target's OpenAPI document: documentation for humans, context for the LLM."""
    if target is None or not target.openapi_path.exists():
        return ""
    return target.openapi_path.read_text(encoding="utf-8")


def planner_fingerprint(target: Target | None = None) -> str:
    """Changes whenever the prompt (hints included), the vocabulary or the contract change."""
    material = (
        system_prompt(target)
        + json.dumps(TestPlan.model_json_schema(), sort_keys=True)
        + api_reference(target)
    )
    return hashlib.sha256(material.encode()).hexdigest()


def expected_values(step: Step) -> list[str]:
    """The literal values a step commits to: its quoted texts and its data table cells."""
    values = QUOTED.findall(step.text)
    for row in step.data_table or []:
        values.extend(row)
    return values


def _strings(value: object) -> Iterator[str]:
    """Every string inside an action's arguments (locators, values, items, params...)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def literal_value_problems(plan: TestPlan, scenario: Scenario) -> list[str]:
    """The plan must use the scenario's literal values, and lists must match them exactly.

    Found in review: a plan recorded against an outdated spec checked the site's 7 real
    columns while the spec listed 5. It passed, and every value of the spec was in the plan:
    only an exact comparison of the list shows that it checked something else.
    """
    problems = []
    for index, step in enumerate(scenario.steps):
        values = expected_values(step)
        actions = [a for a in plan.actions if a.step == index]
        if not values or not actions:  # uncovered steps are reported by another rule
            continue
        used = {s.casefold() for a in actions for s in _strings(a.model_dump())}
        if missing := [v for v in values if v.casefold() not in used]:
            problems.append(
                f"step {index} quotes {missing} but no action of that step uses them: "
                "use the literal values of the scenario"
            )
        wanted = [v.casefold() for v in values]
        if any(
            a.action == "expect_items" and [i.casefold() for i in a.items] != wanted
            for a in actions
        ):
            problems.append(
                f"expect_items at step {index} must list exactly the step's values, "
                f"in order: {values}"
            )
    return problems


def find_plan_problems(
    plan: TestPlan, scenario: Scenario, contracts: ContractSet | None = None
) -> list[str]:
    """Semantic checks the schema cannot express: the plan must fit THIS scenario."""
    problems = []
    step_count = len(scenario.steps)
    covered = {action.step for action in plan.actions}

    if unknown := sorted(step for step in covered if step >= step_count):
        problems.append(f"actions reference steps that do not exist: {unknown}")
    if uncovered := sorted(set(range(step_count)) - covered):
        problems.append(f"steps without any action: {uncovered}")

    asserted = {a.step for a in plan.actions if a.action.startswith("expect_")}
    outcome_steps = [
        i for i, step in enumerate(scenario.steps) if step.type == "Outcome"
    ]
    if unasserted := [i for i in outcome_steps if i in covered and i not in asserted]:
        problems.append(
            f"outcome steps must be verified with expect_* actions: {unasserted}"
        )

    if vague := [
        a.step
        for a in plan.actions
        if a.action in SINGLE_TARGET_ACTIONS
        and a.locator.role in REPEATABLE_ROLES
        and not a.locator.name
    ]:
        problems.append(
            f"locators that target one element need role + name, at steps {vague}"
        )

    first_api_get = next(
        (i for i, a in enumerate(plan.actions) if a.action == "api_get"),
        len(plan.actions),
    )
    if early := [
        a.step
        for i, a in enumerate(plan.actions)
        if a.action in API_ASSERTIONS and i < first_api_get
    ]:
        problems.append(f"API assertions need a previous api_get, at steps {early}")

    if stringly := [
        a.step
        for a in plan.actions
        if a.action == "expect_json"
        and isinstance(a.value, str)
        and a.value.lower() in ("true", "false")
    ]:
        problems.append(
            "expect_json values must be JSON booleans (true/false), not strings, "
            f"at steps {stringly}"
        )
    if contracts is not None and (
        unknown_contracts := [
            a.step
            for a in plan.actions
            if a.action == "expect_contract" and a.contract not in contracts.names
        ]
    ):
        problems.append(
            f"unknown contracts at steps {unknown_contracts}; available: {contracts.names}"
        )
    if containers := [
        a.step
        for a in plan.actions
        if a.action == "expect_items" and a.locator.role in CONTAINER_ROLES
    ]:
        problems.append(
            "expect_items must locate each item (e.g. role=link within the container), "
            f"not the container itself, at steps {containers}"
        )
    problems += literal_value_problems(plan, scenario)
    return problems


def build_messages(state: ScenarioState, target: Target | None = None) -> list:
    scenario = state["scenario"]
    content = render_scenario(scenario)
    if "@api" in scenario.tags and (reference := api_reference(target)):
        content += f"\n\nAPI reference:\n{reference}"
    verdict = state.get("verdict")
    if verdict is not None and verdict.outcome == "test_defect" and state.get("plan"):
        content += (
            "\n\nYour previous plan failed because the TEST was wrong, not the site:\n"
            f"{verdict.reason}\n\n"
            f"Previous plan:\n{state['plan'].model_dump_json(indent=2)}\n\n"
            "Return a corrected plan."
        )
    return [SystemMessage(system_prompt(target)), HumanMessage(content)]


def make_planner(
    llm: Runnable | None = None,
    cache: PlanCache | None = None,
    target: Target | None = None,
    contracts: ContractSet | None = None,
    approved: PlanStore | None = None,
) -> Callable[[ScenarioState], dict]:
    def planner(state: ScenarioState) -> dict:
        scenario = state["scenario"]
        log: list[str] = []

        def reuse(plan: TestPlan, source: str, label: str) -> dict:
            log.append(f"planner: attempt 1, {label} (no LLM call)")
            return {
                "plan": plan.model_copy(update={"scenario_id": scenario.id}),
                "plan_source": source,
                "attempts": 1,
                "log": log,
            }

        # First attempt only: a human-approved plan, then a proven cached plan, then the LLM.
        # Retries (after a test_defect) always go to the LLM, with the evaluator's feedback.
        if state["attempts"] == 0:
            if approved is not None:
                plan, warning = approved.get(scenario)
                if warning:
                    log.append(f"planner: WARNING {warning}")
                if plan is not None:
                    if not (problems := find_plan_problems(plan, scenario, contracts)):
                        return reuse(plan, "approved", "approved plan")
                    log.append(
                        f"planner: WARNING approved plan breaks current rules: {problems}"
                    )
            if cache is not None:
                cached = cache.get(scenario)
                if cached is not None and not find_plan_problems(
                    cached, scenario, contracts
                ):
                    return reuse(cached, "cache", "cached plan")

        structured_llm = llm or get_llm(TestPlan)
        messages = build_messages(state, target)

        for corrections in range(MAX_SELF_CORRECTIONS + 1):
            plan = structured_llm.invoke(messages)
            problems = find_plan_problems(plan, scenario, contracts)
            if not problems:
                break
            log.append(f"planner: invalid plan ({'; '.join(problems)})")
            # Show the LLM its own answer and exactly what is wrong with it.
            messages = [
                *messages,
                AIMessage(plan.model_dump_json()),
                HumanMessage(
                    "That plan is invalid:\n- "
                    + "\n- ".join(problems)
                    + "\nReturn a corrected plan for the same scenario."
                ),
            ]
        else:
            raise PlannerError(
                f"{scenario.id}: no valid plan after {MAX_SELF_CORRECTIONS} "
                f"self-corrections: {problems}"
            )

        # Identifiers belong to the harness, never to the LLM.
        plan = plan.model_copy(update={"scenario_id": scenario.id})
        attempt = state["attempts"] + 1
        model = getattr(structured_llm, "last_model", None)
        log.append(
            f"planner: attempt {attempt}, {len(plan.actions)} actions, "
            f"{corrections} self-corrections, model={model}"
        )
        return {
            "plan": plan,
            "plan_source": f"llm:{model}",
            "attempts": attempt,
            "log": log,
        }

    return planner
