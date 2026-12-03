"""Bounded recruit planning over observed resources. Values are heuristic, not win odds.

Only supported transitions are expanded. Unknown effects remain visible to the
model; the planner never fabricates their generated cards, targets or counters.
"""
import re
from copy import deepcopy
from dataclasses import dataclass
from time import monotonic

from .recruit import cards, combo_events, engines, int_field, observed_minion, shop_cards, text_of


@dataclass(frozen=True)
class TurnPlan:
    gain: float
    steps: tuple[str, ...]
    nodes: int
    summary: str


def _identity(card):
    return card.get("entity_id") or card["id"]


def _value(node):
    board, hand = node["board"], node["hand"]
    power = sum(7 + min(card["atk"], 200) * .8 + min(card["hp"], 200) * .65 for card in board)
    power += sum(min(10, len(combo_events(card, other)) * 5) for card in board for other in board if card is not other)
    power += sum(6 for card in board if engines(card))
    power += sum(3 + min(card["atk"] + card["hp"], 100) * .15 for card in hand)
    # Coins are useful inside a sequence, but not worth hoarding at its terminal state.
    power += node.get("reward_value", 0)
    return power


def mission_event(node, event, target=None):
    for card in node["board"]:
        left = card.get("mission_remaining")
        if type(left) is not int or left <= 0:
            continue
        text = text_of(card)
        matches = ((event == "buy" and re.search(r"mission:.*buy\s+\d+\s+cards|使命.*购买", text)) or
                   (event == "spell" and target == _identity(card) and re.search(r"mission:.*spells.*cast on this|使命.*法术.*(?:对|本随从)", text)))
        if not matches:
            continue
        card["mission_remaining"] -= 1
        if card["mission_remaining"] == 0:
            # Explicitly value a pending reward; no invented Discover outcome enters the hand.
            node["reward_value"] = node.get("reward_value", 0) + 12


def _slot(units, card, index):
    if card is None:
        return None
    if index is not None and 0 <= index < len(units) and units[index]["id"] == card["id"]:
        return index
    hits = [i for i, unit in enumerate(units) if unit["id"] == card["id"]]
    return hits[0] if len(hits) == 1 else None


def _apply(node, kind, index, cost, destination=None):
    child = deepcopy(node)
    if cost is None or cost > child["gold"]:
        return None
    if kind == "buy":
        if len(child["hand"]) >= 10 or not 0 <= index < len(child["shop"]):
            return None
        card = child["shop"][index]
        if card["kind"] != "minion" or sum(unit["id"] == card["id"] for unit in child["board"] + child["hand"]) >= 2:
            return None  # Triples require their own transformation and choice transition.
        child["hand"].append(child["shop"].pop(index))
        mission_event(child, "buy")
    elif kind == "play":
        if len(child["board"]) >= 7 or not 0 <= index < len(child["hand"]):
            return None
        card = child["hand"][index]
        if card["kind"] != "minion":
            return None
        # Unknown Battlecries, choose-one and magnetic do not become imaginary buffs.
        if re.search(r"battlecry|战吼|choose one|抉择|magnetic|磁力", text_of(card)):
            return None
        child["board"].insert(min(destination if destination is not None else len(child["board"]), len(child["board"])), child["hand"].pop(index))
    elif kind == "sell":
        if not 0 <= index < len(child["board"]):
            return None
        card = child["board"][index]
        if engines(card) or re.search(r"when.*sell|出售.*时|sell.*gold|额外.*金币|whenever|after you|trigger.*(?:twice|extra)|每当|额外触发", text_of(card)):
            return None
        if card.get("mission_remaining", 0) or card.get("activations_remaining", 0):
            return None
        child["board"].pop(index)
        child["gold"] += 1
    elif kind == "activate":
        if not 0 <= index < len(child["board"]):
            return None
        card = child["board"][index]
        key = _identity(card)
        if key in child["used"] or card["id"] not in ("BG36_354", "BG36_354_G"):
            return None
        pool = [i for i, unit in enumerate(child["shop"]) if unit["kind"] == "minion"]
        count = min(2 if card["id"].endswith("_G") else 1, len(pool))
        if not count or len(child["hand"]) + count > 10:
            return None
        for _ in range(count):
            pool = [i for i, unit in enumerate(child["shop"]) if unit["kind"] == "minion"]
            highest = max(child["shop"][i]["atk"] for i in pool)
            targets = [i for i in pool if child["shop"][i]["atk"] == highest]
            if len(targets) != 1:
                return None  # Keep tied/random targets in the expected-value evaluator.
            child["hand"].append(child["shop"].pop(targets[0]))
        child["used"].add(key)
    elif kind == "spell":
        if not 0 <= index < len(child["hand"]) or child["hand"][index]["id"] != "BG20_GEM":
            return None
        if destination is None or not 0 <= destination < len(child["board"]):
            return None
        gem = child.get("gem_stats")
        if not isinstance(gem, dict) or any(type(gem.get(key)) is not int or gem[key] < 0 for key in ("atk", "hp")):
            return None
        child["hand"].pop(index)
        target = child["board"][destination]
        target["atk"] += gem["atk"]
        target["hp"] += gem["hp"]
        mission_event(child, "spell", _identity(target))
    else:
        return None
    child["gold"] -= cost
    return child


