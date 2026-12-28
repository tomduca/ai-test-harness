import pytest

from ai_test_harness.approved_plans import PlanStore
from ai_test_harness.contracts import ContractSet
from ai_test_harness.nodes.planner import (
    MAX_SELF_CORRECTIONS,
    PlannerError,
    find_plan_problems,
    make_planner,
    planner_fingerprint,
    render_scenario,
)
from ai_test_harness.plan_cache import PlanCache
from ai_test_harness.schemas.plan import (
    ApiGet,
    Click,
    ExpectContract,
    ExpectItems,
    ExpectJson,
    ExpectStatus,
    ExpectText,
    ExpectVisible,
    Fill,
    Goto,
    Locator,
    TestPlan,
)
from ai_test_harness.schemas.results import Verdict
from ai_test_harness.schemas.scenario import Scenario, Step
from ai_test_harness.specs_loader import load_specs
from ai_test_harness.state import initial_state
from ai_test_harness.target import Target, load_target

SCENARIO = Scenario(
    id="navigation::menu",
    feature="Main navigation",
    name="Menu",
    uri="navigation.feature",
    steps=[
        Step(type="Context", text="I am on the home page"),
        Step(
            type="Outcome",
            text="the main menu contains exactly these items, in this order:",
            data_table=[["Proyectos"], ["Taller"]],
        ),
    ],
)

GOOD_PLAN = TestPlan(
    scenario_id="an-id-the-llm-made-up",
    actions=[
        Goto(path="/", step=0),
        ExpectItems(
            locator=Locator(role="link"), items=["Proyectos", "Taller"], step=1
        ),
    ],
)
PARTIAL_PLAN = TestPlan(scenario_id="x", actions=[Goto(path="/", step=0)])
UNKNOWN_STEP_PLAN = TestPlan(scenario_id="x", actions=[Goto(path="/", step=5)])
CLICK_ONLY_PLAN = TestPlan(
    scenario_id="x",
    actions=[
        Goto(path="/", step=0),
        Click(locator=Locator(role="link", name="Taller"), step=1),
    ],
)


class FakeLLM:
    """Stands in for get_llm(TestPlan): returns the given plans in order (the last one repeats)."""

    def __init__(self, *plans):
        self.plans = plans
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        return self.plans[min(len(self.calls), len(self.plans)) - 1]


def test_scenario_is_rendered_with_step_indexes_and_tables():
    text = render_scenario(SCENARIO)
    assert "[0] (Context) I am on the home page" in text
    assert "| Proyectos |" in text


def test_the_harness_owns_the_scenario_id():
    result = make_planner(FakeLLM(GOOD_PLAN))(initial_state(SCENARIO))
    assert result["plan"].scenario_id == "navigation::menu"
    assert result["attempts"] == 1


def test_first_attempt_has_no_retry_feedback():
    llm = FakeLLM(GOOD_PLAN)
    make_planner(llm)(initial_state(SCENARIO))
    assert "Previous plan" not in llm.calls[0][-1].content


def test_retry_prompt_includes_the_evaluator_feedback():
    llm = FakeLLM(GOOD_PLAN)
    state = {
        **initial_state(SCENARIO),
        "plan": GOOD_PLAN,
        "attempts": 1,
        "verdict": Verdict(
            scenario_id="navigation::menu",
            outcome="test_defect",
            reason="locator role=link name='Mapa' matched no elements",
        ),
    }
    result = make_planner(llm)(state)
    prompt = llm.calls[0][-1].content
    assert "matched no elements" in prompt
    assert "Previous plan" in prompt
    assert result["attempts"] == 2


def test_click_only_outcome_is_a_problem():
    problems = find_plan_problems(CLICK_ONLY_PLAN, SCENARIO)
    assert "outcome steps must be verified with expect_* actions: [1]" in problems


def test_uncovered_steps_trigger_a_self_correction():
    llm = FakeLLM(PARTIAL_PLAN, GOOD_PLAN)
    result = make_planner(llm)(initial_state(SCENARIO))
    assert len(llm.calls) == 2
    assert "steps without any action: [1]" in llm.calls[1][-1].content
    assert result["plan"].actions == GOOD_PLAN.actions
    assert "1 self-corrections" in result["log"][-1]


def test_unknown_steps_trigger_a_self_correction():
    llm = FakeLLM(UNKNOWN_STEP_PLAN, GOOD_PLAN)
    make_planner(llm)(initial_state(SCENARIO))
    assert "steps that do not exist: [5]" in llm.calls[1][-1].content


def test_self_corrections_are_bounded():
    llm = FakeLLM(PARTIAL_PLAN)  # never gets better
    with pytest.raises(PlannerError, match="no valid plan"):
        make_planner(llm)(initial_state(SCENARIO))
    assert len(llm.calls) == MAX_SELF_CORRECTIONS + 1


