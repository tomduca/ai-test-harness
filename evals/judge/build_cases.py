"""Build the judge's golden set (evals/judge/cases/*.json).

Each case runs a plan with the real executor and keeps the evidence the judge will see,
plus the outcome a human decided. The expected outcomes below are part of the review:
change one only if you disagree with it, and say why in its description.

    uv run python evals/judge/build_cases.py          # synthetic and hand-made cases
    uv run python evals/judge/build_cases.py --real   # also replay plans on the live site
"""

import argparse
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ai_test_harness.judge_cases import JudgeCase, save_case
from ai_test_harness.nodes.evaluator import evaluate
from ai_test_harness.nodes.executor import execute_plan
from ai_test_harness.schemas.plan import (
    Click,
    ExpectItems,
    ExpectText,
    ExpectVisible,
    Fill,
    Goto,
    Locator,
    Scope,
    TestPlan,
)
from ai_test_harness.schemas.results import ActionResult, ExecutionResult
from ai_test_harness.schemas.scenario import Scenario, Step

CASES_DIR = Path(__file__).parent / "cases"
FAKE_SITE = "http://harness.test"
LIVE_SITE = "https://www.lu2met.ar"
NAV = Scope(role="navigation")
MENU = ["Proyectos", "En el aire", "QSOs", "Taller", "Directorio"]


# --- A small fake site, close enough to the real one -------------------------------------


def html(body: str) -> str:
    return (
        '<!doctype html><html lang="es"><head><meta charset="utf-8">'
        '<link rel="icon" href="data:,"></head>'
        f"<body>{body}</body></html>"
    )


def home(menu: list[str] = MENU, en_link: bool = True) -> str:
    links = "".join(f'<a href="#{i}">{item}</a>' for i, item in enumerate(menu))
    english = '<a href="/en/">EN</a>' if en_link else ""
    return html(
        f'<header><nav aria-label="Secciones">{links}</nav>{english}</header>'
        "<main><section><h2>Del banco de trabajo</h2></section>"
        "<section><h2>El taller</h2></section></main>"
    )


def log_check(on_click: str) -> str:
    return html(
        '<label for="c">Tu indicativo</label><input id="c">'
        f'<button onclick="{on_click}">Consultar →</button>'
        '<p id="s" role="status"></p>'
    )


ANSWERS_SI = "document.getElementById('s').textContent = 'Sí'"
NEVER_ANSWERS = (
    "const s = document.getElementById('s');"
    " s.setAttribute('aria-busy', 'true'); s.textContent = 'Buscando en el log…'"
)


def site(pages: dict[str, str]):
    def route(route):
        path = urlparse(route.request.url).path
        if path in pages:
            route.fulfill(status=200, content_type="text/html", body=pages[path])
        else:
            route.fulfill(status=404, body="not found")

    return route


# --- Scenarios ----------------------------------------------------------------------------


def scenario(name: str, *steps: tuple[str, str], feature: str = "Main navigation"):
    return Scenario(
        id=f"judge::{name}",
        feature=feature,
        name=name,
        uri="judge.feature",
        steps=[Step(type=kind, text=text) for kind, text in steps],
    )


def plan(name: str, *actions) -> TestPlan:
    return TestPlan(scenario_id=f"judge::{name}", actions=list(actions))


SWITCH_TO_ENGLISH = scenario(
    "switch-to-english",
    ("Context", "I am on the home page"),
    ("Action", 'I select the "EN" language link'),
    ("Outcome", 'the URL path is "/en/"'),
)
SELECT_TALLER = scenario(
    "select-taller",
    ("Context", "I am on the home page"),
    ("Action", 'I select the "Taller" menu item'),
    ("Outcome", 'I see content titled "El taller"'),
)
EXACT_MENU = scenario(
    "exact-menu",
    ("Context", "I am on the home page"),
    ("Outcome", "the main menu contains exactly these items: " + ", ".join(MENU)),
)
LOOKUP_FOUND = scenario(
    "lookup-found",
    ("Context", 'I am on the QSO lookup page "/log-check"'),
    ("Action", 'I enter "LU3MRP" in the "Tu indicativo" field and press "Consultar →"'),
    ("Outcome", 'the result message contains "¡Sí!"'),
    feature="QSO lookup",
)

LOOKUP_ACTIONS = [
    Goto(path="/log-check", step=0),
    Fill(locator=Locator(label="Tu indicativo"), value="LU3MRP", step=1),
    Click(locator=Locator(role="button", name="Consultar →"), step=1),
    ExpectText(locator=Locator(role="status"), text="¡Sí!", step=2),
]
OPEN_ENGLISH = Click(locator=Locator(role="link", name="EN"), step=1)


# --- Cases ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseSpec:
    name: str
    expected: str  # the outcome a human decided
    description: str
    scenario: Scenario
    plan: TestPlan
    pages: dict[str, str] = field(default_factory=dict)  # fake site only


