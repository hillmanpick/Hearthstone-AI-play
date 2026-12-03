"""Reproduce missing-name shop bodies and misleading inspect-only decisions."""
import json
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tavernsite.live import parse_move, recruit_options, request_image, RetryableVisionError, move_for_option
from tavernsite.api_protocols import request_body
from tavernsite.recruit import RecruitStrategy, Option
from tavernsite.game_state import enrich_state
from tavernsite import windows_game
from tavernsite.windows_game import WindowsGame
from tavern_agent import Endpoint

shop = [{"name": None, "card_kind": "minion", "atk": attack, "hp": hp, "tier": 1}
        for attack, hp in ((2, 2), (2, 1), (2, 3))]
state = {"turn": 1, "tier": 1, "gold": 3, "effective_health": 49, "seconds": 11, "frozen": False,
         "board": [], "hand": [], "board_count": 0, "hand_count": 0, "shop": shop}
options = [{"kind": "inspect", "name": None, "cost": 0, "point": [543, 245]}]
for slot, card in enumerate(shop):
    options.append({**card, "kind": "buy", "cost": 3, "from_slot": slot,
                    "point": [400 + slot * 70, 245], "destination": [500, 690], "available": True})
reply = {"phase": "recruit", "action": "wait", "recruit": state, "options": options}
move = parse_move(json.dumps(reply), False)
assert len(move.options) == 4
assert len({option.name for option in move.options if option.kind == "buy"}) == 3
planner = RecruitStrategy()
selected, why = planner.decide(enrich_state(state), move.options)
assert selected.kind == "buy" and selected.from_slot == 2 and selected.anonymous, (selected, why)
assert selected.point == (540, 245)
assert planner.decide({**enrich_state(state), "gold": 2}, move.options)[0].kind != "buy"
full_hand, _ = planner.decide({**enrich_state(state), "hand": ["BG37_001"] * 10, "hand_count": 10}, move.options)
assert full_hand is None or full_hand.kind != "buy"

# A full battlefield does not block buying into an available hand slot.
full_board = {**state, "gold": 10,
              "board": [{"name": None, "card_kind": "minion", "atk": 2, "hp": 2} for _ in range(7)],
              "board_count": 7, "hand": [], "hand_count": 0}
full_board_choice, _ = RecruitStrategy().decide(enrich_state(full_board), move.options)
assert full_board_choice is not None and full_board_choice.kind == "buy", full_board_choice

# Recover only an explicitly available observed body, never guess coordinates or cost.
observed_shop = [{**shop[2], "point": [540, 245], "destination": [500, 690], "cost": 3, "available": True}]
recovered = parse_move(json.dumps({**reply, "options": [], "recruit": {**state, "shop": observed_shop}}), False)
assert len(recovered.options) == 1 and recovered.options[0].kind == "buy"
assert RecruitStrategy().decide(enrich_state(recovered.recruit_state), recovered.options)[0].kind == "buy"
assert not parse_move(json.dumps({**reply, "options": [], "recruit": state}), False).options

# A repeated hover cannot monopolize an entire empty-board turn.
inspect = Option("inspect", (543, 245), None, "", 0)
planner = RecruitStrategy()
assert planner.decide(state, (inspect,))[0] == inspect
planner.sent(state, inspect)
assert planner.decide(state, (inspect,))[0] is None
assert "读牌预算" in planner.decide(state, (inspect,))[1]
assert planner.decide({**state, "turn": 2}, (inspect,))[0] == inspect

# Once the per-turn inspect budget is exhausted, keep the visible shop instead of idling.
freeze = Option("freeze", (630, 166), None, "", 0)
planner = RecruitStrategy()
assert planner.decide(state, (inspect, freeze))[0] == inspect
planner.sent(state, inspect)
assert planner.decide(state, (inspect, freeze))[0] == freeze
assert not recruit_options([{**options[1], "costs_health": True}], state)
assert not recruit_options([{**options[1], "hp": None}], state)

