"""Scoped observation contracts; no network access and no desktop input."""
import json
import inspect
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tavern_agent import Endpoint
from tavernsite.live import request_move, request_image, RetryableVisionError
from tavernsite.vision_prompt import FAST_INSTRUCTIONS, INSTRUCTIONS
from tavernsite.runner import Runner, recruit_deadline_due, recruit_request_budget

if "scope" not in inspect.signature(request_move).parameters:
    print(json.dumps({"test_kind": "offline scoped observation; not live gameplay",
                      "hand_observation_supported": False,
                      "reason": "request_move has no short hand-observation route"}, indent=2))
    raise SystemExit(1)

endpoint = Endpoint.make("https://offline.invalid/v1", "fixture", "offline-test-key", 2400)
base_state = {"gold": 3, "board": [], "hand": ["BG37_001"], "board_count": 0,
              "hand_count": 1, "seconds": 30, "turn": 3, "tier": 2}
play = {"kind": "play", "name": "BG37_001", "cost": 0, "from_slot": 0,
        "point": [515, 884], "destination": [500, 550], "card_kind": "minion", "available": True}
buy = {"kind": "buy", "name": "BG37_001", "cost": 3, "from_slot": 0,
       "point": [420, 330], "destination": [500, 900], "card_kind": "minion", "available": True}
end = {"kind": "end", "cost": 0, "point": [800, 480], "available": True}
refresh = {"kind": "refresh", "cost": 1, "point": [580, 180], "available": True}
power = {"kind": "power", "name": "fixture", "cost": 0,
         "point": [580, 760], "card_kind": "hero_power", "available": True}
paid_spell = {"kind": "spell", "name": "fixture", "cost": 1,
              "point": [500, 880], "destination": [500, 550], "available": True}
payload = {"phase": "recruit", "action": "wait", "recruit": base_state,
           "options": [play, buy, end, refresh, power, paid_spell]}
wire = {"choices": [{"message": {"content": json.dumps(payload)}}],
        "usage": {"prompt_tokens": 90, "completion_tokens": 60}}
history = ["old-action-0", "old-action-1", "new-purchase"]
captured = []

def response(ep, image, instructions, context, **kwargs):
    captured.append((instructions, context, kwargs))
    return wire

with patch("tavernsite.live.request_image", side_effect=response):
    move, tokens = request_move(endpoint, b"current-frame", "win", history, False,
                               "opponent-history-marker", "old-odds-marker", "long-plan-marker",
                               "verify new hand", "old-card-rules-marker", "hand")
assert [option.kind for option in move.options] == ["play"]
assert move.action == "wait" and move.follow_up is None and move.advice is None
assert move.options[0].point == (515, 884), "fresh hand position must survive parsing"
assert tokens == (90, 60)
short_system, short_context, short_request = captured[-1]
assert short_request["timeout_seconds"] == 25
assert len(short_system) < len(INSTRUCTIONS) / 2
for marker in ("opponent-history-marker", "old-odds-marker", "long-plan-marker", "old-card-rules-marker", "old-action-0"):
    assert marker not in short_context, (marker, short_context)
assert "new-purchase" in short_context

with patch("tavernsite.live.request_image", side_effect=response):
    fast, _ = request_move(endpoint, b"current-frame", "win", history, True,
                           "opponent-history-marker", "old-odds-marker", "long-plan-marker",
                           "shop unread", "old-card-rules-marker", "fast", timeout_seconds=8)
assert fast.phase == "recruit" and any(option.kind == "buy" for option in fast.options)
fast_system, fast_context, fast_request = captured[-1]
assert fast_request["timeout_seconds"] == 8 and fast_request["output_tokens"] == 1200
assert len(fast_system) < len(INSTRUCTIONS) / 2
assert "opponent-history-marker" not in fast_context and "old-card-rules-marker" not in fast_context
assert "shop unread" in fast_context and "new-purchase" in fast_context

