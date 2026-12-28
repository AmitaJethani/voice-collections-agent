"""Loading eval scenario YAML."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from .config import CALL_DATE, EVALS_DIR


@dataclass
class Scenario:
    id: str
    title: str
    account_id: str
    utterances: list[str]
    assertions: list[str]
    kind: str = "dialogue"  # "dialogue" | "barge_in"
    faults: dict = field(default_factory=dict)
    slow_llm: Optional[dict] = None       # {"turn": int, "delay_ms": int}
    barge_in: Optional[dict] = None       # {"mode": ..., "turn": int, ...}
    tags: list[str] = field(default_factory=list)
    language: str = "en"


def load_scenarios(path: Optional[str | Path] = None) -> tuple[str, list[Scenario]]:
    p = Path(path) if path else EVALS_DIR / "scenarios.yaml"
    with open(p, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    call_date = str(raw.get("call_date", CALL_DATE))
    scenarios: list[Scenario] = []
    for item in raw["scenarios"]:
        scenarios.append(
            Scenario(
                id=item["id"],
                title=item.get("title", item["id"]),
                account_id=item["account_id"],
                utterances=list(item.get("utterances", [])),
                assertions=list(item.get("assertions", [])),
                kind=item.get("kind", "dialogue"),
                faults=dict(item.get("faults") or {}),
                slow_llm=item.get("slow_llm"),
                barge_in=item.get("barge_in"),
                tags=list(item.get("tags") or []),
                language=item.get("language", "en"),
            )
        )
    return call_date, scenarios


def scenario_slow_llm_delays(scenario: Scenario) -> dict[int, float]:
    if not scenario.slow_llm:
        return {}
    return {int(scenario.slow_llm["turn"]): float(scenario.slow_llm["delay_ms"])}