def _key(node):
    return (node["gold"], tuple((card["id"], card["atk"], card["hp"], card.get("mission_remaining")) for card in node["board"]),
            tuple(card["id"] for card in node["hand"]), tuple(card["id"] for card in node["shop"]),
            tuple(sorted(str(value) for value in node["used"])), node.get("reward_value", 0))


def plan_turn(state, options, budget=.12, depth=5, width=12):
    gold = int_field(state, "gold", 0, 100)
    board, hand, shop = cards(state.get("board")), cards(state.get("hand")), shop_cards(state, options)
    if gold is None or board is None or hand is None or shop is None or any(card is None for card in (*board, *hand, *shop)):
        return {}
    if len(board) > 7 or len(hand) > 10:
        return {}
    origin = {"gold": gold, "board": list(board), "hand": list(hand), "shop": list(shop), "used": set(),
              "gem_stats": state.get("gem_stats")}
    base = _value(origin)
    results = {}
    nodes = 0
    started = monotonic()
    roots = [option for option in options if option.kind in ("buy", "play", "sell", "activate", "spell")]
    for root_index, option in enumerate(roots):
        if monotonic() - started >= budget:
            break
        root_deadline = monotonic() + max(0, budget - (monotonic() - started)) / max(1, len(roots) - root_index)
        source = {"buy": shop, "play": hand, "sell": board, "activate": board, "spell": hand}[option.kind]
        card = observed_minion(option)
        slot = _slot(source, card, option.from_slot)
        if slot is None or option.kind == "sell" and len(board) < 7:
            continue
        destination = option.to_slot
        if option.kind == "spell":
            matches = [i for i, unit in enumerate(board) if option.target_name and option.target_name.casefold() in
                       (unit["id"].casefold(), unit["name"].casefold(), unit["name_zh"].casefold())]
            if len(matches) != 1:
                continue
            destination = matches[0]
        first = _apply(origin, option.kind, slot, option.cost, destination)
        if first is None:
            continue
        label = f"{option.kind} {option.name}"
        beam = [(first, (label,))]
        best = (first, (label,))
        seen = set()
        for _ in range(depth - 1):
            branches = []
            for node, sequence in beam:
                candidates = [("play", i, 0, None) for i in range(len(node["hand"]))]
                candidates.extend(("spell", i, 0, target) for i, card in enumerate(node["hand"])
                                  if card["id"] == "BG20_GEM" for target in range(len(node["board"])))
                # Future buy costs must be observed, never inferred from a base catalog cost.
                for i, unit in enumerate(node["shop"]):
                    cost = next((move.cost for move in options if move.kind == "buy" and
                                 (observed_minion(move) or {}).get("id") == unit["id"]), None)
                    if cost is not None:
                        candidates.append(("buy", i, cost, None))
                if len(node["board"]) == 7 and node["hand"]:
                    candidates.extend(("sell", i, 0, None) for i in range(7))
                for kind, index, cost, target in candidates:
                    if monotonic() >= root_deadline:
                        break
                    child = _apply(node, kind, index, cost, target)
                    if child is None or _key(child) in seen:
                        continue
                    seen.add(_key(child))
                    nodes += 1
                    zone = {"buy": "shop", "play": "hand", "sell": "board", "spell": "hand"}[kind]
                    path = (*sequence, f"{kind} {node[zone][index]['name_zh'] or node[zone][index]['name']}")
                    branches.append((child, path))
                    if _value(child) > _value(best[0]):
                        best = (child, path)
            if not branches or monotonic() >= root_deadline:
                break
            beam = sorted(branches, key=lambda pair: _value(pair[0]), reverse=True)[:width]
        delta = round(_value(best[0]) - base, 1)
        results[option] = TurnPlan(delta, best[1], nodes,
            f"{len(best[1])} 步局部规划，战力/配合估值 {delta:+g}；仅执行第一步后重算")
    return results
