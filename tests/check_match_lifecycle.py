"""Drive the real Runner loop using offline observations and a recording input sink.

This is a lifecycle regression, not a live match or an evaluation of playing strength.
"""
import json
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tavern_agent import Endpoint
from tavernsite.live import Move, parse_move, RetryableVisionError
from tavernsite.recruit import RecruitStrategy
from tavernsite.runner import Runner
from tavernsite.windows_game import GameNotForeground
from tavernsite.match_audit import MatchAudit


def unit(name):
    return {"name": name, "card_kind": "minion", "atk": 3, "hp": 3, "tier": 1}


class FastCondition:
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def wait_for(self, predicate, timeout=None): return predicate()
    def notify(self): pass


class ReplayClock:
    def __init__(self): self.value = 100.0
    def __call__(self): return self.value


class ObservedMatch:
    def __init__(self, clock):
        self.clock = clock
        self.turn = 1
        self.board = []
        self.hand = []
        self.gold = 3
        self.stage = "home"
        self.skill_available = False
        self.sent = []
        self.bad_buy = False
        self.bad_play = False
        self.no_effect_pending = False
        self.no_effect_retried = 0
        self.focus_event = False
        self.network_event = False
        self.stale_event = False
        self.reads = 0
        self.last_rejection = ""
        self.request_scopes = []
        self.failed_hand_probe = False
        self.empty_hand_probe = False

    def capture(self):
        self.reads += 1
        assert self.reads < 120, "loop stalled before result"
        if self.turn == 2 and self.stage == "play" and not self.focus_event:
            self.focus_event = True
            raise GameNotForeground("offline focus-loss event")
        return (123, (0, 0, 1600, 900)), object(), b"offline-image"

    def check_drag_transition(self, identity, before, move):
        if self.no_effect_pending:
            self.no_effect_pending = False
            self.no_effect_retried += 1
            return "unchanged", object()
        return "changed", object()

    def observe(self, *args, **kwargs):
        scope = args[-2] if len(args) >= 2 and args[-2] in ("hand", "full", "fast", "phase") else "full"
        self.request_scopes.append(scope)
        if not self.network_event:
            self.network_event = True
            raise RetryableVisionError("offline transient API failure", category="timeout",
                                       stage="response_headers", elapsed_seconds=25.0)
        if self.stage == "combat":
            self.stage = "next"
            return Move("combat", "wait", None, None, "自动战斗"), (0, 0)
        if scope == "hand" and not self.failed_hand_probe:
            self.failed_hand_probe = True
            raise RetryableVisionError("offline short observation malformed JSON",
                                       category="invalid_action_json", stage="action_parse", elapsed_seconds=.1)
        if scope == "hand" and not self.empty_hand_probe:
            self.empty_hand_probe = True
            return Move("recruit", "wait", None, None, "手牌候选未读清",
                        recruit_state={"board_count": len(self.board), "hand_count": len(self.hand)}), (0, 0)
        if self.stage == "home":
            return Move("home", "click", (500, 400), None, "进入模式"), (0, 0)
        if self.stage == "lobby":
            return Move("lobby", "click", (770, 780), None, "自动开局"), (0, 0)
        if self.stage == "queue":
            self.stage = "hero"
            return Move("queue", "wait", None, None, "匹配中"), (0, 0)
        if self.stage in ("hero", "confirm"):
            return Move("choose", "click", (500, 400), None, "免费选择",
                        choice="hero" if self.stage == "hero" else "confirm"), (0, 0)
        if self.stage == "next":
            if self.turn == 4:
                self.stage = "result"
            else:
                self.turn += 1
                self.gold = 3
                self.stage = "buy"
        if self.stage == "result":
            return Move("result", "done", None, None, "结算", placement=4, rating=5000), (0, 0)

        state = {"turn": None if self.stage == "play" else self.turn,
                 "tier": 1, "gold": self.gold, "effective_health": 30, "seconds": 50,
                 "board": deepcopy(self.board), "hand": deepcopy(self.hand),
                 "shop": [unit(f"Replay{self.turn}")], "board_count": len(self.board),
                 "hand_count": len(self.hand), "frozen": False,
                 "hero_power": {"name": "ReplayGold", "available": self.skill_available,
                                "uses_remaining": int(self.skill_available), "cost": 0}}
        if self.stage == "buy" and not self.stale_event:
            self.stale_event = True
            state["seconds"] = 1
            self.clock.value += 2  # Reply arrives after the captured recruit deadline.
        end = {"kind": "end", "cost": 0, "point": [800, 480], "available": True}
        if self.stage == "buy":
            action = {**unit(f"Replay{self.turn}"), "kind": "buy", "cost": 3,
                      "point": [450, 360], "destination": [500, 900], "from_slot": 0,
                      "available": True}
        elif self.stage == "play":
            action = {**self.hand[0], "kind": "play", "cost": 0,
                      "point": [500, 880], "destination": [500, 550], "from_slot": 0,
                      "available": True}
        elif self.stage == "power":
            action = {"kind": "power", "name": "ReplayGold", "cost": 0,
                      "point": [570, 800], "card_kind": "hero_power",
                      "text": "Gain 2 Gold.", "available": True}
        else:
            action = end
        data = {"phase": "recruit", "action": "wait", "recruit": state,
                "options": [action, end] if action != end else [end]}
        if scope == "hand":
            data["options"] = [item for item in data["options"]
                               if item["kind"] in ("play", "spell", "magnetize", "choice")]
        return parse_move(json.dumps(data), False), (0, 0)

    def act(self, identity, frame, move):
        self.last_rejection = ""
        if move.phase == "unknown" and move.gameplay_kind == "end":
            self.stage = "combat"
            self.sent.append("deadline_end")
            return True
        if self.stage == "home":
            self.stage = "lobby"
            return True
        if self.stage == "lobby":
            self.stage = "queue"
            return True
        if self.stage == "hero":
            self.stage = "confirm"
            return True
        if self.stage == "confirm":
            self.stage = "buy"
            return True
        kind = move.gameplay_kind
        if self.stage == "buy" and not self.bad_buy:
            self.bad_buy = True
            self.last_rejection = "offline changed-target rejection"
            return False
        if self.stage == "play" and not self.bad_play:
            self.bad_play = True
            self.sent.append("play_not_applied")
            self.no_effect_pending = True
            return True
        if self.stage == "buy" and not getattr(self, "silent_buy_used", False):
            self.silent_buy_used = True
            self.no_effect_pending = True
            self.sent.append("buy_input_no_effect")
            return True
        if self.stage == "buy":
            assert kind == "buy" and move.action == "drag" and move.destination == (500, 900)
            self.hand.append(unit(f"Replay{self.turn}"))
            self.gold -= 3
            self.stage = "play"
        elif self.stage == "play":
            assert kind == "play" and move.action == "drag"
            self.board.append(self.hand.pop(0))
            self.skill_available = True
            self.stage = "power"
        elif self.stage == "power":
            assert kind == "power"
            self.skill_available = False
            self.gold += 2
            self.stage = "end"
        elif self.stage == "end":
            assert kind == "end" and not self.hand, "ended with unplayed bought card"
            self.stage = "combat"
        else:
            raise AssertionError(f"unexpected input in {self.stage}: {kind}")
        self.sent.append(kind)
        return True


