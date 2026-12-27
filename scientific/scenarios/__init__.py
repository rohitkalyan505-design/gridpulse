"""
GridPulse — Deterministic Synthetic Scenario Suite (Stage 7C.1)
"""

from scientific.scenarios.catalog import get_scenario, get_scenario_catalog
from scientific.scenarios.contracts import (
    SCENARIO_SCHEMA_VERSION,
    BehaviorClassification,
    ScenarioCategory,
    ScenarioCheckResult,
    ScenarioExpectation,
    ScenarioRunOutcome,
    SyntheticScenario,
)
from scientific.scenarios.runner import (
    evaluate_scenario,
    format_summary_text,
    outcomes_to_json,
    run_scenarios,
)

__all__ = [
    "SCENARIO_SCHEMA_VERSION",
    "BehaviorClassification",
    "ScenarioCategory",
    "ScenarioExpectation",
    "ScenarioCheckResult",
    "SyntheticScenario",
    "ScenarioRunOutcome",
    "get_scenario_catalog",
    "get_scenario",
    "evaluate_scenario",
    "run_scenarios",
    "format_summary_text",
    "outcomes_to_json",
]
