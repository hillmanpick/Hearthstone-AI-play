import re
from pathlib import Path


ENTITY = re.compile(r"\bid=(\d+)\b")
CARD = re.compile(r"\bcardId=([A-Za-z0-9_]+)\b", re.I)
CREATE = re.compile(r"FULL_ENTITY - Creating ID=(\d+) CardID=([A-Za-z0-9_]*)")
UPDATE = re.compile(r"(?:SHOW|CHANGE)_ENTITY - Updating Entity=(.*?) CardID=([A-Za-z0-9_]*)")
CHANGE = re.compile(r"TAG_CHANGE Entity=(.*?) tag=(\w+) value=(\w+)")
TAG = re.compile(r"^\s+tag=(\w+) value=(\w+)")
TAGS = {"CONTROLLER", "ZONE", "ZONE_POSITION", "ATK", "HEALTH", "CARDTYPE", "DAMAGE", "PREMIUM",
        "TAUNT", "DIVINE_SHIELD", "REBORN", "WINDFURY", "VENOMOUS", "BACON_RESILIENT",
        "SCRIPT_DATA_NUM_1", "SCRIPT_DATA_NUM_2", "SCRIPT_DATA_NUM_3", "NUM_TURNS_IN_PLAY",
        "BACON_ACTIVATE_USED", "RESOURCES", "RESOURCES_USED", "PLAYER_ID", "TECH_LEVEL", "ARMOR"}


