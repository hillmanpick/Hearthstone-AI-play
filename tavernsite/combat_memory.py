import json
from collections import deque
from dataclasses import asdict, dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Minion:
    name: str
    atk: int
    hp: int
    golden: bool
    keywords: tuple = ()


def read_board(value):
    if not isinstance(value, list) or len(value) > 7:
        return None
    board = []
    for card in value:
        if not isinstance(card, dict):
            return None
        name, atk, hp = (card.get(key) for key in ("name", "atk", "hp"))
        if (not isinstance(name, str) or type(atk) is not int or type(hp) is not int
                or not 0 <= atk <= 1_000_000 or not 1 <= hp <= 1_000_000):
            return None
        keywords = card.get("keywords", [])
        keywords = tuple(k[:40] for k in keywords[:15] if isinstance(k, str)) if isinstance(keywords, list) else ()
        board.append(Minion(name.strip()[:80], atk, hp, card.get("golden") is True, keywords))
    return tuple(board)


@lru_cache(maxsize=1)
def card_index():
    import taverngym

    index = {}
    for card in json.loads(taverngym.catalog_json()):
        if card["kind"] != "minion" or not card["implemented"]:
            continue
        for label in (card["id"], card["name"], card["name_zh"]):
            if label:
                index.setdefault(label.casefold(), {})[card["id"]] = card
    return index


def recognized(minion):
    hits = list(card_index().get(minion.name.casefold(), {}).values())
    if len(hits) == 1:
        return hits[0]["id"]
    ordinary = [card for card in hits if not card.get("normal_id") or card["normal_id"] == card["id"]]
    current = [card for card in ordinary if card["in_pool"]]
    chosen = current or ordinary
    return chosen[0]["id"] if len(chosen) == 1 else None


def estimate(ours, theirs, own_tier, other_tier):
    from .catalog import simulation_compatible
    if not simulation_compatible():
        return None
    return _estimate_supported(ours, theirs, own_tier, other_tier)


@lru_cache(maxsize=96)
def _estimate_supported(ours, theirs, own_tier, other_tier):
    import taverngym

    cards = tuple(tuple(recognized(minion) for minion in board) for board in (ours, theirs))
    if any(value is None for board in cards for value in board):
        return None
    game = taverngym.Game(719)

    def command(**data):
        return json.loads(game.debug(json.dumps(data)))

    for seat in range(game.num_players):
        if game.needs_action(seat):
            game.step(seat, game.bot_action(seat))
    for seat, (board, tier) in enumerate(((ours, own_tier), (theirs, other_tier))):
        command(cmd="set_hero", p=seat, hero="TB_BaconShop_HERO_34")
        command(cmd="set_player", p=seat, tier=tier)
        command(cmd="clear_zone", p=seat, zone="board")
        for minion, card in zip(board, cards[seat], strict=True):
            command(cmd="add_minion", p=seat, zone="board", card=card,
                    golden=minion.golden, atk=minion.atk, hp=minion.hp)
    result = command(cmd="combat_preview", a=0, b=1, n=128)
    return (round(result["win_a"] * 100), round(result["tie"] * 100),
            round(result["win_b"] * 100), round(result["win_b"] * result["avg_damage_by_b"], 1))


estimate.cache_clear = _estimate_supported.cache_clear


class CombatMemory:
    def __init__(self):
        self.opponents = {}
        self.fights = deque(maxlen=40)
        self.details = deque(maxlen=40)

    def observe(self, phase, info):
        if not isinstance(info, dict):
            return "", ""
        opponent = info.get("opponent")
        turn = info.get("turn")
        if (not isinstance(opponent, str) or not opponent.strip() or len(opponent) > 80
                or type(turn) is not int or not 1 <= turn <= 40):
            return "", ""
        opponent = opponent.strip()
        key = opponent.casefold()
        own_tier = info.get("my_tier")
        my_board = read_board(info.get("my_board"))
        logged = ""
        if phase == "combat" and info.get("before_attacks") is True:
            other = read_board(info.get("enemy_board"))
            other_tier = info.get("enemy_tier")
            if other is not None and type(other_tier) is int and 1 <= other_tier <= 7:
                previous = self.opponents.get(key)
                if previous is None or turn > previous[1]:
                    self.opponents[key] = (opponent, turn, other, other_tier)
                    self.fights.append(self.opponents[key])
                    self.details.append({"opponent": opponent, "turn": turn, "enemy_tier": other_tier,
                                     "my_tier": own_tier, "source": "visible_pre_attack",
                                     "enemy_board": [asdict(m) for m in other],
                                     "my_board": [asdict(m) for m in my_board] if my_board is not None else [],
                                     "odds": None})
                    logged = f"{opponent} · 第 {turn} 回合 · {self.describe(other)}"
        previous = self.opponents.get(key)
        if previous is None or previous[1] > turn or my_board is None or type(own_tier) is not int:
            return logged, ""
        if not 1 <= own_tier <= 7:
            return logged, ""
        _, seen_turn, board, tier = previous
        source = f"{opponent} 第 {seen_turn} 回合阵容"
        return logged, ""

    @staticmethod
    def describe(board):
        return "、".join(f"{m.name or '?'} {m.atk}/{m.hp}{' 金' if m.golden else ''}" for m in board) or "空场"

    def context(self):
        ordered = sorted(self.opponents.values(), key=lambda entry: entry[1], reverse=True)
        return "\n".join(f"{name} T{turn}: {self.describe(board)}" for name, turn, board, _ in ordered[:8])

    def attach_odds(self, info, result):
        for row in reversed(self.details):
            if (row["turn"] == info.get("turn") and row["opponent"] == info.get("opponent")
                    and row.get("source") == "visible_pre_attack"):
                row["odds"] = result
                row["odds_signature"] = result.get("signature")
                return True
        return False

    def forecast(self, state):
        """Estimate a known next opponent using only its last visible lineup (max 2 turns old)."""
        opponent, turn, tier = state.get("opponent"), state.get("turn"), state.get("tier")
        own = read_board(state.get("board"))
        if (not isinstance(opponent, str) or type(turn) is not int or type(tier) is not int
                or not 1 <= tier <= 7 or own is None):
            return None
        previous = self.opponents.get(opponent.strip().casefold())
        if previous is None or not 0 <= turn - previous[1] <= 2:
            return None
        name, seen_turn, enemy, enemy_tier = previous
        return {"source_type": "historical_opponent_snapshot", "source_turn": seen_turn,
                "opponent": name, "turn": turn, "my_tier": tier, "enemy_tier": enemy_tier,
                "before_attacks": False, "my_board": [asdict(m) for m in own],
                "enemy_board": [asdict(m) for m in enemy], "my_counters": state.get("counters") or {},
                "enemy_counters": {}, "my_context_complete": False, "enemy_context_complete": False,
                "my_hero_powers": state.get("hero_powers") or [], "enemy_hero_powers": [],
                "available_races": state.get("available_races") or []}

    def risk(self, info, own_tier, turn):
        # A prior opponent board is historical context, not the next combat preview.
        return None

    def matchup(self, info, own_tier, turn):
        opponent = info.get("opponent")
        if (not isinstance(opponent, str) or type(turn) is not int or type(own_tier) is not int
                or not 1 <= own_tier <= 7):
            return None
        previous = self.opponents.get(opponent.strip().casefold())
        own = read_board(info.get("my_board"))
        if own is None or previous is None or not 0 <= turn - previous[1] <= 2:
            return None
        return own, previous[2], own_tier, previous[3]