# Plain hand bodies remain playable after purchase even before the name is readable.
hand = {**state, "gold": 0, "shop": [], "hand": [shop[2]], "hand_count": 1}
play = {**shop[2], "kind": "play", "cost": 0, "from_slot": 0,
        "point": [550, 890], "destination": [510, 540], "available": True}
hand_move = parse_move(json.dumps({"phase": "recruit", "action": "wait", "recruit": hand, "options": [play]}), False)
assert RecruitStrategy().decide(enrich_state(hand), hand_move.options)[0].kind == "play"

# Buying is a commitment to get the purchased minion onto the board.
from tavernsite.live import OWN_HAND_TARGET
purchase_planner = RecruitStrategy()
buy_option = next(option for option in move.options if option.kind == "buy" and option.from_slot == 2)
purchase_planner.sent(state, buy_option)
held = {**state, "gold": 0, "board": [{"name": None, "card_kind": "minion", "atk": 3, "hp": 3}
                                        for _ in range(7)], "board_count": 7,
        "hand": [{"name": None, "card_kind": "minion", "atk": 2, "hp": 3}], "hand_count": 1}
sell_weakest = Option("sell", (400, 550), None, "slot0", 0, from_slot=0)
selected, _ = purchase_planner.decide(enrich_state(held), (sell_weakest,))
assert selected == sell_weakest, (selected, "full board should make room for the bought minion")
play_bought = Option("play", (500, 890), (500, 550), "未识别hand槽位1", 0,
                     from_slot=0, card_kind="minion", attack=2, health=3, available=True, anonymous=True)
after_sale = {**held, "board": held["board"][:-1], "board_count": 6}
selected, detail = purchase_planner.decide(enrich_state(after_sale), (play_bought,))
assert selected == play_bought and "刚购买" in detail, (selected, detail)
purchase_planner.sent(after_sale, play_bought)
assert purchase_planner.pending_purchase is not None
purchase_planner.confirmed({**after_sale, "board": [*after_sale["board"],
    {"name": None, "card_kind": "minion", "atk": 2, "hp": 3}], "board_count": 7}, play_bought)
assert purchase_planner.pending_purchase is None

# Targeted hero powers must be recognized, scored against an observed target,
# and represented as a two-click action instead of being silently rejected.
power_option = Option("power", (165, 180), (500, 550), "TEST_POWER", 1,
                      target_name="BG31_149", card_kind="hero_power", available=True,
                      text="Give a minion +2/+2.")
power_state = {"turn": 3, "tier": 2, "gold": 5, "effective_health": 32, "seconds": 38,
               "board": ["BG31_149"], "hand": [], "shop": [], "board_count": 1, "hand_count": 0,
               "hero_power": {"name": "TEST_POWER", "text": "Give a minion +2/+2.", "cost": 1,
                              "available": True}}
power_planner = RecruitStrategy()
selected, detail = power_planner.decide(enrich_state(power_state), (power_option,))
assert selected == power_option and "技能时机" in detail, (selected, detail)
parsed_power = parse_move(json.dumps({"phase": "recruit", "action": "wait", "recruit": power_state,
    "options": [{"kind": "power", "name": "TEST_POWER", "cost": 1, "point": [165, 180],
                 "destination": [500, 550], "target_name": "BG31_149", "card_kind": "hero_power",
                 "text": "Give a minion +2/+2.", "available": True}]}), False)
assert parsed_power.options and parsed_power.options[0].destination == (500, 550)
target_move = move_for_option(power_option, "test")
assert target_move.action == "targeted" and target_move.gameplay_kind == "power"

# Timeout diagnostics distinguish header wait from body read without exposing credentials.
endpoint = Endpoint.make("https://relay.example/v1", "fixture", "private-fixture-key", 2400)
assert request_body(endpoint, "instructions", "context", "image", reasoning_effort="low")["reasoning_effort"] == "low"
from dataclasses import replace
responses_endpoint = replace(endpoint, protocol="responses")
assert request_body(responses_endpoint, "instructions", "context", "image",
                    reasoning_effort="low")["reasoning"] == {"effort": "low"}
