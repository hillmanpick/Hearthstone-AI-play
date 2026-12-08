import re
from dataclasses import dataclass
from functools import lru_cache

from .combat_memory import Minion, card_index, estimate, recognized


BEAST_CORES = {
    "BG26_802": "summon", "BGS_018": "deathrattle", "BG36_208": "rally",
    "BG36_209": "beetle", "BG31_809": "beetle", "BG36_211": "attack",
    "BG35_602": "summon",
}
MOVES = {"buy", "play", "sell", "upgrade", "refresh", "freeze", "power", "position", "end", "choice", "spell", "activate", "inspect", "magnetize"}
TRIBES = {
    "Auto": "自动", "BEAST": "野兽", "DEMON": "恶魔", "DRAGON": "龙",
    "ELEMENTAL": "元素", "MECHANICAL": "机械", "MURLOC": "鱼人",
    "NAGA": "纳迦", "PIRATE": "海盗", "QUILBOAR": "野猪人", "UNDEAD": "亡灵",
    "ABERRATION": "畸变怪", "Mixed": "混合",
}
RACE_WORDS = {
    "BEAST": "beasts?", "DEMON": "demons?", "DRAGON": "dragons?",
    "ELEMENTAL": "elementals?", "MECHANICAL": "mechs?", "MURLOC": "murlocs?",
    "NAGA": "nagas?", "PIRATE": "pirates?", "QUILBOAR": "quilboars?",
    "UNDEAD": "undead", "ABERRATION": "aberrations?",
}
MECHANICS = {
    "battlecry": r"\bbattlecr(?:y|ies)\b|战吼", "deathrattle": r"\bdeathrattles?\b|亡语",
    "summon": r"\bsummon|召唤", "rally": r"\brally\b|集结", "attack": r"\battacks?\b|攻击",
    "beetle": r"\bbeetles?\b|甲虫", "gem": r"\bblood gems?\b|鲜血宝石",
    "spell": r"\b(?:tavern spells?|spellcraft)\b|酒馆法术|塑造法术", "shield": r"\bdivine shield\b|圣盾",
    "reborn": r"\breborn\b|复生", "magnetic": r"\bmagnetic\b|磁力",
    "avenge": r"\bavenge\b|复仇", "taunt": r"\btaunt\b|嘲讽",
    "venomous": r"\b(?:venomous|poisonous)\b|烈毒|剧毒", "activate": r"\bactivate\b|发动|激活",
    "consume": r"\bconsume\b|吞食|吞噬",
    "mission": r"\bmission\b|使命", "resilient": r"\bresilient\b|坚韧",
}
RACE_ZH = dict(zip(RACE_WORDS, ("野兽", "恶魔", "龙", "元素", "机械", "鱼人", "纳迦", "海盗", "野猪人", "亡灵", "畸变怪")))
RACE_PATTERNS = {race: re.compile(rf"\b{word}\b") for race, word in RACE_WORDS.items()}
MECHANIC_PATTERNS = {key: re.compile(pattern) for key, pattern in MECHANICS.items()}
ACTION_NAMES = {
    "buy": "购买", "play": "打出", "sell": "卖出", "upgrade": "升本", "refresh": "刷新",
    "freeze": "冻结", "power": "英雄技能", "position": "调整站位", "end": "结束回合",
    "choice": "选择", "spell": "施放法术", "activate": "激活", "inspect": "查看牌面", "magnetize": "磁力贴合",
}


@lru_cache(maxsize=512)
def lookup(label):
    hits = [card for card in knowledge_index().get(label.strip().casefold(), {}).values() if card["kind"] == "minion"]
    normal = [card for card in hits if not card.get("normal_id") or card["normal_id"] == card["id"]]
    current = [card for card in normal if card["in_pool"]]
    pool = current or normal or hits
    return pool[0] if len(pool) == 1 else None


@lru_cache(maxsize=1)
def knowledge_index():
    from .catalog import active_snapshot

    index = {}
    for card in active_snapshot()["cards"]:
        # Knowing a rule does not require the combat simulator to implement it.
        if card["kind"] == "tavern_spell":
            card = {**card, "kind": "spell"}
        for label in (card["id"], card["name"], card["name_zh"]):
            if label:
                index.setdefault(label.casefold(), {})[card["id"]] = card
    return index


@lru_cache(maxsize=512)
def support_card(label):
    hits = [card for card in knowledge_index().get(label.strip().casefold(), {}).values()
            if card["kind"] in ("spell", "hero_power")]
    return hits[0] if len(hits) == 1 else None


def cards(values):
    if not isinstance(values, list) or len(values) > 10:
        return None
    values = [anonymous_card(value, "zone", index) for index, value in enumerate(values)]
    labels = [card_label(value) for value in values]
    if any(value is not None and label is None for value, label in zip(values, labels)):
        return None
    return tuple(observed_card(value) if label else None for value, label in zip(values, labels))


def anonymous_card(value, zone, slot):
    """An observed slot can identify a body without claiming to know its card ID."""
    if (isinstance(value, dict) and card_label(value) is None and value.get("card_kind") == "minion"
            and int_field(value, "atk", 0, 1000000) is not None and int_field(value, "hp", 1, 1000000) is not None):
        return {**value, "name": f"未识别{zone}槽位{slot + 1}", "anonymous": True, "slot": slot}
    return value


