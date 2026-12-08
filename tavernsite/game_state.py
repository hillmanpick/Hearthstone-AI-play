"""Bounded, per-observation state: missing counters never silently become zero."""
from copy import deepcopy

from .recruit import anonymous_card, card_label, int_field, lookup, observed_card


def bounded(value, depth=0):
    if depth > 5:
        return None
    if value is None or type(value) in (bool, int):
        return value
    if isinstance(value, str):
        return value[:1500]
    if isinstance(value, list):
        return [bounded(item, depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        return {str(key)[:60]: bounded(item, depth + 1) for key, item in list(value.items())[:35]}
    return None


def enrich_state(raw, powerlog=None):
    state = bounded(raw) if isinstance(raw, dict) else {}
    for zone in ("board", "hand", "shop"):
        values = state.get(zone)
        if not isinstance(values, list):
            continue
        result = []
        for slot, value in enumerate(values):
            value = anonymous_card(value, zone, slot)
            unit = observed_card(value)
            if unit is None:
                result.append(value)
                continue
            # Preserve explicitly observed progress/instance data, using catalog rules as context.
            item = dict(value) if isinstance(value, dict) else {"name": card_label(value)}
            item["stats_source"] = "visible" if isinstance(value, dict) and int_field(value, "atk", 0, 1000000) is not None and int_field(value, "hp", 1, 1000000) is not None else "catalog_base"
            for key in ("id", "atk", "hp", "tier", "races"):
                item.setdefault(key, unit[key])
            item.setdefault("card_kind", unit["kind"])
            result.append(item)
        state[zone] = result
    matched_zones = []
    if powerlog:
        for zone in ("board", "hand", "shop"):
            visible = state.get(zone)
            if not isinstance(visible, list):
                continue
            ids = [value.get("id") if isinstance(value, dict) else None for value in visible]
            # Empty/unread zones and partially identified zones are not evidence.
            # A unique exact match prevents stale or hidden log entities being merged.
            log_zone = "PLAY" if zone == "board" else zone.upper()
            matched = powerlog.visible_zone(ids, log_zone) \
                if ids and all(isinstance(card_id, str) and card_id for card_id in ids) else None
            if not matched or len(matched) != len(visible):
                continue
            for item, live in zip(visible, matched):
                if live["atk"] >= 0 and live["hp"] > 0:
                    item.update(live)
                    item["stats_source"] = "matched_power_log"
            matched_zones.append(zone)
    state["observation_sources"] = {"screen": True,
        "matched_log": bool(any(isinstance(unit, dict) and unit.get("stats_source") == "matched_power_log"
                                for zone in ("board", "hand", "shop") for unit in state.get(zone, []) or [])),
        "matched_log_zones": matched_zones,
        "log_caught_up": powerlog.caught_up if powerlog else None}
    return state


class StateMemory:
    def __init__(self):
        self.current = {}
        self.turn = None

    def observe(self, raw, powerlog=None):
        fresh = enrich_state(raw, powerlog)
        turn = int_field(fresh, "turn", 1, 100)
        # Only long-lived visible metadata may persist, never Gold, shop or use counters.
        if turn is not None and self.turn is not None and turn < self.turn:
            return fresh
        for key in ("hero", "hero_power", "trinkets", "quests", "rewards"):
            if key not in fresh and key in self.current:
                fresh[key] = deepcopy(self.current[key])
                fresh.setdefault("stale_fields", []).append(key)
        self.current = deepcopy(fresh)
        self.turn = turn
        return fresh
