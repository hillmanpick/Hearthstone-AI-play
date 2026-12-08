"""Repeatable observation replay; sends no API requests and no desktop input."""
import importlib
import json
import sys
import traceback
from dataclasses import replace
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tavernsite.recruit import RecruitStrategy, Option
from tavernsite.game_state import enrich_state
from tavernsite.observation import ActionVerifier
from tavernsite.live import move_for_option

def unit(name, atk=3, hp=3):
    return {"name": name, "card_kind": "minion", "atk": atk, "hp": hp}

def state(**updates):
    return {"turn": 5, "tier": 3, "gold": 3, "effective_health": 30,
            "seconds": 35, "board": [], "hand": [], "shop": [unit("ReplayA")],
            "board_count": 0, "hand_count": 0, "frozen": False, **updates}

BUY = Option("buy", (450, 360), (500, 900), "ReplayA", 3, from_slot=0,
             card_kind="minion", attack=3, health=3, available=True)
PLAY = Option("play", (500, 880), (500, 550), "ReplayA", 0, from_slot=0,
              card_kind="minion", attack=3, health=3, available=True)
END = Option("end", (800, 480), None, "", 0, available=True)
ROLL = Option("refresh", (580, 180), None, "", 1, available=True)
results = []

def check(name, run):
    try:
        detail = run()
        results.append({"name": name, "passed": True, "observed": detail})
    except Exception as exc:
        results.append({"name": name, "passed": False,
                        "observed": f"{type(exc).__name__}: {exc}"})

def partial_play():
    p = RecruitStrategy(); p.sent(state(), BUY)
    s = enrich_state(state(turn=None, gold=0, hand=[unit("ReplayA")], hand_count=1))
    selected, why = p.decide(s, (PLAY, END))
    assert selected == PLAY, f"selected={getattr(selected, 'kind', None)}; {why}"
    return "play allowed using current hand/board despite unread turn"

def full_board_play():
    p = RecruitStrategy(); p.sent(state(), BUY)
    s = enrich_state(state(gold=0, board=[unit(f"Old{i}") for i in range(7)],
                          board_count=7, hand=[unit("ReplayA")], hand_count=1))
    selected, why = p.decide(s, (PLAY, END))
    assert selected != PLAY, f"illegal play selected on full battlefield: {why}"
    return "full battlefield never accepts ordinary play"

def no_forced_downgrade():
    p = RecruitStrategy(); p.sent(state(), BUY)
    s = enrich_state(state(gold=0, board=[unit(f"Old{i}", 4, 4) for i in range(7)],
                          board_count=7, hand=[unit("ReplayA")], hand_count=1))
    sell = Option("sell", (400, 550), (500, 160), "Old0", 0, from_slot=0,
                  card_kind="minion", attack=4, health=4, available=True)
    selected, why = p.decide(s, (sell, END))
    assert selected != sell, f"sold stronger body only because a purchase was pending: {why}"
    return "purchased reserve does not force a bad sale"

def no_age_erasure():
    p = RecruitStrategy(); p.sent(state(), BUY)
    s = enrich_state(state(gold=0, hand=[unit("Unread", 1, 2)], hand_count=1))
    for _ in range(5):
        p.decide(s, (END,))
    assert p.pending_purchase is not None, "pending purchase erased after unread observations"
    return "unconfirmed purchase remains recorded after five unread observations"

def exact_play_identity():
    p = RecruitStrategy(); p.sent(state(), BUY)
    s = enrich_state(state(gold=0, hand=[unit("Other", 3, 3), unit("ReplayA")], hand_count=2))
    wrong = replace(PLAY, name="Other", from_slot=0)
    correct = replace(PLAY, from_slot=1, point=(540, 880))
    selected, why = p.decide(s, (wrong, correct, END))
    assert selected == correct, f"wrong same-stat card selected: {getattr(selected,'name',None)}; {why}"
    return "exact card identity takes priority over equal attack/health"

def anonymous_play_effect():
    p = ActionVerifier()
    before = state(gold=0, board=[{}], board_count=1, hand=[{}], hand_count=1)
    p.sent(before, PLAY)
    after = state(gold=0, board=[{}, {}], board_count=2, hand=[], hand_count=0)
    verdict = p.observe("recruit", after)
    assert verdict.outcome == "confirmed", f"outcome={verdict.outcome}: {verdict.reason}"
    return "hand decrement and battlefield increment confirm unnamed play"

