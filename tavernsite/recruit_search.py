"""Bounded local projections of supported recruit effects, never game input.

These are partial reconstructions: unobserved counters, attachments and hero auras
are not inferred. Projections supplement strategy scores, not certify an optimum.
"""
import json
import re
from dataclasses import dataclass
from time import monotonic

from .recruit import cards, int_field, lookup, observed_minion, shop_cards, text_of


@dataclass(frozen=True)
class Projection:
    gain: float
    gold: int
    hand_change: int
    board_change: int
    summary: str


def _view(game):
    return json.loads(game.view(0))


def _worth(view):
    me = view["me"]
    board = sum(8 + min(unit.get("atk", 0) + unit.get("hp", 0), 120) for unit in me["board"])
    hand = sum(6 + .6 * min(unit.get("atk", 0) + unit.get("hp", 0), 60) for unit in me["hand"])
    return board + hand + me["gold"] * 2 + me.get("gold_next_turn", 0) * 1.5


def _slot(units, card, explicit=None):
    if explicit is not None and 0 <= explicit < len(units) and units[explicit]["id"] == card["id"]:
        return explicit
    hits = [index for index, unit in enumerate(units) if unit["id"] == card["id"]]
    return hits[0] if len(hits) == 1 else None


def _settle_target(game, option):
    view = _view(game)
    pending = view["me"].get("pending")
    if not pending:
        return True
    if pending["kind"] != "target" or not option.target_name:
        return False
    target = lookup(option.target_name)
    matches = [unit for unit in view["me"]["board"] if target and unit["id"] == target["id"]]
    if len(matches) != 1:
        return False
    eid = matches[0]["eid"]
    targets = pending.get("targets", [])
    if eid not in targets:
        return False
    action = view["actions"]["CHOOSE"] + targets.index(eid)
    if not game.legal_mask(0)[action]:
        return False
    game.step(0, action)
    return not _view(game)["me"].get("pending")


def project_effects(state, options, budget=.30):
    """Apply effects in Rust and explore one further hand play (up to 2 actions)."""
    from .catalog import simulation_compatible
    if not simulation_compatible():
        return {}
    try:
        import taverngym
    except ImportError:
        return {}

    started = monotonic()
    gold = int_field(state, "gold", 0, 30)
    tier = int_field(state, "tier", 1, 7)
    zones = {"board": cards(state.get("board")), "hand": cards(state.get("hand")),
             "shop": shop_cards(state, options)}
    if gold is None or tier is None or any(units is None for units in zones.values()):
        return {}
    if any(unit is None or not unit.get("implemented") for units in zones.values() for unit in units):
        return {}
    if len(zones["board"]) > 7 or len(zones["hand"]) > 10 or len(zones["shop"]) > 8:
        return {}
    try:
        game = taverngym.Game(719)
        game.set_record_log(False)
        for seat in range(game.num_players):
            if game.needs_action(seat):
                game.step(seat, game.bot_action(seat))

        def command(**data):
            return json.loads(game.debug(json.dumps(data)))

        command(cmd="set_hero", p=0, hero="TB_BaconShop_HERO_34")
        command(cmd="set_turn", turn=int_field(state, "turn", 1, 40) or 1)
        command(cmd="set_player", p=0, gold=gold, tier=tier, health=30, armor=0)
        for zone, units in zones.items():
            command(cmd="clear_zone", p=0, zone=zone)
            for unit in units:
                if unit["kind"] == "minion":
                    command(cmd="add_minion", p=0, zone=zone, card=unit["id"], atk=unit["atk"], hp=unit["hp"])
                else:
                    command(cmd="add_spell", p=0, zone=zone, card=unit["id"])
        baseline = _view(game)
        # Construction can itself trigger a triple; do not compare a different state.
        if baseline["me"].get("pending") or any(len(baseline["me"][zone]) != len(units) for zone, units in zones.items()):
            return {}
        offsets = baseline["actions"]
        mask = game.legal_mask(0)
        results = {}
        for option in options:
            if monotonic() - started > budget:
                break
            if option.kind not in ("activate", "spell", "play"):
                continue
            card = observed_minion(option)
            if card is None or not card.get("implemented"):
                continue
            if re.search(r"\brandom\b|随机", text_of(card)):
                # One sampled outcome must not masquerade as an expected value.
                continue
            zone = "board" if option.kind == "activate" else "hand"
            slot = _slot(zones[zone], card, option.from_slot)
            if slot is None:
                continue
            if option.kind == "activate":
                if baseline["me"]["board"][slot].get("activate_cost") != option.cost:
                    continue
                action = offsets["ACTIVATE"] + slot
            else:
                if option.cost != 0:
                    continue
                pos = option.to_slot if option.to_slot is not None else len(zones["board"])
                action = offsets["PLAY"] + slot * offsets["N_POS"] + (pos if option.kind == "play" else 0)
            if not mask[action]:
                continue
            trial = game.copy()
            trial.step(0, action)
            if not _settle_target(trial, option):
                continue
            after = _view(trial)
            if after["me"]["health"] < baseline["me"]["health"]:
                continue
            best = after
            # Resolve one useful hand play, evaluating positions rather than adding base stats.
            for index, allowed in enumerate(trial.legal_mask(0)):
                if monotonic() - started > budget:
                    break
                if not allowed or not offsets["PLAY"] <= index < offsets["MAGNETIZE"]:
                    continue
                follow = trial.copy()
                follow.step(0, index)
                candidate = _view(follow)
                if candidate["me"].get("pending") or candidate["me"]["health"] < after["me"]["health"]:
                    continue
                if _worth(candidate) > _worth(best):
                    best = candidate
            gain = round(_worth(best) - _worth(baseline), 1)
            hand_delta = len(best["me"]["hand"]) - len(baseline["me"]["hand"])
            board_delta = len(best["me"]["board"]) - len(baseline["me"]["board"])
            results[option] = Projection(gain, best["me"]["gold"], hand_delta, board_delta,
                f"基础局面两步试算：余 {best['me']['gold']} 金，场上 {len(best['me']['board'])} 个，估值变化 {gain:+g}")
        return results
    except (ValueError, KeyError, TypeError, RuntimeError, ImportError, IndexError):
        return {}
