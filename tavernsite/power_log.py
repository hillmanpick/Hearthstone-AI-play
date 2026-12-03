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

    def reset(self):
        self.entities.clear()
        self.entity = None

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
        """Bind only a unique board already visible; never expose hidden enemy hand."""
        if not self.caught_up:
            return None
        groups = {}
        for entity, item in self.entities.items():
            if item.get("ZONE") != "PLAY" or item.get("CARDTYPE") != "MINION":
                continue
            try:
                owner, position = int(item["CONTROLLER"]), int(item["ZONE_POSITION"])
            except (ValueError, KeyError):
                continue
            groups.setdefault(owner, []).append((position, entity, item))
        matches = [sorted(group) for group in groups.values()
                   if [item.get("card") for _, _, item in sorted(group)] == visible_ids]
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
                             "source": "matched_power_log"})
            except (ValueError, KeyError):
                return None
        return rows