class SlowHeaders:
    def open(self, request, timeout):
        assert timeout == 25
        assert json.loads(request.data)["max_tokens"] == 1400
        raise TimeoutError()
class SlowBody:
    def open(self, request, timeout):
        assert timeout == 25
        assert json.loads(request.data)["max_tokens"] == 1400
        return self
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size): raise TimeoutError()
for opener, stage in ((SlowHeaders(), "响应头"), (SlowBody(), "响应体")):
    with patch("tavernsite.live.build_opener", return_value=opener):
        try:
            request_image(endpoint, "data:image/jpeg;base64,fixture", "test", "test")
        except RetryableVisionError as error:
            assert stage in str(error) and "private-fixture-key" not in str(error)
        else:
            raise AssertionError("Timeout wasn't surfaced")

# Unsupported low-reasoning hints are retried once without the hint, then cached.
from io import BytesIO
from urllib.error import HTTPError
from tavernsite import live as live_module
class LowReasoningUnsupported:
    def __init__(self): self.requests=[]
    def open(self, request, timeout):
        body=json.loads(request.data)
        self.requests.append(body)
        if "reasoning_effort" in body:
            raise HTTPError(request.full_url, 400, "unsupported", {},
                            BytesIO(b'{"error":"unsupported parameter reasoning_effort"}'))
        response={"choices":[{"message":{"content":"blue"},"finish_reason":"stop"}]}
        return FixtureResponse(json.dumps(response).encode())
class FixtureResponse:
    def __init__(self, data): self.data=data
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size): return self.data
unsupported=LowReasoningUnsupported()
support_key=(endpoint.url,endpoint.model,endpoint.protocol)
live_module._LOW_REASONING_SUPPORT.pop(support_key,None)
with patch("tavernsite.live.build_opener", return_value=unsupported):
    request_image(endpoint, "data:image/jpeg;base64,fixture", "instructions", "context")
    request_image(endpoint, "data:image/jpeg;base64,fixture", "instructions", "context")
assert len(unsupported.requests)==3
assert "reasoning_effort" in unsupported.requests[0]
assert "reasoning_effort" not in unsupported.requests[1] and "reasoning_effort" not in unsupported.requests[2]

# Hover is non-clicking input: animation changes must not reject it, occlusion still must.
from types import SimpleNamespace
from unittest.mock import MagicMock
game = WindowsGame()
identity = (123, (0, 0, 1000, 800))
game.frame = lambda target: object()
user32 = MagicMock()
user32.WindowFromPoint.return_value = 123
user32.GetAncestor.return_value = 123
hover = SimpleNamespace(action="hover", phase="recruit", point=(540, 245), destination=None)
with patch.object(windows_game, "user32", user32), patch.object(windows_game, "hearthstone_foreground", return_value=identity), \
     patch.object(windows_game, "action_target_changed", side_effect=AssertionError("Hover must not validate stale card pixels")), \
     patch.object(windows_game.time, "sleep"):
    assert game.act(identity, object(), hover)
    user32.mouse_event.assert_not_called()
    user32.GetAncestor.return_value = 999
    assert not game.act(identity, object(), hover)
    assert "遮挡" in game.last_rejection

targeted = SimpleNamespace(action="targeted", phase="recruit", point=(165, 180),
                           destination=(500, 550), gameplay_kind="power")
user32.GetAncestor.return_value = 123
with patch.object(windows_game, "user32", user32), patch.object(windows_game, "hearthstone_foreground", return_value=identity), \
     patch.object(windows_game, "action_target_changed", return_value=False), \
     patch.object(windows_game, "move_mouse") as move, patch.object(windows_game, "send_mouse") as click, \
     patch.object(windows_game.time, "sleep"):
    assert game.act(identity, object(), targeted)
    assert move.call_count == 2 and click.call_count == 4
print("Passed: null-name buys at observed screen positions, opening tempo, slot-based recovery, hand play, inspect budget, capacity/cost checks, and timeout stages.")
