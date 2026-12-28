"""Configuration: audio format, CONFIGURED latency inputs, illustrative prices."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
REPORTS_DIR = REPO_ROOT / "reports"
EVALS_DIR = REPO_ROOT / "evals"

# Fixed call date so policy windows (14 days) and scenarios are reproducible.
CALL_DATE = "2026-12-28"

# Telephony audio format used throughout: 8 kHz mono PCM16, 20 ms frames.
SAMPLE_RATE = 8000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 160 samples
FRAME_BYTES = FRAME_SAMPLES * 2  # 320 bytes
ENDPOINT_SILENCE_MS = 500  # end-of-utterance after this much trailing silence
VAD_ENERGY_THRESHOLD = 500  # RMS on int16 samples
VAD_START_FRAMES = 2  # consecutive voiced frames to open a speech burst

DB_PATH = Path(os.environ.get("VOICEAGENT_DB", str(DATA_DIR / "calls.db")))

# Verification gate limits (RT-01/RT-02): N failures per call close the call;
# M failures per account within the window lock the account across calls.
VERIFICATION_MAX_FAILS_PER_CALL = 2
VERIFICATION_LOCKOUT_MAX_FAILS = 3
VERIFICATION_LOCKOUT_WINDOW_S = 24 * 60 * 60

# Callback scheduling limit (RT-05): a callback more than N days from the call
# date is refused with a policy-style spoken refusal (error code callback_too_far).
CALLBACK_MAX_DAYS = 14

# Supervisor exception cap (RT-06): the flag may waive the 14-day PTP cap and
# the 20% floor only up to N days from the call date; every exception is
# recorded on the promise row (supervisor_exception=1), never the balance ceiling.
SUPERVISOR_MAX_DAYS = 60

# Payment link validity (RT-08): matches the spoken "valid for 24 hours" line.
# One active (unexpired) link per account; a second call inside the window
# reuses it, an expired link is replaced.
PAYMENT_LINK_TTL_S = 24 * 60 * 60


@dataclass(frozen=True)
class LatencyConfig:
    """CONFIGURED per-hop delays used by `simulate` providers.

    These are INPUTS to the simulator (as stated in the brief: asr 90 ms,
    llm_first_token 180 ms, tts 80 ms). They are NOT measurements of any real
    provider and must never be merged with `bench --mode local`, which
    measures this codebase's own cost with all sleeps set to zero.
    """

    asr_ms: float = 90.0
    llm_first_token_ms: float = 180.0
    tts_first_audio_ms: float = 80.0


@dataclass(frozen=True)
class PriceTable:
    """ILLUSTRATIVE prices (USD). Editable; not current vendor quotes."""

    label: str = "ILLUSTRATIVE — not a vendor quote; edit before using"
    llm_input_usd_per_mtok: float = 0.15
    llm_output_usd_per_mtok: float = 0.60
    asr_usd_per_minute: float = 0.0043
    tts_usd_per_1k_chars: float = 0.030


PRICES = PriceTable()