def observed_card(value):
    label = card_label(value)
    if label is None:
        return None
    card = lookup(label) or support_card(label)
    if card is None:
        hits = list(knowledge_index().get(label.casefold(), {}).values())
        card = hits[0] if len(hits) == 1 else None
    if not isinstance(value, dict):
        return card
    changes = {}
    for field, low, high in (("atk", 0, 1_000_000), ("hp", 1, 1_000_000), ("tier", 1, 7)):
        parsed = int_field(value, field, low, high)
        if parsed is not None:
            changes[field] = parsed
    if isinstance(value.get("text"), str) and value["text"].strip():
        changes.update(text=value["text"][:1500], text_zh="")
    for field, low, high in (("entity_id", 1, 1_000_000_000), ("mission_remaining", 0, 100000),
                            ("activations_remaining", 0, 100), ("gem_atk", 0, 100000), ("gem_hp", 0, 100000)):
        parsed = int_field(value, field, low, high)
        if parsed is not None:
            changes[field] = parsed
    keywords = value.get("keywords")
    if isinstance(keywords, list):
        changes["keywords"] = tuple(keyword[:40] for keyword in keywords[:20] if isinstance(keyword, str))
    if type(value.get("golden")) is bool:
        changes["golden"] = value["golden"]
    if isinstance(value.get("races"), list) and all(isinstance(race, str) and race in (*RACE_WORDS, "ALL") for race in value["races"]):
        changes["races"] = tuple(value["races"])
    if card:
        return {**card, **changes}
    if value.get("card_kind") not in ("minion", "spell", "hero_power"):
        return None
    if value["card_kind"] == "minion" and not {"atk", "hp"} <= changes.keys():
        return None
    visible_id = label.casefold() if label.startswith("visible:") else "visible:" + label.casefold()
    display_name = value.get("name") if isinstance(value.get("name"), str) and value["name"] else label.removeprefix("visible:")
    return {"id": visible_id, "kind": value["card_kind"], "name": display_name,
            "name_zh": display_name, "text": "", "text_zh": "", "atk": 0, "hp": 0,
            "tier": 0, "races": (), "golden_id": None, **changes}


def card_label(value):
    if isinstance(value, dict):
        value = value.get("id") or value.get("name")
    return value.strip() if isinstance(value, str) and 0 < len(value.strip()) <= 100 else None


def zone_count(state, zone, maximum):
    values = state.get(zone)
    explicit = int_field(state, zone + "_count", 0, maximum)
    if isinstance(values, list) and len(values) <= maximum:
        return len(values) if explicit is None or explicit == len(values) else None
    return explicit


def observed_minion(option):
    return observed_card({"name": option.name, "card_kind": option.card_kind if option.available else "",
                          "atk": option.attack, "hp": option.health, "races": list(option.races) if option.races else None,
                          "text": option.text, "tier": option.tier})


def playable_from_hand(state, option):
    """A fresh, free ordinary-minion drag needs no inferred turn or health."""
    if (option.kind != "play" or option.cost != 0 or not option.available or
            option.destination is None or zone_count(state, "board", 7) is None or
            zone_count(state, "board", 7) >= 7):
        return False
    hand = state.get("hand")
    observed = observed_minion(option)
    if not isinstance(hand, list) or not observed or observed["kind"] != "minion":
        return False
    slots = [option.from_slot] if option.from_slot is not None else range(len(hand))
    for slot in slots:
        if not 0 <= slot < len(hand):
            continue
        unit = observed_card(anonymous_card(hand[slot], "hand", slot))
        if unit and (unit["id"] == observed["id"] or option.anonymous and
                     unit["kind"] == "minion" and
                     (unit["atk"], unit["hp"]) == (observed["atk"], observed["hp"])):
            return True
    return False


def safe_option(state, options, preference, reason):
    """Use only the fields needed for an observed action, never invented state."""
    if not isinstance(options, (list, tuple)):
        return None, "补读当前可执行的 options（没有收到动作列表）"
    state = state if isinstance(state, dict) else {}
    board, hand = cards(state.get("board")), cards(state.get("hand"))
    gold = int_field(state, "gold", 0, 100)
    health = int_field(state, "effective_health", 1, 1_000_000)
    turn = int_field(state, "turn", 1, 100)
    board_size, hand_size = zone_count(state, "board", 7), zone_count(state, "hand", 10)
    seconds = int_field(state, "seconds", 0, 120)
    tribe = preference if preference in RACE_WORDS else "Auto"
    seen = [card for card in (*(board or ()), *(hand or ())) if card and card["kind"] == "minion"]
    tier = int_field(state, "tier", 1, 7)
    early = (turn is not None and turn <= 3 or tier == 1 and board_size == 0) and not any(engines(card) for card in seen)
    candidates = []
    missing = set()
    for option in options:
        if option.kind == "inspect" and option.cost == 0 and (seconds is None or seconds > 4):
            candidates.append((102, option))
            continue
        support = observed_minion(option)
        if option.kind in ("power", "activate", "spell") or option.kind == "buy" and support and support["kind"] == "spell":
            if gold is None or board is None or hand is None:
                missing.add("技能评估所需的 gold/board/hand")
                continue
            if option.kind == "buy" and len(hand) >= 10:
                continue
            score = RecruitStrategy(preference).support_score(option, support, board,
                (*hand, support) if option.kind == "buy" else hand, gold, health is not None and health <= 13,
                shop_cards(state, options), tribe, state=state)
            if score is not None:
                candidates.append((score[0] if isinstance(score, tuple) else score, option))
            continue
        if option.kind == "choice":
            card = observed_minion(option)
            if option.choice_type == "confirm":
                candidates.append((120, option))
            elif option.choice_type == "discover" and option.available and option.cost == 0 and option.name:
                # Hero powers and seasonal rewards are also discoveries; they
                # need no minion stats or Gold/board OCR to accept a free choice.
                candidates.append((115 + (min(card["atk"] + card["hp"], 12) if card else 0), option))
            continue
        if option.kind == "end":
            if seconds is not None and seconds <= 2:
                candidates.append((1, option))
            continue
        if option.kind == "play":
            if playable_from_hand(state, option):
                candidates.append((100, option))
            elif board_size is None or board_size < 7:
                missing.add("play 的实际手牌槽位、费用、随从身份与拖拽坐标")
            continue
        if option.kind == "buy":
            card = observed_minion(option)
            if card and card["kind"] != "minion":
                continue
            if gold is None:
                missing.add("gold（当前金币）")
            if hand_size is None:
                missing.add("hand_count（手牌数量）")
            if board_size is None:
                missing.add("board_count（场上随从数）")
            if option.cost is None:
                missing.add("候选 cost（实际金币费用）")
            if card is None:
                missing.add(f"{option.name or '候选牌'} 的 card_kind/atk/hp（卡名未匹配）")
            if (card is None or gold is None or option.cost is None or option.cost > gold
                    or hand_size is None or hand_size >= 10 or board_size is None
                    or not option.destination or seconds is not None and seconds <= 4):
                continue
            raw_shop = state.get("shop")
            if not option.anonymous and isinstance(raw_shop, list) and all(card_label(item) for item in raw_shop) and not any(
                card_label(item).casefold() == option.name.strip().casefold() or
                (matched := lookup(card_label(item))) and matched["id"] == card["id"]
                for item in raw_shop
            ):
                continue
            fit = synergy(card, seen, tribe)
            if not early and tribe != "Auto" and fit == 0:
                # Preserve an established composition unless the main planner has evidence to pivot.
                if health is None or health > 13 or card["atk"] + card["hp"] < 18:
                    continue
            attack = option.attack if option.attack is not None else card["atk"]
            hp = option.health if option.health is not None else card["hp"]
            score = 35 + min(attack + hp, 24) + fit * (2 if early else 6)
            candidates.append((score, option))
    if not candidates:
        if not options:
            missing.add("options（可购买随从和可出手牌的坐标及费用）")
        if missing:
            return None, "补读 " + "、".join(sorted(missing))
        return None, f"{reason}；当前候选不可执行，请重读商店、手牌和金币"
    _, option = max(candidates, key=lambda entry: entry[0])
    card = observed_minion(option)
    label = (card.get("name_zh") or card["name"]) if card else option.name
    return option, f"保底执行：{ACTION_NAMES[option.kind]} {label} · 按当前可见费用与战力执行"