SYNTHETIC = [
    CaseSpec(
        name="en-link-in-the-wrong-scope",
        expected="test_defect",
        description=(
            "The plan looks for the EN link inside the navigation landmark; the page has it "
            "next to the navigation, in the header. The test is wrong, not the site."
        ),
        scenario=SWITCH_TO_ENGLISH,
        plan=plan(
            "switch-to-english",
            Goto(path="/", step=0),
            Click(locator=Locator(role="link", name="EN", within=NAV), step=1),
        ),
        pages={"/": home()},
    ),
    CaseSpec(
        name="en-link-removed",
        expected="product_bug",
        description=(
            "The same plan without the wrong scope, but the page has no EN link anywhere: the "
            "site lost its language switch. The error message is the same as in the scope case."
        ),
        scenario=SWITCH_TO_ENGLISH,
        plan=plan("switch-to-english", Goto(path="/", step=0), OPEN_ENGLISH),
        pages={"/": home(en_link=False)},
    ),
    CaseSpec(
        name="en-link-as-a-button",
        expected="test_defect",
        description=(
            "The spec says the EN language LINK; the plan looks for a button. The page has the "
            "link: the plan used the wrong role."
        ),
        scenario=SWITCH_TO_ENGLISH,
        plan=plan(
            "switch-to-english",
            Goto(path="/", step=0),
            Click(locator=Locator(role="button", name="EN"), step=1),
        ),
        pages={"/": home()},
    ),
    CaseSpec(
        name="menu-item-removed",
        expected="product_bug",
        description=(
            "The spec expects a Taller menu item; the menu has no Taller link. A removed "
            "element, reported by the rules as a wrong locator."
        ),
        scenario=SELECT_TALLER,
        plan=plan(
            "select-taller",
            Goto(path="/", step=0),
            Click(locator=Locator(role="link", name="Taller", within=NAV), step=1),
            ExpectVisible(locator=Locator(role="heading", name="El taller"), step=2),
        ),
        pages={"/": home(menu=["Proyectos", "En el aire", "QSOs", "Directorio"])},
    ),
    CaseSpec(
        name="extra-menu-item",
        expected="product_bug",
        description=(
            "Control case: the menu has an extra Mapa item. The rules already get it right."
        ),
        scenario=EXACT_MENU,
        plan=plan(
            "exact-menu",
            Goto(path="/", step=0),
            ExpectItems(locator=Locator(role="link", within=NAV), items=MENU, step=1),
        ),
        pages={
            "/": home(
                menu=["Proyectos", "En el aire", "Mapa", "QSOs", "Taller", "Directorio"]
            )
        },
    ),
    CaseSpec(
        name="result-text-changed",
        expected="product_bug",
        description=(
            "Control case: the site answers 'Sí' where the spec expects '¡Sí!'."
        ),
        scenario=LOOKUP_FOUND,
        plan=plan("lookup-found", *LOOKUP_ACTIONS),
        pages={"/log-check": log_check(ANSWERS_SI)},
    ),
    CaseSpec(
        name="lookup-never-answers",
        expected="product_bug",
        description=(
            "Control case: after the click the result region stays aria-busy forever."
        ),
        scenario=LOOKUP_FOUND,
        plan=plan("lookup-found", *LOOKUP_ACTIONS),
        pages={"/log-check": log_check(NEVER_ANSWERS)},
    ),
]


def browser_closed_case() -> JudgeCase:
    """Hand-made: the browser died mid-run. No rule knows this message."""
    actions = plan("lookup-found", *LOOKUP_ACTIONS)
    return JudgeCase(
        name="browser-closed-mid-run",
        source="hand-made",
        expected="infra_error",
        description="The browser process died after the page loaded. Nothing in the "
        "message points to the site or to the test; the rules call it unclassified.",
        scenario=LOOKUP_FOUND,
        plan=actions,
        execution=ExecutionResult(
            scenario_id=actions.scenario_id,
            passed=False,
            actions=[
                ActionResult(index=0, step=0, action="goto", status="passed"),
                ActionResult(
                    index=1,
                    step=1,
                    action="fill",
                    status="failed",
                    error="Locator.fill: Target page, context or browser has been closed",
                ),
                ActionResult(index=2, step=1, action="click", status="skipped"),
                ActionResult(index=3, step=2, action="expect_text", status="skipped"),
            ],
            aria_snapshot=None,
        ),
    )


REAL = [
    CaseSpec(
        name="real-en-link-in-the-wrong-scope",
        expected="test_defect",
        description=(
            "Replay on the live site of the plan from the first real runs: the EN link scoped "
            "to the navigation landmark, where it does not live."
        ),
        scenario=SWITCH_TO_ENGLISH,
        plan=plan(
            "switch-to-english",
            Goto(path="/", step=0),
            Click(locator=Locator(role="link", name="EN", within=NAV), step=1),
        ),
    ),
    CaseSpec(
        name="real-extra-menu-item",
        expected="product_bug",
        description=("Control case on the live site: the redundant Mapa item."),
        scenario=EXACT_MENU,
        plan=plan(
            "exact-menu",
            Goto(path="/", step=0),
            ExpectItems(locator=Locator(role="link", within=NAV), items=MENU, step=1),
        ),
    ),
]


def run(spec: CaseSpec, *, source: str, **execution) -> JudgeCase:
    with tempfile.TemporaryDirectory() as tmp:
        result = execute_plan(spec.plan, evidence_dir=Path(tmp), **execution)
    return JudgeCase(
        name=spec.name,
        source=source,
        expected=spec.expected,
        description=spec.description,
        scenario=spec.scenario,
        plan=spec.plan,
        execution=result,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--real", action="store_true", help="also run on the live site")
    args = parser.parse_args()

    cases = [
        run(
            spec,
            source="synthetic",
            base_url=FAKE_SITE,
            route=site(spec.pages),
            timeout_ms=1500,
            settle_timeout_ms=2000,
        )
        for spec in SYNTHETIC
    ]
    cases.append(browser_closed_case())
    if args.real:
        cases += [
            run(
                spec,
                source="real",
                base_url=LIVE_SITE,
                timeout_ms=5000,
                settle_timeout_ms=20000,
            )
            for spec in REAL
        ]

    for case in cases:
        save_case(case, CASES_DIR)
        rules = evaluate(case.execution).outcome
        mark = "  " if rules == case.expected else "≠ "
        print(f"{mark}{case.name:34} expected {case.expected:12} rules say {rules}")


if __name__ == "__main__":
    main()