class PowerLog:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = None
        self.offset = 0
        self.remainder = b""
        self.entities = {}
        self.entity = None
        self.caught_up = True
        self.game_epoch = 0

    def reset(self):
        self.entities.clear()
        self.entity = None
        self.game_epoch += 1

    @staticmethod
    def entity_id(value):
        if value.isdecimal():
            return int(value)
        match = ENTITY.search(value)
        return int(match[1]) if match else None

    def feed(self, line):
        if "DebugPrintPower()" not in line:
            return
        content = line.partition("DebugPrintPower()")[2].removeprefix(" - ")
        if content.strip() == "CREATE_GAME":
            self.reset()
            return
        match = CHANGE.search(content)
        if match:
            entity, tag, value = match.groups()
            key = self.entity_id(entity)
            self.entity = None
            if key is not None and tag in TAGS:
                item = self.entities.setdefault(key, {})
                item[tag] = value
                card = CARD.search(entity)
                if card:
                    item.setdefault("card", card[1])
            return
        match = CREATE.search(content) or UPDATE.search(content)
        if match:
            entity, card = match.groups()
            self.entity = self.entity_id(entity)
            if self.entity is not None:
                item = self.entities.setdefault(self.entity, {})
                if card:
                    item["card"] = card
            return
        match = TAG.match(content)
        if self.entity is not None and match and match[1] in TAGS:
            self.entities[self.entity][match[1]] = match[2]
        elif not match:
            self.entity = None

    def poll(self):
        try:
            dirs = sorted(self.folder.glob("Hearthstone_*"), reverse=True)
            path = dirs[0] / "Power.log" if dirs else None
            if path is None or not path.is_file():
                return
            size = path.stat().st_size
            if path != self.path or size < self.offset:
                self.path, self.offset, self.remainder = path, 0, b""
                self.reset()
            if size <= self.offset:
                self.caught_up = True
                return
            with path.open("rb") as stream:
                stream.seek(self.offset)
                chunk = stream.read(1_048_576)
                self.offset = stream.tell()
            self.caught_up = self.offset >= size
            lines = (self.remainder + chunk).split(b"\n")
            self.remainder = lines.pop()
            for line in lines:
                self.feed(line.decode("utf-8", errors="replace"))
        except OSError:
            return

    def corroborated_cards(self, visible_ids):
        if not visible_ids or not self.caught_up:
            return {}
        groups = {}
        for item in self.entities.values():
            if item.get("ZONE") != "PLAY" or item.get("CARDTYPE") != "MINION":
                continue
            try:
                owner = int(item["CONTROLLER"])
                position = int(item["ZONE_POSITION"])
                card = item["card"]
                stats = (int(item["ATK"]), int(item["HEALTH"]) - int(item.get("DAMAGE", "0")))
            except (KeyError, ValueError):
                continue
            groups.setdefault(owner, {})[position] = (card, stats)
        matches = []
        for group in groups.values():
            ordered = [group[pos] for pos in sorted(group)]
            if [card for card, _ in ordered] == visible_ids:
                matches.append(dict(enumerate((stats for _, stats in ordered))))
        return matches[0] if len(matches) == 1 else {}

    def visible_board(self, visible_ids):
        """Compatibility wrapper for the visible-play-zone reconciliation."""
        return self.visible_zone(visible_ids, "PLAY")

    def action_snapshot(self):
        """Cheap immutable entity-zone checkpoint taken immediately before input."""
        if not self.caught_up:
            return None
        result = {}
        for entity, item in self.entities.items():
            try:
                if item.get("CARDTYPE") != "MINION" or not item.get("card"):
                    continue
                result[entity] = {"card": item["card"], "zone": item["ZONE"],
                                  "controller": int(item["CONTROLLER"]),
                                  "position": int(item["ZONE_POSITION"])}
            except (KeyError, ValueError):
                continue
        return {"epoch": self.game_epoch, "entities": result}

    def confirm_transition(self, before, kind, card_id=None, slot=None, source_entity=None):
        """Confirm a card-zone move from fresh log deltas; never infer from mouse send."""
        if (not isinstance(before, dict) or not self.caught_up or
                before.get("epoch") != self.game_epoch or not isinstance(card_id, str) or not card_id):
            return False
        after = self.action_snapshot()
        if after is None:
            return False
        transition = {"buy": ("SHOP", {"HAND"}),
                      "play": ("HAND", {"PLAY"}),
                      "magnetize": ("HAND", {"PLAY"}),
                      "sell": ("PLAY", {"GRAVEYARD", "REMOVEDFROMGAME"})}.get(kind)
        if not transition:
            return False
        source_zone, target_zones = transition
        positions = set()
        if type(slot) is int and slot >= 0:
            positions.add(slot + 1)
        sources = before.get("entities")
        if not isinstance(sources, dict):
            return False
        # Real BG shops commonly use Bob's PLAY zone. Only an entity explicitly
        # matched to the visible shop may be interpreted as that source zone.
        source_zones = {source_zone}
        if kind == "buy" and type(source_entity) is int:
            source_zones.add("PLAY")
        candidates = [(entity, item) for entity, item in sources.items()
                      if item["zone"] in source_zones and item["card"] == card_id
                      and (not positions or item["position"] in positions)
                      and (source_entity is None or entity == source_entity)]
        if len(candidates) != 1:
            return False
        entity, old = candidates[0]
        new = after["entities"].get(entity)
        if not new or new["card"] != old["card"] or new["zone"] not in target_zones:
            return False
        return kind == "buy" or old["controller"] == new["controller"]

    def visible_zone(self, visible_ids, zone):
        """Reconcile only a uniquely matching, already-visible minion zone.

        The screenshot remains the authority for which cards are visible. Log data
        can enrich their exact entities/stats only when one controller's complete
        ordered zone matches the observed IDs; incomplete/stale/ambiguous logs are
        deliberately ignored.
        """
        if zone not in {"PLAY", "HAND", "SHOP"} or not self.caught_up:
            return None
        if not isinstance(visible_ids, list) or not visible_ids or any(
                not isinstance(card, str) or not card for card in visible_ids):
            return None
        groups = {}
        for entity, item in self.entities.items():
            physical_zones = {"SHOP", "PLAY"} if zone == "SHOP" else {zone}
            if item.get("ZONE") not in physical_zones or item.get("CARDTYPE") != "MINION":
                continue
            try:
                owner, position = int(item["CONTROLLER"]), int(item["ZONE_POSITION"])
            except (ValueError, KeyError):
                continue
            if position <= 0:
                continue
            groups.setdefault((owner, item["ZONE"]), []).append((position, entity, item))
        matches = [sorted(group) for group in groups.values()
                   if len(group) == len(visible_ids) and len({p for p, _, _ in group}) == len(group)
                   and [item.get("card") for _, _, item in sorted(group)] == visible_ids]
        if zone == "SHOP":
            explicit = [group for group in matches if all(item["ZONE"] == "SHOP" for _, _, item in group)]
            if explicit:
                matches = explicit
        if len(matches) != 1:
            return None
        rows = []
        for position, entity, item in matches[0]:
            try:
                rows.append({"id": item["card"], "entity_id": entity,
                             "atk": int(item["ATK"]), "hp": int(item["HEALTH"]) - int(item.get("DAMAGE", "0")),
                             "golden": item.get("PREMIUM") == "1",
                             "keywords": [tag for tag in ("TAUNT", "DIVINE_SHIELD", "REBORN", "WINDFURY", "VENOMOUS", "BACON_RESILIENT") if item.get(tag) == "1"],
                             # Raw script counters have no universal semantic mapping.
                             "log_counters": {tag: value for tag, value in item.items() if tag.startswith("SCRIPT_DATA_NUM_")},
                             "source": "matched_power_log", "zone": item["ZONE"],
                             "controller": int(item["CONTROLLER"])})
            except (ValueError, KeyError):
                return None
        return rows