def int_field(data, key, low, high):
    value = data.get(key)
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdecimal():
        value = int(value.strip())
    return value if type(value) is int and low <= value <= high else None


@dataclass(frozen=True)
class Option:
    kind: str
    point: tuple[int, int]
    destination: tuple[int, int] | None
    name: str
    cost: int | None
    from_slot: int | None = None
    to_slot: int | None = None
    target_name: str = ""
    choice_type: str = ""
    card_kind: str = ""
    attack: int | None = None
    health: int | None = None
    races: tuple[str, ...] = ()
    available: bool = False
    text: str = ""
    tier: int | None = None
    observation_id: int = -1
    anonymous: bool = False


@dataclass(frozen=True)
class Plan:
    mode: str
    tribe: str
    core: tuple[str, ...]
    summary: str


def text_of(card):
    return re.sub(r"<[^>]+>", "", (card.get("text") or "") + " " + (card.get("text_zh") or "")).casefold().strip()


def races_of(card):
    return set(card["races"]) & RACE_WORDS.keys()


def mentions(card):
    text = text_of(card)
    return {race for race, pattern in RACE_PATTERNS.items() if pattern.search(text) or RACE_ZH[race] in text}


def engines(card):
    text = text_of(card)
    if card["id"] in BEAST_CORES:
        return {"BEAST"}
    recurring = (r"\b(?:whenever|after you|after a friendly|permanently|"
                 r"at the end of|at the start of|for the rest of the game)\b")
    if re.search(recurring + r"|每当|在你.*后|永久|每个回合|回合结束|回合开始", text):
        return mentions(card)
    return set()


def produces(card):
    text = text_of(card)
    return {key for key, pattern in MECHANIC_PATTERNS.items() if pattern.search(text)}


def combo_events(provider, receiver):
    """Match an event producer to an effect that actually consumes that event."""
    source, target = text_of(provider), text_of(receiver)
    required_races = mentions(receiver)
    source_races = races_of(provider) | mentions(provider)
    if required_races and "ALL" not in provider["races"] and not required_races & source_races:
        return ()
    events = []
    if re.search(r"(?:^|[.!。]\s*)(?:battlecry|战吼)\s*[:：]", source) and re.search(
            r"battlecries.*(?:trigger|twice|extra)|战吼.*(?:触发|次)", target):
        events.append("战吼触发")
    if re.search(r"(?:^|[.!。]\s*)(?:deathrattle|亡语)\s*[:：]", source) and re.search(
            r"deathrattles?.*(?:trigger|twice|extra)|亡语.*(?:触发|次)", target):
        events.append("亡语触发")
    if re.search(r"(?:summon\s+(?:a|an|\d)|reborn|召唤|复生)", source) and re.search(
            r"(?:after|whenever|when).*summon|每当.*召唤|召唤.*后", target):
        events.append("召唤触发")
    if provider["kind"] == "minion" and re.search(r"\bavenge\b|复仇|(?:after|whenever).*minion.*dies|随从.*死亡.*后", target):
        if re.search(r"deathrattle|reborn|亡语|复生|summon|召唤", source):
            events.append("死亡计数")
    if re.search(r"(?:get|add|gain).*blood gems?|(?:获取|获得|置入).*鲜血宝石", source) and re.search(
            r"(?:after|whenever).*blood gems?|鲜血宝石.*后|每当.*鲜血宝石", target):
        events.append("宝石触发")
    if (provider["kind"] == "spell" or re.search(r"spellcraft|塑造法术|(?:get|add).*spell|获得.*法术", source)) and re.search(
            r"(?:after|whenever).*cast.*spell|施放.*法术.*后|每当.*施放.*法术", target):
        events.append("施法触发")
    return tuple(events)


