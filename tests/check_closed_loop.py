"""Behavioral scenarios for observation, bounded planning, and model advice checks."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tavernsite.recruit import Option, RecruitStrategy, observed_card
from tavernsite.observation import ActionVerifier
from tavernsite.turn_plan import plan_turn, mission_event
from tavernsite.game_state import StateMemory, enrich_state
from tavernsite.tactics import admissible, rules_context
from tavernsite.live import parse_move
from tavernsite.mechanics import keyword_context
from tavernsite.power_log import PowerLog


def unit(name, attack=3, health=3, **extra):
    return {"name": name, "card_kind": "minion", "atk": attack, "hp": health, **extra}


buy = Option("buy", (520, 330), (500, 690), "BG37_001", 3)
state = {"turn": 5, "tier": 2, "effective_health": 30, "gold": 3,
         "board": [], "hand": [], "shop": ["BG37_001"]}
verify = ActionVerifier()
verify.sent(state, buy)
assert verify.observe("recruit", {**state, "gold": 0, "shop": [], "hand": ["BG37_001"]}).outcome == "confirmed"
assert verify.confirmed == 1
verify.sent(state, buy)
assert verify.observe("recruit", state).outcome == "unresolved"
assert verify.pending is None and verify.unresolved == 1
verify.sent(state, buy)
assert verify.observe("combat", {}).outcome == "unresolved"
assert verify.confirmed == 1
# A matched local entity-zone transition resolves the pending input immediately,
# without calling the vision model again just to vote on the same effect.
verify.sent(state, buy)
assert verify.confirmed_from_local_log(buy).outcome == "confirmed"
assert verify.pending is None and verify.confirmed == 2
verify.sent(state, buy)
wrong_action = Option("buy", (520, 330), (500, 690), "BG37_005", 3)
assert verify.confirmed_from_local_log(wrong_action).outcome == "none"
assert verify.pending is not None
verify.pending = None
play = Option("play", (550, 890), (510, 540), "BG37_001", 0)
verify.sent({**state, "hand": ["BG37_001"]}, play)
assert verify.observe("recruit", {**state, "hand": [], "board": ["BG37_001"]}).outcome == "confirmed"
freeze = Option("freeze", (610, 240), None, "", 0)
verify.sent({**state, "frozen": False}, freeze)
assert verify.observe("recruit", {**state, "frozen": True}).outcome == "confirmed"
position = Option("position", (460, 570), (560, 570), "BG37_001", 0, 0, 1)
ordered = {**state, "board": [unit("BG37_001"), unit("BG37_005")]}
verify.sent(ordered, position)
assert verify.observe("recruit", {**ordered, "board": list(reversed(ordered["board"]))}).outcome == "confirmed"

# Mission counters are per instance, observed, and rewards are valued only once.
mission = observed_card(unit("BG37_001", mission_remaining=1, entity_id=123))
node = {"board": [mission]}
mission_event(node, "buy")
assert node["board"][0]["mission_remaining"] == 0 and node["reward_value"] == 12
mission_event(node, "buy")
assert node["reward_value"] == 12
unknown = {"board": [observed_card(unit("BG37_001"))]}
mission_event(unknown, "buy")
assert "reward_value" not in unknown

# Search compares multiple actions; confirmed moves alone update the actual game.
active = Option("activate", (460, 570), None, "BG36_354", 2, available=True)
recruit = {**state, "gold": 4, "board": [unit("BG36_354", 3, 4)], "shop": [unit("BG37_001", 4, 4)]}
routes = plan_turn(recruit, (buy, active))
assert len(routes[active].steps) >= 2 and routes[active].steps[0].startswith("activate")
assert RecruitStrategy().decide(recruit, (buy, active), turn_plans=routes)[0] == active
weak = [unit(f"测试旧随从{i}", 1, 1) for i in range(7)]
replace = {**state, "gold": 0, "board": weak, "hand": [unit("测试强随从", 20, 20)], "shop": []}
sell = Option("sell", (460, 570), (500, 200), "测试旧随从0", 0, 0,
              card_kind="minion", attack=1, health=1, available=True)
routes = plan_turn(replace, (sell,))
assert routes[sell].gain > 8 and len(routes[sell].steps) >= 2
assert RecruitStrategy().decide(replace, (sell,), turn_plans=routes)[0] == sell
protected = {**replace, "board": [unit("测试旧随从0", 1, 1, text="Your Battlecries trigger twice."), *weak[1:]]}
assert not plan_turn(protected, (sell,))
assert not plan_turn({**recruit, "shop": None}, (active,))

# Blood Gem buffs use observed game-wide stats, never a guessed +1/+1.
gem = Option("spell", (550, 890), (510, 540), "BG20_GEM", 0, target_name="BG37_037")
gems = {**state, "board": [unit("BG37_037", 4, 4, mission_remaining=1)], "hand": ["BG20_GEM"],
        "shop": [], "gem_stats": {"atk": 3, "hp": 4}}
assert plan_turn(gems, (gem,))[gem].gain > 0
assert not plan_turn({**gems, "gem_stats": None}, (gem,))

# Advice must address a current option; it cannot invent money, slots, or a profitable sale.
reply = {"phase": "recruit", "action": "wait", "recruit": state,
         "options": [{"kind": "buy", "name": "BG37_001", "cost": 3, "point": [520, 330], "destination": [500, 690]}],
         "tactics": {"first": 0, "reason": "购买后补场", "alternative": "刷新不提供当前战力", "sequence": ["买入", "打出"]}}
parsed = parse_move(json.dumps(reply), False)
assert parsed.advice.option_id == parsed.options[0].observation_id == 0
assert admissible(parsed.options[0], state, {})
assert not admissible(parsed.options[0], {**state, "gold": 2}, {})
assert not admissible(parsed.options[0], {**state, "hand": ["BG37_001"] * 10}, {})
reply["tactics"]["first"] = 999
assert parse_move(json.dumps(reply), False).advice is None
reply["tactics"]["first"] = True
assert parse_move(json.dumps(reply), False).advice is None

# The expanded observed state persists missing metadata as explicitly stale, never use counters.
memory = StateMemory()
memory.observe({**state, "hero_power": {"name": "测试技能", "uses_remaining": 1}, "counters": {"spell": 8}})
fresh = memory.observe({**state, "gold": 0})
assert "hero_power" in fresh["stale_fields"] and "counters" not in fresh
assert "stale_fields" in rules_context(fresh)
assert keyword_context()["rules"]["BACON_RESILIENT"]["text"] == "Takes half damage when attacked."
assert "one-time" in keyword_context()["rules"]["BACON_MISSION"]["text"]

# Log data binds only a uniquely matching visible board and subtracts damage from health.
log = PowerLog(Path(__file__).parent)
prefix = "D PowerTaskList.DebugPrintPower() - "
log.feed(prefix + "FULL_ENTITY - Creating ID=23 CardID=BG37_005")
for tag, value in (("CONTROLLER", "1"), ("ZONE", "PLAY"), ("ZONE_POSITION", "1"), ("CARDTYPE", "MINION"),
                   ("ATK", "5"), ("HEALTH", "9"), ("DAMAGE", "2"), ("BACON_RESILIENT", "1"), ("SCRIPT_DATA_NUM_1", "4")):
    log.feed(prefix + f"    tag={tag} value={value}")
board = enrich_state({"board": ["BG37_005"]}, log)["board"][0]
assert (board["atk"], board["hp"], board["entity_id"]) == (5, 7, 23)
assert board["log_counters"]["SCRIPT_DATA_NUM_1"] == "4" and "mission_remaining" not in board
assert log.visible_board(["BG37_001"]) is None

# The local Power.log may enrich an already-visible hand or shop card, but only
# when its full ordered zone has one exact controller match. It never invents a
# hidden option, accepts a partial list, or selects between identical owners.
def add_logged_minion(entity_id, card_id, controller, zone, position, attack, health):
    log.feed(prefix + f"FULL_ENTITY - Creating ID={entity_id} CardID={card_id}")
    for tag, value in (("CONTROLLER", str(controller)), ("ZONE", zone),
                       ("ZONE_POSITION", str(position)), ("CARDTYPE", "MINION"),
                       ("ATK", str(attack)), ("HEALTH", str(health))):
        log.feed(prefix + f"    tag={tag} value={value}")

add_logged_minion(24, "BG37_001", 1, "HAND", 1, 8, 9)
add_logged_minion(26, "BG37_005", 1, "SHOP", 1, 6, 7)
state_with_zones = enrich_state({"board": ["BG37_005"], "hand": ["BG37_001"],
                                 "shop": ["BG37_005"]}, log)
assert state_with_zones["hand"][0]["entity_id"] == 24
assert state_with_zones["shop"][0]["entity_id"] == 26
assert state_with_zones["observation_sources"]["matched_log_zones"] == ["board", "hand", "shop"]
assert log.visible_zone(["BG37_001", "BG37_005"], "HAND") is None
add_logged_minion(25, "BG37_001", 2, "HAND", 1, 8, 9)
assert log.visible_zone(["BG37_001"], "HAND") is None

# Real BG shops are often Bob-owned PLAY entities, not a synthetic SHOP zone.
# Match the screen's complete shop order first, then follow that exact entity
# through the purchase/controller transfer. Never confirm an unrelated enemy play.
real_shop = PowerLog(Path(__file__).parent)
real_shop.entities = {70: {"card": "BG37_005", "CONTROLLER": "15", "ZONE": "PLAY",
                          "ZONE_POSITION": "1", "CARDTYPE": "MINION", "ATK": "3", "HEALTH": "4"}}
rows = real_shop.visible_zone(["BG37_005"], "SHOP")
assert rows and rows[0]["controller"] == 15 and rows[0]["entity_id"] == 70
before_real = real_shop.action_snapshot()
real_shop.entities[70].update(ZONE="HAND", CONTROLLER="7")
assert real_shop.confirm_transition(before_real, "buy", "BG37_005", 0, source_entity=70)
assert not real_shop.confirm_transition(before_real, "buy", "BG37_005", 0)
assert not real_shop.confirm_transition(before_real, "buy", None, 0, source_entity=70)
before_reset = real_shop.action_snapshot()
real_shop.reset()
real_shop.entities[70] = {"card": "BG37_005", "CONTROLLER": "7", "ZONE": "PLAY",
                          "ZONE_POSITION": "1", "CARDTYPE": "MINION", "ATK": "3", "HEALTH": "4"}
assert not real_shop.confirm_transition(before_reset, "play", "BG37_005", 0, source_entity=70)
assert log.visible_zone(["BG37_001"], "DECK") is None
# Fast action confirmation polls entity-zone movement without waiting for a
# complete vision model reply; it rejects stale, ambiguous, or wrong-card moves.
transition = log.action_snapshot()
log.feed(prefix + "TAG_CHANGE Entity=26 tag=ZONE value=HAND")
assert log.confirm_transition(transition, "buy", "BG37_005", 0)
hand_transition = log.action_snapshot()
log.feed(prefix + "TAG_CHANGE Entity=26 tag=ZONE value=PLAY")
assert log.confirm_transition(hand_transition, "play", "BG37_005", 0)
assert not log.confirm_transition(hand_transition, "sell", "BG37_005", 0)
stale_transition = log.action_snapshot()
log.caught_up = False
assert not log.confirm_transition(stale_transition, "buy", "BG37_005", 0)
log.caught_up = False
assert log.visible_board(["BG37_005"]) is None and log.corroborated_cards(["BG37_005"]) == {}
assert log.visible_zone(["BG37_001"], "HAND") is None

# Non-minion effects and heroes must be included in the next model context.
from tavernsite.catalog import active_snapshot
trinket = next(card for card in active_snapshot()["cards"] if card["kind"] == "trinket_lesser")
context = json.loads(rules_context({"trinkets": [trinket["id"]]}))
assert context["trinkets"][0]["id"] == trinket["id"]
assert context["trinkets"][0]["text"] == (trinket["text_zh"] or trinket["text"])

# Magnetic plays remain legal on a full board, but require a friendly Mech target.
magnetic_card = next(card for card in active_snapshot()["cards"] if card["kind"] == "minion" and "magnetic" in card["text"].casefold() and not card.get("normal_id"))
mech = unit("测试机械", races=["MECHANICAL"])
magnetic = Option("magnetize", (550, 890), (510, 540), magnetic_card["id"], 0, 0, 0, target_name="测试机械", available=True)
magnetic_state = {**state, "board": [mech, *weak[1:]], "hand": [magnetic_card["id"]]}
assert RecruitStrategy().decide(magnetic_state, (magnetic,))[0] == magnetic
assert RecruitStrategy().decide({**magnetic_state, "board": weak}, (magnetic,))[0] is None

print("Passed: effect confirmation, unknown outcomes, full-board replacement, core protection, two-step theft, observed missions/Gems, advice validation, stale metadata, keyword definitions, and unique visible board/hand/shop log fusion with ambiguity/staleness rejection.")
