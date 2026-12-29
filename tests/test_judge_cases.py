from pathlib import Path

import pytest
from pydantic import ValidationError

from ai_test_harness.judge_cases import JudgeCase, load_cases, save_case
from ai_test_harness.nodes.evaluator import evaluate
from ai_test_harness.schemas.plan import Click, Goto, Locator, TestPlan
from ai_test_harness.schemas.results import ActionResult, ExecutionResult
from ai_test_harness.schemas.scenario import Scenario, Step

GOLDEN_SET = Path("evals/judge/cases")


def a_case(**changes) -> JudgeCase:
    fields = {
        "name": "removed-link",
        "source": "hand-made",
        "description": "The link the spec expects is not on the page.",
        "expected": "product_bug",
        "scenario": Scenario(
            id="navigation::taller",
            feature="Main navigation",
            name="Taller",
            uri="navigation.feature",
            steps=[Step(type="Action", text='I select the "Taller" menu item')],
        ),
        "plan": TestPlan(
            scenario_id="navigation::taller",
            actions=[
                Goto(path="/", step=0),
                Click(locator=Locator(role="link", name="Taller"), step=0),
            ],
        ),
        "execution": ExecutionResult(
            scenario_id="navigation::taller",
            passed=False,
            actions=[
                ActionResult(index=0, step=0, action="goto", status="passed"),
                ActionResult(
                    index=1,
                    step=0,
                    action="click",
                    status="failed",
                    error="Locator.click: Timeout 1500ms exceeded.",
                ),
            ],
            evidence=["/tmp/xyz/final.png"],
            aria_snapshot='- navigation:\n  - link "Proyectos"',
        ),
    }
    return JudgeCase(**{**fields, **changes})


def test_a_case_round_trips_without_its_temporary_evidence_paths(tmp_path):
    save_case(a_case(), tmp_path)
    [loaded] = load_cases(tmp_path)
    assert loaded.execution.evidence == []
    assert loaded.execution.aria_snapshot == a_case().execution.aria_snapshot
    assert loaded.expected == "product_bug"


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        JudgeCase.model_validate({**a_case().model_dump(), "verdict": "pass"})


def test_the_judge_only_reviews_failures():
    passed = a_case().execution.model_copy(update={"passed": True, "actions": []})
    with pytest.raises(ValidationError, match="only reviews failures"):
        a_case(execution=passed)


# The committed golden set (evals/judge/cases), built by evals/judge/build_cases.py.


def test_the_golden_set_has_every_failure_outcome():
    expected = {case.expected for case in load_cases(GOLDEN_SET)}
    assert expected == {"product_bug", "test_defect", "infra_error"}


def test_the_golden_set_includes_cases_the_rules_get_wrong():
    # Without them the set could not show whether the judge adds anything.
    wrong = [
        case.name
        for case in load_cases(GOLDEN_SET)
        if evaluate(case.execution).outcome != case.expected
    ]
    assert len(wrong) >= 2, wrong


def test_case_names_match_their_files():
    for path in sorted(GOLDEN_SET.glob("*.json")):
        assert JudgeCase.model_validate_json(path.read_text()).name == path.stem
