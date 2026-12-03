"""Compare the present shop against a transparent pool-based reroll heuristic."""
from functools import lru_cache


def usefulness(card, board, hand, tribe):
    from .recruit import synergy, engines, combo_events
    seen = [unit for unit in (*board, *hand) if unit and unit["kind"] == "minion"]
    if card["kind"] != "minion":
        return 0
    duplicates = sum(unit["id"] == card["id"] for unit in seen)
    if duplicates >= 2 and card.get("golden_id"):
        return 55
    fit = synergy(card, seen, tribe)
    body = card["atk"] * .8 + card["hp"] * .65
    weakest = min((unit["atk"] * .8 + unit["hp"] * .65 for unit in board if unit), default=0)
    # Buying always puts the minion in hand first; a full board alone must not
    # make it look unbuyable. When the board is full, value it as a reserve body
    # that can replace the weakest minion after a sale, while respecting hand cap.
    board_room = len(board) < 7
    hand_room = len(hand) < 10
    if board_room:
        gain = body + 7
    elif hand_room:
        gain = max(0, body - weakest) + min(body * .35, 8)
    else:
        gain = max(0, body - weakest)
    links = sum(len(combo_events(card, unit)) + len(combo_events(unit, card)) for unit in seen)
    return gain + (max(0, fit - 2) * 5) + min(15, links * 5) + (7 if engines(card) and fit >= 3 else 0) + (4 if duplicates else 0)


@lru_cache(maxsize=12)
def pool_for_tier(build, tier):
    from .catalog import active_snapshot
    return tuple(card for card in active_snapshot()["cards"] if card["kind"] == "minion" and
                 card["in_pool"] and not card.get("normal_id") and 1 <= card["tier"] <= tier)


def economy_scores(state, options, tribe, critical=False):
    from .recruit import cards, observed_minion, int_field
    from .catalog import active_snapshot
    board, hand = cards(state.get("board")), cards(state.get("hand"))
    gold, tier = int_field(state, "gold", 0, 100), int_field(state, "tier", 1, 7)
    seconds = int_field(state, "seconds", 0, 120)
    if board is None or hand is None or any(unit is None for unit in (*board, *hand)) or gold is None or tier is None:
        return {}
    result = {}
    buys = []
    for option in options:
        card = observed_minion(option)
        if option.kind != "buy" or not card or card["kind"] != "minion" or option.cost is None or option.cost > gold:
            continue
        value = usefulness(card, board, hand, tribe)
        # Existing playable cards can fill slots; don't keep purchasing spare bodies.
        score = 15 + min(70, value * 2.2) - option.cost
        if critical and len(board) < 7:
            score += 12
        if not board and not hand:
            score += 18
        buys.append((value, option))
        result[option] = (round(score), f"当前购买收益估值 {value:.1f}，费用 {option.cost} 金")
    rolls = [option for option in options if option.kind == "refresh" and option.cost is not None and option.cost <= gold]
    if not rolls or state.get("frozen") is True or seconds is not None and seconds <= 8:
        return result
    if not board and buys or any(option.kind in ("play", "magnetize") for option in options):
        return result
    pool = pool_for_tier(active_snapshot()["build"], tier)
    if not pool:
        return result
    values = sorted(usefulness(card, board, hand, tribe) for card in pool)
    # Equal-card pool proxy: actual shared pool depletion and banned tribes are unknown.
    threshold = values[min(len(values)-1, int(len(values)*.78))]
    best_current = max((value for value, _ in buys), default=0)
    for option in rolls:
        if gold - option.cost < 3:
            continue  # Final spare-Gold rolls remain handled by the spending rule.
        score = 15 + min(65, threshold * 2) - option.cost * 4
        if best_current >= threshold or critical and len(board) < 5 and best_current >= 6:
            score -= 22
        result[option] = (round(score), f"刷新候选估值基准 {threshold:.1f}，当前可买最佳 {best_current:.1f}；未计共享牌池耗尽")
    return result