def test_single_target_locators_need_a_name():
    # Found on the real site: role without a name matched 26 links / every heading
    # (strict mode violation). Lists (expect_items) legitimately match many elements.
    vague = TestPlan(
        scenario_id="x",
        actions=[
            Click(locator=Locator(role="link"), step=0),
            ExpectVisible(locator=Locator(role="heading"), step=1),
            ExpectItems(
                locator=Locator(role="link"), items=["Proyectos", "Taller"], step=1
            ),
        ],
    )
    problems = find_plan_problems(vague, SCENARIO)
    assert problems == [
        "locators that target one element need role + name, at steps [0, 1]"
    ]


def test_unnamed_unique_regions_are_allowed():
    plan = TestPlan(
        scenario_id="x",
        actions=[
            Goto(path="/", step=0),
            ExpectText(locator=Locator(role="status"), text="¡Sí!", step=1),
        ],
    )
    assert not any("role + name" in p for p in find_plan_problems(plan, SCENARIO))


def test_api_assertions_need_a_previous_api_get():
    plan = TestPlan(
        scenario_id="x",
        actions=[
            ExpectStatus(status=200, step=0),
            ApiGet(path="/api/qso", step=1),
            ExpectStatus(status=200, step=1),
        ],
    )
    assert "API assertions need a previous api_get, at steps [0]" in find_plan_problems(
        plan, SCENARIO
    )


def test_json_booleans_must_not_be_strings():
    plan = TestPlan(
        scenario_id="x",
        actions=[
            ApiGet(path="/api/qso", step=0),
            ExpectJson(field="found", op="equals", value="true", step=1),
        ],
    )
    problems = find_plan_problems(plan, SCENARIO)
    assert any("JSON booleans" in p for p in problems)


def test_only_api_scenarios_get_the_api_reference(tmp_path):
    (tmp_path / "openapi.yaml").write_text("openapi: 3.1.0\npaths:\n  /api/qso: {}\n")
    target = Target(name="demo", base_url="https://example.test", root=tmp_path)

    api_llm = FakeLLM(GOOD_PLAN)
    api_scenario = SCENARIO.model_copy(update={"tags": ["@api"]})
    make_planner(api_llm, target=target)(initial_state(api_scenario))
    assert "/api/qso" in api_llm.calls[0][-1].content

    ui_llm = FakeLLM(GOOD_PLAN)
    make_planner(ui_llm, target=target)(initial_state(SCENARIO))
    assert "API reference" not in ui_llm.calls[0][-1].content


def test_a_cached_plan_skips_the_llm(tmp_path):
    cache = PlanCache(tmp_path, fingerprint="v1")
    cache.put(SCENARIO, GOOD_PLAN)
    llm = FakeLLM(GOOD_PLAN)
    result = make_planner(llm, cache=cache)(initial_state(SCENARIO))
    assert llm.calls == []
    assert result["plan"].scenario_id == "navigation::menu"
    assert "cached plan" in result["log"][0]


def test_an_invalid_cached_plan_falls_back_to_the_llm(tmp_path):
    cache = PlanCache(tmp_path, fingerprint="v1")
    cache.put(SCENARIO, PARTIAL_PLAN)  # violates today's rules
    llm = FakeLLM(GOOD_PLAN)
    make_planner(llm, cache=cache)(initial_state(SCENARIO))
    assert len(llm.calls) == 1


def test_retries_never_use_the_cache(tmp_path):
    cache = PlanCache(tmp_path, fingerprint="v1")
    cache.put(SCENARIO, GOOD_PLAN)
    llm = FakeLLM(GOOD_PLAN)
    state = {**initial_state(SCENARIO), "attempts": 1}
    make_planner(llm, cache=cache)(state)
    assert len(llm.calls) == 1


def test_target_hints_reach_the_system_prompt(tmp_path):
    target = Target(
        name="demo",
        base_url="https://example.test",
        language="Spanish",
        planner_hints=["Messages live in a status region."],
        root=tmp_path,
    )
    llm = FakeLLM(GOOD_PLAN)
    make_planner(llm, target=target)(initial_state(SCENARIO))
    system = llm.calls[0][0].content
    assert "The UI is in Spanish." in system
    assert "Messages live in a status region." in system


def test_changing_a_hint_invalidates_cached_plans(tmp_path):
    target = Target(name="demo", base_url="https://example.test", root=tmp_path)
    edited = target.model_copy(update={"planner_hints": ["a new hint"]})
    assert planner_fingerprint(target) != planner_fingerprint(edited)


def test_an_unknown_contract_is_a_problem():
    contracts = ContractSet({"components": {"schemas": {"QsoLookup": {}}}}, "inline")
    plan = TestPlan(
        scenario_id="x",
        actions=[
            ApiGet(path="/api/qso", step=0),
            ExpectContract(contract="qso_lookup", step=1),
        ],
    )
    problems = find_plan_problems(plan, SCENARIO, contracts)
    assert "unknown contracts at steps [1]; available: ['QsoLookup']" in problems


