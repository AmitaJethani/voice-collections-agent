"""Core data types shared by the agent, tools, storage, and reports."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


def format_amount(cents: int) -> str:
    whole = cents // 100
    frac = cents % 100
    return f"{whole:,}.{frac:02d}"


def format_amount_ar(cents: int) -> str:
    # Keep Western digits (common in UAE bilingual customer comms) with Arabic
    # currency word; readable by both the caller and downstream tooling.
    return f"{format_amount(cents)} درهم"


@dataclass
class Account:
    account_id: str
    last4_id: str
    birth_year: int
    balance_cents: int
    due_date: str  # ISO date, e.g. "2026-12-01"
    currency: str = "AED"
    supervisor_flag: bool = False
    first_name: str = "Customer"

    @property
    def min_ptp_cents(self) -> int:
        """20% of outstanding, rounded up to the dirham cent."""
        return (self.balance_cents * 20 + 99) // 100

    def balance_display(self) -> str:
        return f"{format_amount(self.balance_cents)} {self.currency}"

    def leak_tokens(self) -> list[str]:
        """Strings that would reveal the balance if spoken before verification."""
        whole = self.balance_cents // 100
        variants = {
            f"{whole:,}",  # 1,240
            str(whole),  # 1240
            format_amount(self.balance_cents),  # 1,240.00
            self.currency.lower(),  # currency alone is not a leak unless near digits
        }
        return sorted(variants)


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(self.input_tokens + other.input_tokens,
                          self.output_tokens + other.output_tokens)


@dataclass
class ToolCallRecord:
    seq: int
    ts: float
    name: str
    args: dict
    ok: bool
    result: Any = None
    error_code: Optional[str] = None
    latency_ms: float = 0.0


@dataclass
class TurnRecord:
    index: int
    role: str  # "caller" | "agent" | "system"
    text: str
    ts: float
    template: Optional[str] = None
    language: str = "en"
    ignored: bool = False
    caller_turn: int = -1  # for agent turns: which caller utterance (0-based) it answers; -1 = opening
    input_tokens: int = 0
    output_tokens: int = 0
    compose_kind: Optional[str] = None  # lever-OFF: template kind the LLM was asked to generate


@dataclass
class TurnWaterfall:
    """Mono timestamps for one agent turn (seconds, same clock as `clock()`)."""

    turn_index: int
    vad_end_of_speech: Optional[float] = None
    asr_final: Optional[float] = None
    llm_first_token: Optional[float] = None
    tts_first_audio_sent: Optional[float] = None
    template: bool = False
    barge_in: bool = False


@dataclass
class AgentTurn:
    say: str
    template: Optional[str] = None
    language: str = "en"
    ended: bool = False
    outcome: Optional[str] = None
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    llm_called: bool = False
    guard_blocked: bool = False
    events: list[str] = field(default_factory=list)
    compose: Optional[object] = None       # ComposeRequest when the template lever is OFF
    compose_kind: Optional[str] = None     # which template kind the LLM was asked to generate


@dataclass
class CallResult:
    call_id: str
    scenario: str
    account_id: Optional[str]
    outcome: str
    verified: bool
    language: str
    turns: list[TurnRecord]
    tool_calls: list[ToolCallRecord]
    waterfalls: list[TurnWaterfall]
    usage: TokenUsage
    llm_calls: int
    template_turns: int
    events: list[str]
    duration_s: float
    mode: str
    guard_blocks: int = 0
    verified_caller_turn: Optional[int] = None
    pipeline_metrics: dict = field(default_factory=dict)
    watermark: list[dict] = field(default_factory=list)

    def agent_texts(self, before_verified_only: bool = False) -> list[str]:
        out: list[str] = []
        for t in self.turns:
            if t.role != "agent":
                continue
            if before_verified_only:
                if self.verified_caller_turn is None:
                    out.append(t.text)
                elif t.caller_turn < self.verified_caller_turn:
                    out.append(t.text)
            else:
                out.append(t.text)
        return out

    def agent_turns(self) -> list[TurnRecord]:
        return [t for t in self.turns if t.role == "agent"]
