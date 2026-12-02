from ai_test_harness.approved_plans import PlanStore
from ai_test_harness.schemas.plan import Goto, TestPlan
from ai_test_harness.schemas.scenario import Scenario, Step

SCENARIO = Scenario(
    id="demo::s[1]",
    feature="Demo",
    name="s",
    uri="demo.feature",
    steps=[Step(text="a")],
)
PLAN = TestPlan(scenario_id="demo::s[1]", actions=[Goto(path="/", step=0)])


def test_a_recorded_plan_is_returned(tmp_path):
    store = PlanStore(tmp_path)
    store.record(SCENARIO, PLAN, "pass", "llm:fake")
    assert store.get(SCENARIO) == (PLAN, None)


def test_files_are_named_after_the_scenario(tmp_path):
    path = PlanStore(tmp_path).record(SCENARIO, PLAN, "product_bug", None)
    assert path.name == "demo-s-1.json"
    assert '"recorded_outcome": "product_bug"' in path.read_text()


def test_a_changed_scenario_makes_the_approval_stale(tmp_path):
    store = PlanStore(tmp_path)
    store.record(SCENARIO, PLAN, "pass", None)
    edited = SCENARIO.model_copy(update={"steps": [Step(text="a, edited")]})
    plan, warning = store.get(edited)
    assert plan is None
    assert "stale" in warning


def test_an_unparsable_plan_is_reported(tmp_path):
    store = PlanStore(tmp_path)
    store.record(SCENARIO, PLAN, "pass", None)
    store.path(SCENARIO).write_text('{"plan": "from an older vocabulary"}')
    plan, warning = store.get(SCENARIO)
    assert plan is None
    assert "no longer parses" in warning