def synergy(card, seen, tribe):
    if any(card["id"] == unit["id"] for unit in seen):
        return 3
    text = text_of(card)
    own_races = races_of(card)
    matching = tribe in own_races or "ALL" in card["races"]
    tribe_engines = [unit for unit in seen if tribe in engines(unit)]
    for unit in tribe_engines:
        requirement = BEAST_CORES.get(unit["id"])
        if requirement in ("summon", "beetle", "rally") and not (
            requirement in produces(card) and (requirement not in ("summon", "beetle") or matching)
        ):
            continue
        if requirement and (matching or (requirement == "deathrattle" and "trigger" in text and "deathrattle" in text)):
            return 4
    if tribe in engines(card) and any(tribe in races_of(unit) for unit in seen):
        return 4
    if tribe in mentions(card):
        return 3
    for unit in seen:
        for provider, receiver in ((card, unit), (unit, card)):
            if combo_events(provider, receiver) and (tribe in races_of(receiver) or tribe in races_of(provider)
                                     or tribe in ("Mixed", "Auto")):
                return 4 if tribe in engines(receiver) else 3
    if tribe == "Mixed":
        covered = set().union(*(races_of(unit) for unit in seen))
        return 3 if own_races - covered or "different bonus keyword" in text else 2
    if tribe == "Auto":
        return 2
    return (1 if tribe_engines else 2) if matching else 0


def same_card(card, units):
    return card is not None and any(unit and unit["id"] == card["id"] for unit in units)


def shop_cards(state, options=()):
    raw = state.get("shop")
    if not isinstance(raw, list):
        return None
    by_name = {option.name.casefold(): observed_minion(option) for option in options if option.kind == "buy"}
    return tuple(observed_card(value) or by_name.get((card_label(value) or "").casefold()) for value in raw)


def shop_gain(card):
    """Describe only acquisitions with a known Tavern scope, never arbitrary theft."""
    text = text_of(card)
    if not re.search(r"steal.*(?:tavern|shop)|偷取.*(?:酒馆|商店)", text):
        return None
    if re.search(r"(?:take|deal).*damage|costs? health|受到.*伤害|消耗.*生命|for each|每有", text):
        return None
    count = 2 if re.search(r"steal (?:the )?(?:2|two)\b|偷取.*2[张个]|偷取.*两[张个]", text) else 1
    mode = "all" if re.search(r"steal all|偷取.*所有", text) else "attack" if re.search(
        r"highest.attack|攻击力最高", text) else "tier" if re.search(r"highest.tier|等级最高", text) else "random"
    minions_only = bool(re.search(r"\bminions?\b|随从", text))
    races = {race for race in RACE_WORDS if re.search(rf"random (?:{RACE_WORDS[race]})\b", text) or
             re.search(rf"(?:随机|一[张个])[^。.]{{0,6}}{RACE_ZH[race]}", text)}
    return mode, count, minions_only, races


def unit_value(card, seen, board, tribe):
    if card["kind"] != "minion":
        return 5
    pair = sum(unit["id"] == card["id"] for unit in seen)
    if len(board) >= 7 and pair < 2 and synergy(card, seen, tribe) < 3:
        return 4  # A spare card can be sold, but does not improve this board immediately.
    return (8 + synergy(card, seen, tribe) * 6 + min(card["atk"] + card["hp"], 18)
            + (22 if pair >= 2 else 0) + (8 if engines(card) else 0))


def acquisition_score(card, shop, seen, board, hand, tribe, cost):
    spec = shop_gain(card)
    if spec is None or shop is None or not shop or any(unit is None for unit in shop):
        return None
    mode, count, minions_only, race_filter = spec
    pool = [unit for unit in shop if (not minions_only or unit["kind"] == "minion") and
            (not race_filter or race_filter & races_of(unit) or "ALL" in unit["races"])]
    if not pool:
        return None
    if mode == "all":
        count = len(pool)
    count = min(count, len(pool))
    if len(hand) + count > 10:
        return None
    if mode in ("attack", "tier"):
        field = "atk" if mode == "attack" else "tier"
        # Average equally ranked targets rather than inventing a deterministic tie break.
        ordered = sorted((unit[field] for unit in pool), reverse=True)
        cutoff = ordered[count - 1]
        above = [unit for unit in pool if unit[field] > cutoff]
        ties = [unit for unit in pool if unit[field] == cutoff]
        value = sum(unit_value(unit, seen, board, tribe) for unit in above)
        value += (count - len(above)) * sum(unit_value(unit, seen, board, tribe) for unit in ties) / len(ties)
    else:
        value = count * sum(unit_value(unit, seen, board, tribe) for unit in pool) / len(pool)
    if value <= cost * 4:
        return None
    return round(35 + value - cost * 3 + max(0, count * 3 - cost) * 6), f"获取商店牌：{count} 张，花 {cost} 金，按当前商店估值"


def compare_roster_changes(matchup, options, state):
    if matchup is None:
        return {}
    ours, enemy, tier, enemy_tier = matchup
    board = cards(state.get("board"))
    gold = int_field(state, "gold", 0, 30)
    if (board is None or gold is None or len(board) != len(ours) or not all(board)
            or tuple(recognized(minion) for minion in ours) != tuple(card["id"] for card in board)):
        return {}
    try:
        baseline = estimate(*matchup)
        if baseline is None:
            return {}
        improvements = {}
        hand = cards(state.get("hand")) or ()
        playable = {card["id"] for move in options if move.kind == "play"
                    and (card := lookup(move.name)) is not None}
        for option in options:
            if option.kind not in ("buy", "sell", "position"):
                continue
            card = lookup(option.name)
            if card is None or card["hp"] < 1:
                continue
            if option.kind == "buy" and len(ours) < 7 and option.cost is not None and option.cost <= gold:
                candidate = Minion(card["id"], card["atk"], card["hp"], False)
                odds = estimate((*ours, candidate), enemy, tier, enemy_tier)
                if odds:
                    improvements[option] = round(baseline[3] - odds[3], 1)
            elif option.kind == "position":
                src, dst = option.from_slot, option.to_slot
                if (src is None or dst is None or src == dst or not 0 <= src < len(ours)
                        or not 0 <= dst < len(ours) or board[src]["id"] != card["id"]):
                    continue
                arranged = list(ours)
                arranged.insert(dst, arranged.pop(src))
                odds = estimate(tuple(arranged), enemy, tier, enemy_tier)
                if odds:
                    improvements[option] = round(baseline[3] - odds[3] + (odds[0] - baseline[0]) / 30, 2)
            elif option.kind == "sell" and len(ours) == 7 and not engines(card):
                positions = [i for i, unit in enumerate(board) if unit and unit["id"] == card["id"]]
                if len(positions) != 1 or ours[positions[0]].golden:
                    continue
                pos = positions[0]
                gains = []
                for replacement in hand:
                    if not replacement or replacement["id"] not in playable or replacement["hp"] < 1:
                        continue
                    unit = Minion(replacement["id"], replacement["atk"], replacement["hp"], False)
                    odds = estimate((*ours[:pos], *ours[pos + 1:], unit), enemy, tier, enemy_tier)
                    if odds:
                        gains.append(baseline[3] - odds[3])
                if gains:
                    improvements[option] = max(gains)
        return improvements
    except (ImportError, ValueError, RuntimeError, KeyError):
        return {}


