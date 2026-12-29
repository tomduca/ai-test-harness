"""The judge's golden set: failures whose right outcome a human has decided.

Each case keeps what the judge will see (scenario, plan, execution with the final ARIA
snapshot) and the expected outcome. The deterministic verdict is not stored: it is computed
when the set is evaluated, so it always reflects the current rules.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from ai_test_harness.schemas.plan import TestPlan
from ai_test_harness.schemas.results import ExecutionResult, Outcome
from ai_test_harness.schemas.scenario import Scenario

CaseSource = Literal["synthetic", "real", "hand-made"]


class JudgeCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    source: CaseSource  # synthetic: fake site; real: live site; hand-made: no browser
    description: str  # what happened, for the human reading the results
    expected: Outcome  # decided by a human, never by a model
    scenario: Scenario
    plan: TestPlan
    execution: ExecutionResult

    @model_validator(mode="after")
    def _only_failures(self):
        if self.execution.passed or self.expected == "pass":
            raise ValueError("the judge only reviews failures: use a failed execution")
        return self


def save_case(case: JudgeCase, directory: Path) -> Path:
    """Write a case as JSON, without evidence paths (they point to temporary folders)."""
    directory.mkdir(parents=True, exist_ok=True)
    portable = case.model_copy(
        update={"execution": case.execution.model_copy(update={"evidence": []})}
    )
    path = directory / f"{case.name}.json"
    path.write_text(portable.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def load_cases(directory: Path) -> list[JudgeCase]:
    return [
        JudgeCase.model_validate_json(path.read_text(encoding="utf-8"))
        for path in sorted(directory.glob("*.json"))
    ]
