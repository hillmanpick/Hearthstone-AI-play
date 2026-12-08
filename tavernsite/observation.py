"""Confirm gameplay effects from fresh observations, not successful mouse injection."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass

from .recruit import card_label, int_field, zone_count


def labels(state, zone):
    values = state.get(zone)
    if not isinstance(values, list) or any(card_label(value) is None for value in values):
        return None
    return Counter(card_label(value).casefold() for value in values)


@dataclass(frozen=True)
class Verdict:
    outcome: str
    reason: str
    action: object = None


class ActionVerifier:
    def __init__(self):
        self.pending = None
        self.confirmed = self.failed = self.unresolved = 0

    def sent(self, state, option):
        if option.kind != "inspect":
            self.pending = (deepcopy(state), option, 0)

    def confirmed_from_local_log(self, option):
        """Resolve only the exact pending action after an observed entity-zone change."""
        if self.pending is None:
            return Verdict("none", "")
        _, pending, _ = self.pending
        if (pending.kind, pending.name, pending.from_slot, pending.to_slot) != \
                (option.kind, option.name, option.from_slot, option.to_slot):
            return Verdict("none", "")
        self.pending = None
        self.confirmed += 1
        return Verdict("confirmed", "Power.log 已核对随从实体的区域迁移", pending)

    def observe(self, phase, after):
        if self.pending is None:
            return Verdict("none", "")
        before, action, reads = self.pending
        reads += 1
        if phase != "recruit" or (before.get("turn") is not None and after.get("turn") is not None and
                                  before["turn"] != after["turn"]):
            self.pending = None
            if action.kind == "end":
                self.confirmed += 1
                return Verdict("confirmed", "回合阶段已变化", action)
            self.unresolved += 1
            return Verdict("unresolved", "阶段或回合已变化，无法确认上一操作，不沿用旧坐标", action)
        kind = action.kind
        bg, ag = (int_field(state, "gold", 0, 100) for state in (before, after))
        spent = bg is not None and ag is not None and action.cost is not None and ag == bg - action.cost
        hand_before, hand_after = labels(before, "hand"), labels(after, "hand")
        board_before, board_after = labels(before, "board"), labels(after, "board")
        shop_before, shop_after = labels(before, "shop"), labels(after, "shop")
        gained_hand = hand_before is not None and hand_after is not None and bool(hand_after - hand_before)
        lost_hand = hand_before is not None and hand_after is not None and bool(hand_before - hand_after)
        board_changed = board_before is not None and board_after is not None and board_before != board_after
        board_counts = zone_count(before, "board", 7), zone_count(after, "board", 7)
        gained_board = None not in board_counts and board_counts[1] > board_counts[0]
        lost_board = None not in board_counts and board_counts[1] < board_counts[0]
        hand_count = lambda state: zone_count(state, "hand", 10)
        counts = hand_count(before), hand_count(after)
        gained_hand |= None not in counts and counts[1] > counts[0]
        lost_hand |= None not in counts and counts[1] < counts[0]
        shop_removed = shop_before is not None and shop_after is not None and bool(shop_before - shop_after)
        stats_changed = board_before is not None and board_after is not None and any(
            [unit.get(field) if isinstance(unit, dict) else None for unit in before.get("board", [])] !=
            [unit.get(field) if isinstance(unit, dict) else None for unit in after.get("board", [])]
            for field in ("atk", "hp", "keywords"))
        success = False
        if kind == "buy":
            success = spent and (shop_removed or gained_hand or board_changed)
        elif kind in ("play", "magnetize"):
            success = lost_hand and (gained_board or board_changed or after.get("pending_choice") is True or
                                    stats_changed)
        elif kind == "sell":
            success = (lost_board or board_changed) and bg is not None and ag is not None and ag > bg
        elif kind == "upgrade":
            bt, at = (int_field(state, "tier", 1, 7) for state in (before, after))
            success = bt is not None and at is not None and at > bt and spent
        elif kind == "freeze":
            success = type(before.get("frozen")) is bool and after.get("frozen") is (not before["frozen"])
        elif kind == "refresh":
            success = spent and shop_before is not None and shop_after is not None and shop_before != shop_after
        elif kind in ("activate", "power", "spell"):
            counters_changed = any(before.get(key) is not None and after.get(key) is not None and before[key] != after[key]
                                   for key in ("hero_power", "activation_state", "counters", "missions"))
            resource_gain = bg is not None and ag is not None and ag > bg
            success = (spent or resource_gain) and (gained_hand or shop_removed or counters_changed or stats_changed or
                                 kind == "spell" and lost_hand)
        elif kind == "position":
            sequence = lambda state: [str(unit.get("entity_id") or card_label(unit)).casefold() if isinstance(unit, dict)
                                      else (card_label(unit) or "").casefold() for unit in state.get("board", [])]
            success = board_before is not None and board_before == board_after and sequence(before) != sequence(after)
        elif kind == "choice":
            success = before.get("pending_choice") is True and after.get("pending_choice") is False
        if success:
            self.pending = None
            self.confirmed += 1
            return Verdict("confirmed", "已通过新画面的资源和区域变化确认", action)
        if reads >= 1:
            self.pending = None
            self.unresolved += 1
            # This fresh frame is already the model's current observation. Avoid
            # spending another full vision request just to wait for a second vote.
            return Verdict("unresolved", "新画面未确认上次效果；按当前画面重规划，不复用旧操作", action)
        self.pending = (before, action, reads)
        return Verdict("pending", "等待下一帧确认操作效果，暂不重复发送", action)

    def context(self):
        if not self.pending:
            return ""
        before, action, _ = self.pending
        return f"上一操作仅已发送：{action.kind} {action.name}，此前金币 {before.get('gold')}。请核对金币、商店、手牌、场上及技能次数；未确认不要说操作成功。"