with patch("tavernsite.live.request_image", side_effect=response):
    full, _ = request_move(endpoint, b"current-frame", "win", history, False,
                           "opponent-history-marker", "old-odds-marker", "long-plan-marker",
                           "verify", "old-card-rules-marker", "full")
assert any(option.kind == "buy" for option in full.options), "normal observation still allows buying"
assert "opponent-history-marker" in captured[-1][1]

# Clip model waiting to the observed turn deadline, reserving time for the
# fresh-frame, coordinate-guarded emergency end-turn attempt.
assert recruit_request_budget(None, 5.0) == 25.0
assert recruit_request_budget(15.0, 5.0) == 7.0
assert recruit_request_budget(5.0, 3.0) == 0.0
assert recruit_deadline_due(5.0, 2.0)
assert not recruit_deadline_due(10.0, 5.1)
timeouts = []
class TimedOutOpen:
    def open(self, request, timeout):
        timeouts.append(timeout)
        request_bodies.append(json.loads(request.data.decode("utf-8")))
        raise TimeoutError()
request_bodies = []
with patch("tavernsite.live.build_opener", return_value=TimedOutOpen()):
    try:
        request_image(endpoint, "data:image/jpeg;base64,fixture", "test", "test",
                      timeout_seconds=1.1, output_tokens=1200)
    except RetryableVisionError as error:
        assert error.elapsed_seconds is not None
    else:
        raise AssertionError("turn-budget timeout was not surfaced")
assert len(timeouts) == 1 and 0 < timeouts[0] <= 1.100001, timeouts
assert request_bodies[0]["max_tokens"] == 1200, request_bodies

class EndControlClient:
    def __init__(self, result=True): self.result=result; self.sent=[]
    def capture(self): return (123, (0, 0, 1000, 800)), object(), b"fresh-frame"
    def act(self, identity, frame, move):
        self.sent.append((identity, move))
        return self.result
agent = object.__new__(Runner)
agent.live_enabled = True
agent.revision = 9
agent.live_focus_lost = False
end_control = EndControlClient()
assert agent.send_deadline_end(end_control, 9) is True
assert len(end_control.sent) == 1
_, end_move = end_control.sent[0]
assert end_move.phase == "unknown" and end_move.action == "click"
assert end_move.gameplay_kind == "end" and end_move.point == (779, 460)
blocked_control = EndControlClient(False)
assert agent.send_deadline_end(blocked_control, 9) is False
assert len(blocked_control.sent) == 1

# A short observation cannot execute a top-level click, even if the model adds one.
for phase, extras in (("recruit", {}), ("choose", {"choice": "hero"})):
    dangerous = {**payload, "phase": phase, "action": "click", "point": [500, 400], **extras}
    reply = {"choices": [{"message": {"content": json.dumps(dangerous)}}]}
    with patch("tavernsite.live.request_image", return_value=reply):
        guarded, _ = request_move(endpoint, b"frame", "win", [], False, scope="hand")
    assert guarded.action == "wait" and guarded.point is None

with patch("tavernsite.live.request_image", return_value={"choices": [{"message": {"content": '{"phase":'}}]}):
    try:
        request_move(endpoint, b"frame", "win", [], False, scope="hand")
    except RetryableVisionError:
        pass
    else:
        raise AssertionError("truncated action JSON must not be executed")

print(json.dumps({"test_kind": "offline scoped observation; not a live relay speed benchmark",
                  "hand_system_characters": len(short_system), "full_system_characters": len(INSTRUCTIONS),
                  "fast_system_characters": len(fast_system), "fast_reply_token_cap": 1200,
                  "hand_context_characters": len(short_context),
                  "blocked_from_short_observation": ["buy", "sell", "refresh", "end", "power", "paid spell"],
                  "fresh_hand_coordinates": True, "partial_json_rejected": True,
                  "turn_budget_clips_request": True,
                  "initial_and_recruit_observation_uses_compact_contract": True,
                  "deadline_guard_one_fresh_end_attempt": len(end_control.sent) == 1,
                  "top_level_click_blocked": True}, ensure_ascii=False, indent=2))
