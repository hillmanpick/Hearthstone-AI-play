"""Compare spending choices and complete observed recruit turns without unknown cards."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tavernsite.recruit import RecruitStrategy, Option
from tavernsite.economy import economy_scores
from tavernsite.live import OWN_HAND_TARGET, BOB_SELL_TARGET, move_for_option
from tavernsite.observation import ActionVerifier

def body(name, atk, hp):
    return dict(name=name, card_kind="minion", atk=atk, hp=hp)

weak = body("弱随从", 1, 1)
strong = body("强随从", 20, 20)
state = dict(turn=8,tier=4,gold=7,effective_health=30,board=[body(f"场上{i}",30,30) for i in range(6)],
             hand=[],shop=[weak],frozen=False,activations_checked=True)
buy = Option("buy", (500,330), OWN_HAND_TARGET, "弱随从", 3,
             card_kind="minion", attack=1, health=1, available=True)
roll = Option("refresh", (650,200), None, "", 1)
end = Option("end", (850,450), None, "", 0)
planner = RecruitStrategy()
assert planner.decide(state,(buy,roll,end))[0] == roll
strong_buy = Option("buy", (500,330), OWN_HAND_TARGET, "强随从", 3,
                    card_kind="minion", attack=20, health=20, available=True)
assert planner.decide({**state,"shop":[strong]},(strong_buy,roll,end))[0] == strong_buy
assert RecruitStrategy().decide({**state,"board":[],"shop":[weak],"gold":3,"turn":1},(buy,roll,end))[0] == buy
assert RecruitStrategy().decide({**state,"effective_health":8,"board":state['board'][:3]},(buy,roll,end))[0] == buy
assert RecruitStrategy().decide({**state,"gold":3},(buy,roll,end))[0] == buy
assert RecruitStrategy().decide({**state,"seconds":3},(buy,roll,end))[0] == end
assert RecruitStrategy().decide({**state,"frozen":True,"board":["BG37_001","BG37_001"],"shop":["BG37_001"]},(roll,end))[0] == end

# A complete observed opening: buy into hand, verify, play from hand, verify, finish.
opening = dict(turn=1,tier=1,gold=3,effective_health=48,board=[],hand=[],shop=[strong],seconds=30)
planner = RecruitStrategy();verifier=ActionVerifier()
choice,_=planner.decide(opening,(strong_buy,roll,end))
assert choice == strong_buy
assert move_for_option(choice, "buy").destination == OWN_HAND_TARGET
verifier.sent(opening,choice)
bought={**opening,"gold":0,"shop":[],"hand":[strong]}
assert verifier.observe("recruit",bought).outcome == "confirmed"
play=Option("play",(500,900),(500,560),"强随从",0,card_kind="minion",attack=20,health=20,available=True)
assert planner.decide(bought,(play,end))[0] == play
verifier.sent(bought,play)
played={**bought,"hand":[],"board":[strong]}
assert verifier.observe("recruit",played).outcome == "confirmed"
assert planner.decide(played,(end,))[0] == end
verifier.sent(played,end)
assert verifier.observe("combat",{}).outcome == "confirmed"
assert verifier.confirmed == 3
print("Passed: reroll beats low-value purchase, strong/opening/low-health buys, keep buying power, freeze/time budget, and an observed buy-hand-play-end turn.")