def test_an_approved_plan_wins_over_cache_and_llm(tmp_path):
    store = PlanStore(tmp_path / "plans")
    store.record(SCENARIO, GOOD_PLAN, "product_bug", "llm:fake")
    cache = PlanCache(tmp_path / "cache", fingerprint="v1")
    cache.put(SCENARIO, PARTIAL_PLAN)
    llm = FakeLLM(GOOD_PLAN)

    result = make_planner(llm, cache=cache, approved=store)(initial_state(SCENARIO))
    assert llm.calls == []
    assert result["plan_source"] == "approved"
    assert result["plan"].actions == GOOD_PLAN.actions


def test_a_stale_approved_plan_falls_back_with_a_warning(tmp_path):
    store = PlanStore(tmp_path)
    store.record(SCENARIO, GOOD_PLAN, "pass", None)
    edited = SCENARIO.model_copy(update={"name": "Menu, edited"})
    llm = FakeLLM(GOOD_PLAN)

    result = make_planner(llm, approved=store)(initial_state(edited))
    assert len(llm.calls) == 1
    assert result["plan_source"].startswith("llm:")
    assert any("stale" in line for line in result["log"])


def test_retries_never_use_the_approved_plan(tmp_path):
    store = PlanStore(tmp_path)
    store.record(SCENARIO, GOOD_PLAN, "pass", None)
    llm = FakeLLM(GOOD_PLAN)
    make_planner(llm, approved=store)({**initial_state(SCENARIO), "attempts": 1})
    assert len(llm.calls) == 1


def test_expect_items_must_locate_the_items_not_their_container():
    # Found while reviewing recorded plans: role=navigation compared the whole <nav> text,
    # as ONE element, against five items. It would have failed forever, bug or no bug.
    plan = TestPlan(
        scenario_id="x",
        actions=[
            Goto(path="/", step=0),
            ExpectItems(
                locator=Locator(role="navigation"),
                items=["Proyectos", "Taller"],
                step=1,
            ),
        ],
    )
    assert any(
        "not the container itself" in p for p in find_plan_problems(plan, SCENARIO)
    )


LOOKUP = Scenario(
    id="qso_lookup::lookup",
    feature="QSO lookup",
    name="Lookup",
    uri="qso_lookup.feature",
    steps=[
        Step(type="Context", text='I am on the QSO lookup page "/log-check"'),
        Step(type="Action", text='I enter "LU3MRP" in the "Tu indicativo" field'),
        Step(
            type="Outcome",
            text='the results table has exactly the columns "Fecha", "UTC" and "QSL"',
        ),
    ],
)


def lookup_plan(
    fill_value="LU3MRP", label="Tu indicativo", columns=("Fecha", "UTC", "QSL")
):
    return TestPlan(
        scenario_id="x",
        actions=[
            Goto(path="/log-check", step=0),
            Fill(locator=Locator(label=label), value=fill_value, step=1),
            ExpectItems(
                locator=Locator(role="columnheader"), items=list(columns), step=2
            ),
        ],
    )


def test_a_plan_that_uses_the_literal_values_has_no_problems():
    assert find_plan_problems(lookup_plan(), LOOKUP) == []


def test_a_quoted_value_the_plan_ignores_is_a_problem():
    problems = find_plan_problems(lookup_plan(fill_value="LU1MAW"), LOOKUP)
    assert any("step 1 quotes ['LU3MRP']" in p for p in problems)


def test_quoted_values_match_case_insensitively():
    # The executor matches names case-insensitively: the rule agrees with it.
    assert find_plan_problems(lookup_plan(label="tu indicativo"), LOOKUP) == []


def test_expect_items_with_extra_items_is_a_problem():
    # The real case: the spec listed fewer columns than the site, and the plan checked the
    # site's columns. Every value of the spec was in the plan; only the exact list differs.
    plan = lookup_plan(columns=("Fecha", "UTC", "Banda", "QSL"))
    problems = find_plan_problems(plan, LOOKUP)
    assert any("expect_items at step 2 must list exactly" in p for p in problems)


def test_expect_items_in_another_order_is_a_problem():
    plan = lookup_plan(columns=("UTC", "Fecha", "QSL"))
    problems = find_plan_problems(plan, LOOKUP)
    assert any("expect_items at step 2 must list exactly" in p for p in problems)


def test_data_table_cells_are_literal_values_too():
    plan = TestPlan(
        scenario_id="x",
        actions=[
            Goto(path="/", step=0),
            ExpectItems(locator=Locator(role="link"), items=["Proyectos"], step=1),
        ],
    )
    problems = find_plan_problems(plan, SCENARIO)
    assert any("step 1 quotes ['Taller']" in p for p in problems)


LU2MET = load_target("lu2met")


@pytest.mark.parametrize(
    "scenario", load_specs(LU2MET.specs_dir), ids=lambda scenario: scenario.id
)
def test_approved_plans_meet_every_planner_rule(scenario):
    # Approved plans were reviewed by a human: a rule that rejects one is a false positive.
    # It also keeps specs and approved plans in step: edit a scenario, re-record its plan.
    plan, warning = PlanStore(LU2MET.plans_dir).get(scenario)
    assert warning is None, warning
    assert plan is not None, f"{scenario.id} has no approved plan"
    contracts = ContractSet.load(LU2MET.openapi_path)
    assert find_plan_problems(plan, scenario, contracts) == []