def gold_power_effect():
    p = ActionVerifier(); power = Option("power", (550, 800), None, "ReplayGold", 0,
                                        card_kind="hero_power", available=True, text="Gain 2 Gold.")
    before = state(gold=1, hero_power={"name":"ReplayGold", "available":True, "uses_remaining":1})
    p.sent(before, power)
    after = state(gold=3, hero_power={"name":"ReplayGold", "available":False, "uses_remaining":0})
    verdict = p.observe("recruit", after)
    assert verdict.outcome == "confirmed", f"outcome={verdict.outcome}: {verdict.reason}"
    return "gold-generating power confirms by resource and availability change"

def stale_power():
    p = RecruitStrategy()
    power = Option("power", (550, 800), None, "ReplayGold", 0,
                   card_kind="hero_power", available=True, text="Gain 2 Gold.")
    s = enrich_state(state(gold=0, hero_power={"name":"ReplayGold", "available":False, "uses_remaining":0}))
    selected, why = p.decide(s, (power, END))
    assert selected != power, "already-used hero power selected again"
    return "already-used power excluded despite stale option"

def remaining_coin_power():
    p = RecruitStrategy()
    power = Option("power", (550, 800), None, "ReplayBuff", 1,
                   card_kind="hero_power", available=True, text="Give your minions +1/+1.")
    s = enrich_state(state(gold=1, board=[unit("ReplayA")], board_count=1,
                         hero_power={"name":"ReplayBuff", "available":True, "cost":1}))
    selected, why = p.decide(s, (power, ROLL, END))
    assert selected == power, f"missed beneficial remaining-gold power: {getattr(selected,'kind',None)}"
    return "beneficial one-gold power beats spare refresh/end"

def bought_buffed_play():
    p = RecruitStrategy(); p.sent(state(), BUY)
    held = state(gold=0, hand=[unit("ReplayA")], hand_count=1)
    p.sent(held, PLAY)
    assert p.pending_purchase is not None, "send treated as confirmed"
    p.confirmed(state(gold=0, board=[unit("ReplayA", 7, 7)], board_count=1), PLAY)
    assert p.pending_purchase is None, "confirmed buffed body did not settle obligation"
    return "confirmed play settles even when battlecry changes stats"

def round_read_budget():
    p = RecruitStrategy()
    s = enrich_state(state(turn=None))
    hover = Option("inspect", (450, 360), None, "", 0, available=True)
    p.sent(s, hover)
    p.begin_recruit()
    selected, why = p.decide(s, (hover,))
    assert selected == hover, f"new round retained stale read budget: {why}"
    return "visible new recruit phase resets read budget even without turn OCR"

def no_omitted_power_end():
    p = RecruitStrategy()
    s = enrich_state(state(gold=1, hero_power={"name":"ReplayGold", "text":"Gain 2 Gold.",
        "cost":0,"available":True,"uses_remaining":1}))
    selected, why = p.decide(s, (END,))
    assert selected != END and "英雄技能" in why, f"ended with omitted available skill: {why}"
    return "ending is held for reread when an available hero skill was omitted"

for name, fn in (("partial_fields_play", partial_play), ("full_board_legality", full_board_play),
                 ("no_forced_downgrade", no_forced_downgrade), ("pending_not_erased", no_age_erasure),
                 ("exact_play_identity", exact_play_identity), ("anonymous_play_confirmation", anonymous_play_effect),
                 ("gold_power_confirmation", gold_power_effect), ("already_used_power", stale_power),
                 ("remaining_gold_skill", remaining_coin_power), ("buffed_play_confirmation", bought_buffed_play),
                 ("round_inspection_budget", round_read_budget), ("unlisted_skill_before_end", no_omitted_power_end)):
    check(name, fn)

print(json.dumps({"test_kind":"offline observation replay; not live gameplay",
                  "passed":sum(row["passed"] for row in results), "total":len(results),
                  "scenarios":results},ensure_ascii=False,indent=2))
sys.exit(0 if all(row["passed"] for row in results) else 1)
