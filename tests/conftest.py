import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from voiceagent.accounts import get_account
from voiceagent.agent import CollectionsAgent
from voiceagent.brain import SimulateBrain
from voiceagent.storage import Storage
from voiceagent.tools import ToolRegistry


@pytest.fixture
def storage(tmp_path):
    s = Storage(tmp_path / "calls.db")
    yield s
    s.close()


def make_agent(storage, *, account_id="ACC-1001", call_id="test-call",
               use_templates=True, faults=None, tool_faults=None,
               call_date="2026-12-28", turn_delays_ms=None, language="en",
               clock=None):
    storage.start_call(call_id, "unit-test", "local", account_id, 0.0)
    acc = get_account(account_id)
    tools = ToolRegistry(storage, faults=tool_faults or {})
    agent = CollectionsAgent(
        call_id=call_id,
        account=acc,
        storage=storage,
        brain=SimulateBrain(turn_delays_ms=turn_delays_ms or {}),
        tools=tools,
        call_date=call_date,
        use_templates=use_templates,
        faults=faults or {},
        clock=clock or time.time,
        language=language,
    )
    return agent, acc