class RecruitStrategy:
    def __init__(self, preference="Auto"):
        self.preference = preference
        self.plan = None
        self.last_turn = 0
        self.previous_state = None
        self.attempts = {}
        self.last_ranked = ()
        self.projections = {}
        self.inspection_turn = None
        self.inspections = 0
        self.pending_purchase = None
        self.purchase_backlog = []

    def begin_recruit(self):
        """A visible combat-to-recruit transition resets per-round read limits."""
        self.inspection_turn = None
        self.inspections = 0
        self.attempts.clear()
        self.previous_state = None

    def sent(self, state, option):
        turn = state.get("turn")
        if turn != self.inspection_turn:
            self.inspection_turn, self.inspections = turn, 0
        if option.kind == "inspect":
            self.inspections += 1
        if option.kind == "buy":
            bought = observed_minion(option)
            hand = cards(state.get("hand")) if isinstance(state, dict) else None
            if bought and bought["kind"] == "minion":
                purchase = {
                    "id": bought["id"], "atk": bought["atk"], "hp": bought["hp"],
                    "hand_slot": len(hand) if hand is not None else None,
                    "age": 0, "anonymous": option.anonymous,
                }
                if self.pending_purchase is None:
                    self.pending_purchase = purchase
                else:
                    self.purchase_backlog.append(purchase)
        fingerprint = self.fingerprint(state)
        if fingerprint != self.previous_state:
            self.previous_state = fingerprint
            self.attempts.clear()
        key = self.action_key(option)
        self.attempts[key] = self.attempts.get(key, 0) + 1

    def confirmed(self, state, option):
        """Clear a buy-to-play obligation only after a fresh frame confirms play."""
        target = self.pending_purchase
        if not target or option.kind != "play":
            return
        played = observed_minion(option)
        board = cards(state.get("board")) if isinstance(state, dict) else None
        if not played or board is None:
            return
        on_board = any(unit and unit["kind"] == "minion" and (
            unit["id"] == target["id"] or target.get("anonymous") and
            unit["atk"] == target["atk"] and unit["hp"] == target["hp"]
        ) for unit in board)
        if on_board and (played["id"] == target["id"] or
                         target.get("anonymous") and
                         played["atk"] == target["atk"] and played["hp"] == target["hp"]):
            self.pending_purchase = self.purchase_backlog.pop(0) if self.purchase_backlog else None

    @staticmethod
    def action_key(option):
        # Ignore small variations in visual coordinates for the same control.
        label = (option.point[0] // 35, option.point[1] // 35) if option.kind == "inspect" and not option.name else option.name.casefold()
        return (option.kind, label, option.cost, option.from_slot, option.to_slot,
                option.target_name.casefold(), option.choice_type)

    def choose_tribe(self, seen, board, shop, tier, health):
        if self.preference != "Auto":
            return self.preference, False
        scores = {race: 0 for race in RACE_WORDS}
        for unit in seen:
            for race in races_of(unit):
                scores[race] += 2
            for race in engines(unit):
                scores[race] += 5
        counts = {race: sum(race in races_of(unit) for unit in board if unit) for race in RACE_WORDS}
        for unit in shop:
            if unit and health >= 24 and tier >= 3:
                for race in engines(unit):
                    if counts[race] >= 2:
                        scores[race] += 3
        old = self.plan.tribe if self.plan else "Auto"
        winner = max(scores, key=scores.__getitem__)
        if old in scores and scores[old] >= 3 and scores[winner] < scores[old] + 4:
            winner = old
        present = sum(count > 0 for count in counts.values())
        mixed_engine = any("different bonus keyword" in text_of(unit) or "different minion types" in text_of(unit)
                           or "each minion type" in text_of(unit) for unit in seen)
        if present >= 3 and mixed_engine and scores[winner] < 11:
            winner = "Mixed"
        elif scores[winner] < 6:
            winner = "Auto"
        return winner, old not in ("Auto", winner) and winner != "Auto"

    @staticmethod
    def fingerprint(state):
        return tuple(state.get(key) for key in ("turn", "gold", "tier", "effective_health", "board", "hand", "shop", "frozen", "board_count", "hand_count"))

    def decide(self, state, options, risk=None, goal="赢下对局", tempo=None, projections=None, turn_plans=None, advice=None):
        self.last_ranked = ()
        self.reasons = {}
        self.projections = projections or {}
        self.turn_plans = turn_plans or {}
        if isinstance(state, dict):
            free_choices = tuple(option for option in options
                                 if option.kind == "choice" and option.available and option.cost == 0
                                 and option.name and option.choice_type in ("discover", "confirm"))
            if free_choices:
                suggested = next((option for option in free_choices if advice is not None and
                                  option.observation_id == advice.option_id), None)
                if suggested is not None:
                    return suggested, "优先完成当前免费发现：" + suggested.name
                return safe_option(state, free_choices, self.preference, "完成当前免费发现")
            observed_options = options
            inspection_limit = 1 if zone_count(state, "board", 7) == 0 else 2
            if state.get("turn") == self.inspection_turn and self.inspections >= inspection_limit:
                options = tuple(option for option in options if option.kind != "inspect")
            affordable_minions = [option for option in options if option.kind == "buy" and
                (unit := observed_minion(option)) and unit["kind"] == "minion" and option.cost is not None and
                (int_field(state, "gold", 0, 100) or 0) >= option.cost]
            ready_hand = any(option.kind == "play" for option in options)
            urgent_body = (zone_count(state, "board", 7) == 0 or
                           (int_field(state, "seconds", 0, 120) is not None and int_field(state, "seconds", 0, 120) <= 20))
            if ready_hand or affordable_minions and urgent_body:
                options = tuple(option for option in options if option.kind != "inspect")
            if not options:
                fallback_options = tuple(option for option in observed_options if option.kind != "inspect")
                fallback, detail = safe_option(state, fallback_options, self.preference,
                                              "读牌次数已到上限，使用当前已确认的安全动作")
                if fallback is not None:
                    return fallback, detail
                return None, "读牌预算已用尽；请列出空牌名也能执行的 buy/play，保留槽位、攻血、费用和拖拽坐标"
        if not isinstance(state, dict):
            return safe_option({}, options, self.preference, "局面数据缺失")
        if self.previous_state == self.fingerprint(state):
            options = tuple(option for option in options if self.attempts.get(self.action_key(option), 0) < 2)
        own = cards(state.get("board"))
        hand = cards(state.get("hand"))
        health = int_field(state, "effective_health", 1, 100)
        tier = int_field(state, "tier", 1, 7)
        gold = int_field(state, "gold", 0, 30)
        turn = int_field(state, "turn", 1, 40)
        seconds = int_field(state, "seconds", 0, 120)
        if (own is None or len(own) > 7 or hand is None or None in (health, tier, gold, turn)
                or zone_count(state, "board", 7) != len(own) or zone_count(state, "hand", 10) != len(hand)):
            return safe_option(state, options, self.preference, "局面关键数据未读全")
        if turn < self.last_turn:
            return None, "回合信息早于已确认局面，重新观察"
        pending_slot = None
        if self.pending_purchase:
            target = self.pending_purchase
            exact = [slot for slot, candidate in enumerate(hand) if candidate and candidate["id"] == target["id"]]
            if len(exact) == 1:
                pending_slot = exact[0]
            if pending_slot is None and target.get("anonymous") and target["hand_slot"] is not None and target["hand_slot"] < len(hand):
                candidate = hand[target["hand_slot"]]
                if candidate and candidate["kind"] == "minion" and (
                        candidate["id"] == target["id"] or
                        candidate["atk"] == target["atk"] and candidate["hp"] == target["hp"]):
                    pending_slot = target["hand_slot"]
            if pending_slot is None and target.get("anonymous"):
                matches = [slot for slot, candidate in enumerate(hand) if candidate and
                           candidate["kind"] == "minion" and candidate["atk"] == target["atk"] and
                           candidate["hp"] == target["hp"]]
                if len(matches) == 1:
                    pending_slot = matches[0]
            target["age"] += 1
        self.last_turn = turn
        seen = [card for card in (*own, *hand) if card and card["kind"] == "minion"]
        shop = shop_cards(state, options)
        tribe, pivot = self.choose_tribe(seen, own, shop or (), tier, health)
        core = tuple(dict.fromkeys(card["id"] for card in seen if tribe in engines(card)))
        emergency = health <= 13 or (
            risk is not None and risk[0] >= 75 and risk[1] >= max(3, health / 3)
        )
        mode = "保血" if emergency else "转型" if pivot else "找核心" if core else "成型" if tribe != "Auto" else "拼战力"
        has_upgrade = any(option.kind == "upgrade" and option.cost is not None and option.cost <= gold for option in options)
        if (not emergency and (seconds is None or seconds >= 5) and tier <= 5
                and has_upgrade and not pivot and health >= 25
                and (turn == 2 or tier <= 4 and len(own) >= 4 and (not core or gold >= 8))):
            mode = "升本"
        self.plan = Plan(mode, tribe, core, f"{TRIBES[tribe]} · {mode} · T{turn} · {gold} 金 / {health} 血")
        from .economy import economy_scores
        economic = economy_scores(state, options, tribe, emergency)
        scored = []
        for option in options:
            score = self.score(option, mode, tribe, seen, own, hand, shop, gold, seconds,
                               (tempo or {}).get(option), state)
            if score is not None and option in economic and option.kind in ("buy", "refresh"):
                # Keep explicit triples/core/low-health simulation decisions above generic economics.
                card = observed_minion(option)
                protected = option.kind == "buy" and card and (tribe in engines(card) or
                    sum(unit["id"] == card["id"] for unit in seen) >= 2 or
                    emergency and (tempo or {}).get(option, 0) >= 1)
                if not protected:
                    score = economic[option][0]
                    self.reasons[option] = economic[option][1]
            route = self.turn_plans.get(option)
            if route is not None and route.gain > 8 and option.kind == "sell" and score is None:
                score = 70
            if advice is not None and advice.option_id == option.observation_id:
                from .tactics import admissible
                if admissible(option, state, self.turn_plans):
                    score = (score + 12) if score is not None else 58
                    self.reasons[option] = "模型局面分析：" + advice.reason
            if route is not None and score is not None:
                score += max(-24, min(24, round(route.gain / 3)))
                self.reasons[option] = " · ".join(filter(None, (self.reasons.get(option), route.summary)))
            projection = self.projections.get(option)
            if projection is not None and score is not None:
                score += max(-18, min(18, round(projection.gain / 2)))
                self.reasons[option] = " · ".join(filter(None, (self.reasons.get(option), projection.summary)))
            if score is not None:
                scored.append((score, option))
        # Buying does not justify an illegal play or destroying a better board.
        # Finish a known free play first; full-board sales retain normal evidence checks.
        if pending_slot is not None:
            pending_plays = [option for option in options if option.kind == "play" and
                             playable_from_hand(state, option) and
                             (option.from_slot == pending_slot or option.from_slot is None and
                              (played := observed_minion(option)) is not None and
                              played["id"] == hand[pending_slot]["id"])]
            if pending_plays:
                option = pending_plays[0]
                self.last_ranked = (("play", option.name, 140),) + self.last_ranked[:3]
                return option, f"{self.plan.summary} · 先将刚购买的随从从手牌拖上场"
            if len(own) < 7:
                return None, "刚购买的随从已在手牌；请补读该随从play候选的手牌坐标和场上落点"
        if not scored:
            self.last_ranked = ()
            return safe_option(state, options, tribe, f"{self.plan.summary} · 策略未评分")
        if max(scored, key=lambda item: item[0])[1].kind == "end":
            fallback, detail = safe_option(state, options, tribe, "尚有未评分候选")
            if fallback is not None and fallback.kind != "end":
                return fallback, detail
            if (detail.startswith("补读") and (seconds is None or seconds > 2)
                    and any(option.kind == "play" or option.kind == "buy" and
                            (option.cost is None or option.cost <= gold) for option in options)):
                return None, detail
        ranked = sorted(scored, key=lambda item: item[0], reverse=True)[:4]
        self.last_ranked = tuple((option.kind, option.name, score) for score, option in ranked)
        _, option = max(scored, key=lambda item: item[0])
        if option.kind == "end" and (seconds is None or seconds > 2):
            power = state.get("hero_power")
            if (isinstance(power, dict) and power.get("available") is True and
                    power.get("uses_remaining") != 0 and "hero_power" not in state.get("stale_fields", []) and
                    int_field(power, "cost", 0, 30) is not None and power["cost"] <= gold and
                    not any(move.kind == "power" for move in options)):
                return None, "结束前发现尚未枚举的可用英雄技能；请补读技能效果、按钮及目标，先比较本回合收益"
        if option.kind in ("refresh", "end") and (seconds is None or seconds > 4):
            unread_active = [unit for unit in own if unit and re.search(r"activate|发动|激活", text_of(unit))
                             and not any(move.kind == "activate" and (observed_minion(move) or {}).get("id") == unit["id"] for move in options)]
            if unread_active and state.get("activations_checked") is not True:
                return None, "补读场上发动技能的费用和可用状态（activations_checked），然后列出 activate 候选"
        delta = (tempo or {}).get(option)
        explanation = f" · 预计少掉 {delta:.1f} 血" if delta is not None and delta >= 1 and option.kind != "position" else ""
        card = (observed_minion(option) or support_card(option.name)) if option.name else None
        name = (card["name_zh"] or card["name"]) if card else option.name
        label = " ".join(filter(None, (ACTION_NAMES[option.kind], name)))
        why = self.reasons.get(option)
        explanation += " · " + why if why else ""
        return option, f"{self.plan.summary} · {label}{explanation}"

    def score(self, option, mode, tribe, seen, board, hand, shop, gold, seconds, evidence, state):
        kind = option.kind
        card = (observed_minion(option) or support_card(option.name)) if option.name else None
        source = board if kind == "activate" else hand if kind in ("play", "spell", "magnetize") else shop if kind == "buy" else ()
        card = next((unit for unit in source or () if card and unit and unit["id"] == card["id"]), card)
        critical = mode == "保血"
        urgent = seconds is not None and seconds <= 4
        if kind == "inspect":
            return 102 if not urgent and option.cost == 0 else None
        if kind == "choice":
            if option.choice_type == "discover":
                return 110 + (synergy(card, seen, tribe) * 5 + min(card["tier"], 7) if card else 0)
            return 109 if option.choice_type == "confirm" else None
        if kind == "end":
            return 20 if urgent else 2
        if kind in ("buy", "upgrade", "refresh", "power", "activate") and (
            option.cost is None or option.cost > gold
        ):
            return None
        if kind == "upgrade":
            if urgent:
                return None
            return 80 if mode == "升本" else 23 if not critical and (int_field(state, "tier", 1, 7) or 7) < 6 else None
        if kind == "play":
            return 96 if playable_from_hand(state, option) else None
        if kind == "magnetize":
            target = board[option.to_slot] if option.to_slot is not None and option.to_slot < len(board) else None
            if (not card or not same_card(card, hand) or option.destination is None or
                    "magnetic" not in produces(card) or not target or
                    not ({"MECHANICAL", "ALL"} & set(target["races"]))):
                return None
            return 94 + min(12, (card["atk"] + card["hp"]) // 4)
        if kind in ("power", "spell", "activate"):
            result = self.support_score(option, card, board, hand, gold, critical, shop, tribe, state=state)
            if isinstance(result, tuple):
                self.reasons[option] = result[1]
                return result[0]
            return result
        if kind == "position":
            return 31 if not urgent and evidence is not None and evidence >= 0.8 else None
        if kind == "sell":
            return 84 if not urgent and len(board) == 7 and evidence is not None and evidence >= (1 if critical else 2) else None
        if kind == "buy":
            if urgent or not card or (not option.anonymous and shop is not None and not any(unit and unit["id"] == card["id"] for unit in shop)
                    and not any(card_label(item) and card_label(item).casefold() == option.name.casefold()
                                for item in state.get("shop", ()))):
                return None
            if card["kind"] == "spell":
                if len(hand) >= 10:
                    return None
                value = self.support_score(option, card, board, (*hand, card), gold, critical, shop, tribe)
                if isinstance(value, tuple):
                    self.reasons[option] = value[1]
                    return value[0] - 4
                return value - 4 if value is not None else None
            count = sum(other["id"] == card["id"] for other in seen)
            triple = count >= 2 and card.get("golden_id")
            fit = synergy(card, seen, tribe)
            power = card["atk"] + card["hp"]
            if len(hand) == 10 and not triple:
                return None
            if triple:
                return 90
            if fit <= 1 and tribe not in ("Auto", "Mixed"):
                if critical and len(board) < 7 and evidence is not None and evidence >= 1.0:
                    return 28 + min(round(evidence * 3), 24)
                if not self.plan.core and len(board) <= 1 and len(hand) == 0 and card["tier"] <= 2:
                    return 24 + min(power, 9)
                return None
            if tribe in engines(card):
                return 65 + fit * 3
            tempo_bonus = min(24, max(-18, round(evidence * 5))) if evidence is not None else 0
            return 32 + fit * (6 if critical else 8) + min(power, 18) + tempo_bonus
        if kind == "refresh":
            if urgent or len(hand) >= 10:
                return None
            wanted = shop and any(unit and (synergy(unit, seen, tribe) >= 4 or sum(
                other["id"] == unit["id"] for other in seen) >= 2) for unit in shop)
            if wanted and (state.get("frozen") is True or gold < 3):
                return None
            self.reasons[option] = "普通金币不结转，利用余钱找下轮目标" if gold <= 2 else "当前候选收益不足，刷新找配合"
            return 27 if gold >= option.cost + 3 else 12
        if kind == "freeze" and state.get("frozen") is False and not urgent:
            if shop and any(unit and (synergy(unit, seen, tribe) >= 4 or sum(
                    other["id"] == unit["id"] for other in seen) >= 2) for unit in shop) and gold < 3:
                return 24
        return None

    def support_score(self, option, card, board, hand, gold, critical, shop=None, tribe="Auto", state=None):
        if not card or option.cost is None or option.cost > gold:
            return None
        kind = option.kind
        if kind == "power" and card["kind"] != "hero_power":
            return None
        if kind == "power" and isinstance(state, dict):
            power = state.get("hero_power")
            if "hero_power" in state.get("stale_fields", []):
                return None
            if isinstance(power, dict) and (power.get("available") is False or
                    power.get("uses_remaining") == 0):
                return None
        if kind == "spell" and (card["kind"] != "spell" or not same_card(card, hand)):
            return None
        if kind == "activate" and (not same_card(card, board) or not re.search(r"activate|发动|激活", text_of(card))):
            return None
        if kind in ("power", "buy") and len(hand) >= 10 and re.search(r"\b(?:get|add)\b", text_of(card)):
            return None
        text = text_of(card)
        if re.search(r"\b(?:destroy|sell|replace|swap|random enemy|costs health|take\s+\d*\s*damage)\b|受到.*伤害|消耗.*生命|摧毁|替换|交换", text):
            return None
        if kind == "power" and re.match(r"(?:passive|after\b|whenever\b|at the (?:start|end)\b|被动)", text):
            return None
        if shop_gain(card):
            seen = [unit for unit in (*board, *hand) if unit and unit["kind"] == "minion"]
            # Buying the spell consumes one hand slot until it is cast.
            remaining = tuple(unit for index, unit in enumerate(hand) if index != next(
                (i for i, value in enumerate(hand) if value and value["id"] == card["id"]), -1)) if kind in ("spell", "buy") else hand
            return acquisition_score(card, shop, seen, board, remaining, tribe, option.cost)
        target = next((unit for unit in board if unit and (unit["id"] == option.target_name or
                      unit["name"].casefold() == option.target_name.casefold() or
                      unit["name_zh"].casefold() == option.target_name.casefold())), None)
        targeted = bool(re.search(r"\b(?:give (?:a|an|another) (?!random)|choose (?:a|an)|on (?:a|an)|target (?:a|an))\b|使一个|使一[张个].*随从|选择一个", text))
        if targeted and (not target or
                         mentions(card) and not mentions(card) & races_of(target)):
            return None
        if kind in ("spell", "activate") and targeted and option.destination is None:
            return None
        if kind == "power" and targeted:
            # Targeted Battlegrounds powers require two observed clicks: the
            # power button followed by the explicitly identified target.
            if option.destination is None:
                return None
            stats = re.search(r"\+(\d+)\s*/\s*\+(\d+)", text)
            value = min(24, (int(stats[1]) + int(stats[2])) * 3) if stats else 8
            value += min(12, len(combo_events(card, target)) * 4)
            score = 68 + value - option.cost * 7
            if gold - option.cost < 3 and option.cost > 0:
                score -= 12
            return score, f"技能时机：对已识别目标生效，花费后剩 {gold - option.cost} 金"
        if re.search(r"(?:gain|give|get).*\bgold\b|(?:获得|获取).*铸币|(?:获得|获取).*金币", text):
            amount = re.search(r"(?:gain|get)\s+(\d+)\s+gold|(?:获得|获取)\s*(\d+)\s*(?:枚|个)?金币", text)
            if amount and int(next(group for group in amount.groups() if group)) <= option.cost:
                return None
            return (86 if option.cost == 0 else 55), "经济效果：先获取本回合可用资源"
        if re.search(r"\b(?:gain|give|get|summon|buff|trigger)\b|获得|使.*获得|召唤|触发|获取", text):
            if re.search(r"\bsummon\b|召唤", text) and len(board) >= 7:
                return None
            if not board and not re.search(r"\b(?:summon|get|add)\b|召唤|获取|置入", text):
                return None
            links = tuple(event for unit in board if unit for event in combo_events(card, unit))
            if kind == "power":
                base = 76 if option.cost == 0 else 68 if critical else 63
                if option.cost and gold - option.cost < 3:
                    base -= 14  # Preserve a buy/roll breakpoint when the power can wait.
                return base + min(12, len(links) * 4), (
                    "英雄技能时机：当前有可受益阵容，先处理高价值买牌后再用剩余金币" if option.cost else
                    "免费英雄技能：当前有可受益阵容，回合结束前使用")
            return (88 if option.cost == 0 else 66 if critical else 49) + min(12, len(links) * 4), (
                "、".join(dict.fromkeys(links)) if links else "利用当前资源获取增益")
        projection = self.projections.get(option)
        if projection is not None and projection.gain > 0:
            return 50, "该效果已通过本地机制试算"
        return None