class ReplayPowerLog:
    """Minimal local entity-log fixture for no-model action confirmation."""
    def __init__(self, game):
        self.game = game
        self.entities = {}
        self.caught_up = True
    def poll(self): return None
    def visible_board(self, ids): return None
    def visible_zone(self, ids, zone): return None
    def action_snapshot(self):
        return {"stage": self.game.stage, "hand": tuple(self.game.hand),
                "board": tuple(self.game.board)}
    def confirm_transition(self, before, kind, card_id=None, slot=None, source_entity=None):
        if kind == "buy":
            return before["stage"] == "buy" and self.game.stage == "play"
        if kind == "play":
            return before["stage"] == "play" and self.game.stage == "power"
        return False


with tempfile.TemporaryDirectory(prefix="agent-lifecycle-") as folder:
    runner = Runner(save_path=Path(folder) / "session.json", live_only=True)
    runner.cv = FastCondition()
    runner.limit = 160
    runner.endpoint = Endpoint.make("https://offline.invalid/v1", "fixture", "offline-test-key", 2400)
    runner.live_enabled = True
    runner.match_audit = MatchAudit(folder)
    clock = ReplayClock()
    observed = ObservedMatch(clock)
    powerlog = ReplayPowerLog(observed)
    planner = RecruitStrategy()
    with patch("tavernsite.runner.request_move", side_effect=observed.observe), \
         patch("tavernsite.runner.project_effects", return_value={}), \
         patch("tavernsite.runner.plan_turn", return_value={}), \
         patch("tavernsite.runner.monotonic", side_effect=clock), \
         patch("tavernsite.runner.compare_roster_changes", return_value={}):
        runner.play_live(observed, planner, powerlog, clock() + 300)
    assert not runner.live_enabled and observed.stage == "result"
    assert len(observed.board) == 3 and not observed.hand
    assert all(observed.sent.count(kind) == 3 for kind in ("buy", "play", "power", "end")), observed.sent
    assert observed.sent.count("deadline_end") == 1, observed.sent
    assert planner.pending_purchase is None and not planner.purchase_backlog
    audit = json.loads((Path(folder) / "match-audit.json").read_text(encoding="utf-8"))
    assert audit["completed"] and audit["confirmed"] >= 12, audit
    assert audit["rejected"] == 1 and audit["unresolved"] == 0, audit
    assert audit["expired"] == 1 and observed.focus_event and observed.network_event, audit
    assert observed.no_effect_retried == 2, observed.sent
    assert sum(event["outcome"] == "input_retry_sent" for event in audit["events"]) == 2, audit
    api_failures = [event for event in audit["events"] if event["outcome"] == "api_failure"]
    assert len(api_failures) == 2, api_failures
    assert api_failures[0]["action"] == "timeout"
    assert api_failures[0]["result"]["stage"] == "response_headers"
    assert api_failures[0]["timing"]["elapsed_seconds"] == 25.0
    assert api_failures[1]["action"] == "invalid_action_json"
    assert api_failures[1]["result"]["scope"] == "hand"
    assert observed.failed_hand_probe and observed.empty_hand_probe
    assert observed.request_scopes.count("hand") >= 3
    assert observed.request_scopes.count("phase") >= 1
    assert any(a == "hand" and b == "fast" for a, b in
               zip(observed.request_scopes, observed.request_scopes[1:])), observed.request_scopes
    deadline_events = [event for event in audit["events"] if event["outcome"] == "deadline_end_sent"]
    assert len(deadline_events) == 1, audit
    assert not any(event.get("action") in ("buy", "play", "power") and
                   event["sequence"] > deadline_events[0]["sequence"] and event["turn"] == 1
                   for event in audit["events"]), audit
    runner.combat_engine.close()
    print(json.dumps({"test_kind":"offline real-Runner lifecycle replay; not a live match",
                      "turns":3, "deadline_expired_turns_skipped":1,
                      "bought":3, "played":3, "hero_skills":3,
                      "result_observed":audit["completed"], "confirmed":audit["confirmed"],
                      "rejected_input_recovered":observed.bad_buy,
                      "unsuccessful_drag_recovered":observed.bad_play,
                      "focus_loss_recovered":observed.focus_event,
                      "expired_response_reobserved":audit["expired"] == 1,
                      "unchanged_buy_and_play_drag_retried_once":observed.no_effect_retried == 2,
                      "buy_play_log_confirmed_without_second_vote":audit["confirmed"] >= 12,
                      "deadline_fallback_once_then_no_paid_actions":len(deadline_events)==1,
                      "hand_request_count":observed.request_scopes.count("hand"),
                      "hand_error_and_empty_result_fall_back_to_full":True,
                      "transient_request_error_recovered":observed.network_event,
                      "api_failure_stage_persisted":"response_headers",
                      "api_failure_elapsed_persisted":25.0}, indent=2))
