"""Turn-deadline invariants; deterministic, no game input and no relay call."""
import inspect
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tavern_agent import Endpoint
from tavernsite.live import RetryableVisionError, request_image
from tavernsite import runner as runner_module
from tavernsite.live import Move

failures = []
try:
    recruit_request_budget = runner_module.recruit_request_budget
    recruit_deadline_due = runner_module.recruit_deadline_due
    deadline_probe_should_pause = runner_module.deadline_probe_should_pause
    assert recruit_request_budget(None, 5.0) == 25.0
    assert recruit_request_budget(15.0, 5.0) == 7.0  # 10 seconds remain; keep 3.
    assert recruit_request_budget(5.0, 3.0) == 0.0
    assert recruit_deadline_due(5.0, 2.0)
    assert not recruit_deadline_due(10.0, 5.1)
    assert deadline_probe_should_pause("recruit", True, 1, 1)
    assert deadline_probe_should_pause("unknown", True, 1, 1)
    assert not deadline_probe_should_pause("combat", True, 1, 1)
    assert not deadline_probe_should_pause("recruit", False, 1, 1)
except (AssertionError, AttributeError, NameError):
    failures.append("request_budget_and_deadline_predicate")

timeouts = []
class TimeoutFixture:
    def open(self, request, timeout):
        timeouts.append(timeout)
        raise TimeoutError()

endpoint = Endpoint.make("https://offline.invalid/v1", "fixture", "[redacted]", 2400)
try:
    with patch("tavernsite.live.build_opener", return_value=TimeoutFixture()):
        request_image(endpoint, "data:image/jpeg;base64,fixture", "test", "test", timeout_seconds=1.1)
except RetryableVisionError as error:
    if error.category not in ("timeout", "turn_deadline"):
        failures.append("wrong_timeout_category")
except TypeError:
    failures.append("request_timeout_argument_missing")
else:
    failures.append("bounded_request_did_not_timeout")
if len(timeouts) != 1 or not timeouts or not (0 < timeouts[0] <= 1.100001):
    failures.append("network_timeout_exceeds_budget")

class EndControlFixture:
    def __init__(self, result=True): self.result=result; self.sent=[]
    def capture(self): return (123, (0, 0, 1000, 800)), object(), b"fresh"
    def act(self, identity, frame, move):
        self.sent.append(move)
        return self.result

try:
    runner = object.__new__(runner_module.Runner)
    runner.live_enabled=True; runner.revision=7; runner.live_focus_lost=False
    fixture=EndControlFixture()
    assert runner.send_deadline_end(fixture, 7) is True
    assert len(fixture.sent)==1
    move=fixture.sent[0]
    assert move.phase=="unknown" and move.action=="click" and move.gameplay_kind=="end"
    assert move.point==(779,460)
    denied=EndControlFixture(False)
    assert runner.send_deadline_end(denied,7) is False and len(denied.sent)==1
except (AssertionError, AttributeError, NameError):
    failures.append("fresh_frame_deadline_end_guard_missing")

if failures:
    print(json.dumps({"test_kind":"deadline-guard contract","passed":False,"failures":failures,
                      "captured_network_timeouts":timeouts},ensure_ascii=False,indent=2))
    raise SystemExit(1)

print(json.dumps({"test_kind":"offline deadline contract; not a live no-missed-turn benchmark",
                  "request_clipped_to_remaining_time":True,
                  "reserved_end_turn_margin_seconds":3,
                  "one_fresh_frame_end_attempt":True,
                  "failed_focus_or_coordinate_check_stops_attempt":True,
                  "captured_network_timeouts":timeouts},ensure_ascii=False,indent=2))
