"""Approved plans: LLM-proposed plans that a human reviewed and committed.

Committing a recorded plan IS the approval. Approved plans make runs deterministic and
LLM-free, and unlike the cache they may cover product_bug scenarios: a human confirmed
that the bug is real.
"""

import hashlib
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from ai_test_harness.schemas.plan import TestPlan
from ai_test_harness.schemas.results import Outcome
from ai_test_harness.schemas.scenario import Scenario

RECORDABLE_OUTCOMES = {"pass", "product_bug"}


def scenario_hash(scenario: Scenario) -> str:
    return hashlib.sha256(
        scenario.model_dump_json(exclude={"uri"}).encode()
    ).hexdigest()[:16]


class ApprovedPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: str
    scenario_hash: (
        str  # an approved plan only applies to the exact scenario it was reviewed for
    )
    recorded_outcome: Outcome
    recorded_by: str | None = (
        None  # where the plan came from, e.g. "llm:groq:openai/gpt-oss-120b"
    )
    plan: TestPlan


class PlanStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def path(self, scenario: Scenario) -> Path:
        slug = re.sub(r"[^a-z0-9]+", "-", scenario.id.lower()).strip("-")
        return self.directory / f"{slug}.json"

    def get(self, scenario: Scenario) -> tuple[TestPlan | None, str | None]:
        """Return (plan, warning). A plan that no longer applies comes back as a warning."""
        path = self.path(scenario)
        if not path.exists():
            return None, None
        try:
            approved = ApprovedPlan.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except ValidationError, ValueError:
            return None, f"approved plan {path.name} no longer parses: re-record it"
        if approved.scenario_hash != scenario_hash(scenario):
            return (
                None,
                f"approved plan {path.name} is stale (the scenario changed): re-record it",
            )
        return approved.plan, None

    def record(
        self, scenario: Scenario, plan: TestPlan, outcome: Outcome, source: str | None
    ) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        approved = ApprovedPlan(
            scenario_id=scenario.id,
            scenario_hash=scenario_hash(scenario),
            recorded_outcome=outcome,
            recorded_by=source,
            plan=plan,
        )
        path = self.path(scenario)
        path.write_text(approved.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return path
