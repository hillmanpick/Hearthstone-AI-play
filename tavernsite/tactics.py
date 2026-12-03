"""Model tactical advice is bounded by observed legal actions and local evidence."""
import json
from dataclasses import dataclass

from .recruit import cards, card_label, int_field, observed_minion, shop_cards, text_of, produces


@dataclass(frozen=True)
class Advice:
    option_id: int
    reason: str
    sequence: tuple[str, ...]
    alternative: str


def read_advice(value, options):
    if not isinstance(value, dict):
        return None
    index = value.get("first")
    reason, alternative = value.get("reason"), value.get("alternative")
    sequence = value.get("sequence")
    if (type(index) is not int or not any(option.observation_id == index for option in options) or
            not isinstance(reason, str) or not reason.strip() or
            not isinstance(alternative, str) or not alternative.strip() or
            not isinstance(sequence, list) or not 1 <= len(sequence) <= 8 or
            any(not isinstance(step, str) or not step.strip() for step in sequence)):
        return None
    return Advice(index, reason[:400], tuple(step[:160] for step in sequence), alternative[:300])


def admissible(option, state, routes):
    """Advice cannot invent Gold, hand space, a target, or a profitable core sale."""
    if not option.available or option.kind in ("inspect", "end", "freeze", "refresh", "upgrade", "choice"):
        return False
    gold = int_field(state, "gold", 0, 100)
    if gold is None or option.cost is None or option.cost > gold:
        return False
    board, hand, shop = cards(state.get("board")), cards(state.get("hand")), shop_cards(state)
    card = observed_minion(option)
    if board is None or hand is None or card is None:
        return False
    if option.kind == "sell":
        route = routes.get(option)
        return route is not None and route.gain > 8 and len(board) == 7
    if option.kind == "position":
        return (option.from_slot is not None and option.to_slot is not None and
                0 <= option.from_slot < len(board) and 0 <= option.to_slot < len(board) and
                board[option.from_slot] is not None and board[option.from_slot]["id"] == card["id"])
    zone = "shop" if option.kind == "buy" else "board" if option.kind == "activate" else "hand"
    values = state.get(zone)
    matched = isinstance(values, list) and any(card_label(unit) and
        (card_label(unit).casefold() == option.name.casefold() or
         (resolved := observed_minion(option)) and isinstance(unit, dict) and unit.get("id") == resolved["id"])
        for unit in values)
    if option.kind == "power":
        if "hero_power" in state.get("stale_fields", []):
            return False
        power = state.get("hero_power")
        matched = isinstance(power, dict) and card_label(power) is not None and (
            card_label(power).casefold() == option.name.casefold() or power.get("id") == card["id"])
    if not matched:
        return False
    if option.kind == "buy" and (len(hand) >= 10 or card["kind"] == "minion" and len(board) >= 7):
        return False
    if option.kind == "play" and (len(board) >= 7 or card["kind"] != "minion" or option.destination is None):
        return False
    if option.kind == "spell" and option.destination is None:
        return False
    if option.kind == "magnetize":
        if option.destination is None or option.to_slot is None or not 0 <= option.to_slot < len(board):
            return False
        target = board[option.to_slot]
        if not target or not {"MECHANICAL", "ALL"} & set(target["races"]) or "magnetic" not in produces(card):
            return False
    if option.kind in ("spell", "activate", "power"):
        text = text_of(card)
        if not text or any(word in text for word in ("take damage", "take 2 damage", "受到", "消耗生命", "costs health")):
            return False
    if option.target_name and not any(unit and option.target_name.casefold() in
            (unit["id"].casefold(), unit["name"].casefold(), unit["name_zh"].casefold()) for unit in (*board, *(shop or ()))):
        return False
    return True


def rules_context(state):
    """Only the previous observed cards/effects are sent, never the whole database."""
    from .recruit import observed_card
    result = {}
    for zone in ("board", "hand", "shop", "trinkets", "rewards", "quests", "hero"):
        values = state.get(zone)
        if zone == "hero" and isinstance(values, dict):
            values = [values]
        if not isinstance(values, list):
            continue
        rows = []
        for value in values[:10]:
            unit = observed_card(value)
            if unit:
                row = {key: unit[key] for key in ("id", "name_zh", "atk", "hp", "tier",
                       "races", "mission_remaining", "activations_remaining", "entity_id") if key in unit}
                row["text"] = unit.get("text_zh") or unit.get("text") or ""
                rows.append(row)
            elif isinstance(value, dict):
                rows.append({key: value[key] for key in ("id", "name", "text", "progress", "remaining") if key in value})
        result[zone] = rows
    for key in ("hero_power", "counters", "missions", "activation_state", "gem_stats", "upgrade_cost", "refresh_cost"):
        if key in state:
            result[key] = state[key]
    result["stale_fields"] = state.get("stale_fields", [])
    from .mechanics import keyword_context
    definitions = keyword_context()
    observed_text = json.dumps(result, ensure_ascii=False, default=str).casefold()
    known = definitions.get("rules", {})
    aliases = {"BACON_RESILIENT": "坚韧", "BACON_MISSION": "使命", "MAGNETIC": "磁力",
               "REBORN": "复生", "DIVINE_SHIELD": "圣盾", "DEATHRATTLE": "亡语"}
    relevant = {key: value for key, value in known.items() if value.get("name", "").casefold() in observed_text or
                aliases.get(key, "__absent__") in observed_text}
    result["keyword_rules"] = {"build": definitions.get("build"), "rules": relevant}
    return json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))[:10000]
