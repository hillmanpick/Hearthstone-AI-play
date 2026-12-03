"""Read *new* local HDT diagnostic output, never credentials or network traffic.

No HDT binaries are copied. Results are usable only after both ordered boards
and the turn match a visible pre-attack observation from the current session.
"""
import os
import re
from pathlib import Path
from time import monotonic

COMBAT = re.compile(r"StartCombat >> ([0-9a-f-]{36})_(\d+)\s*$", re.I)
UNIT = re.compile(r"^\[(.+?) (\d+)/(\d+)(?:, (.*))?\]$")
ODDS = re.compile(r"WinRate=([\d.]+)%.*?TieRate=([\d.]+)%.*?LossRate=([\d.]+)%")


def canonical(value):
    from .recruit import lookup
    card = lookup(value)
    return (card.get("name") if card else value).strip().casefold()


def signature(board):
    return tuple((canonical(m["name"]), m["atk"], m["hp"], m.get("golden") is True) for m in board)


class HDTBridge:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else Path(os.environ.get("APPDATA", Path.home())) / "HearthstoneDeckTracker" / "Logs"
        self.path = None
        self.offset = 0
        self.remainder = b""
        self.combat = None
        self.block = None
        self.side = None
        self.result = None
        self.input_complete = False
        self.sides_seen = set()
        self.status = "等待 HDT / Bob’s Buddy 的本场新结果"
        self.prime()

    def files(self):
        try:
            return sorted(self.folder.glob("hdt_log*.txt"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        except OSError:
            return []

    def prime(self):
        files = self.files()
        if files:
            self.path = files[0]
            self.offset = self.path.stat().st_size
            self.remainder = b""
        else:
            self.status = "未找到 HDT 日志，请运行 Hearthstone Deck Tracker"

    def poll(self):
        files = self.files()
        if not files:
            return
        path = files[0]
        try:
            size = path.stat().st_size
            if path != self.path or size < self.offset:
                self.path, self.offset, self.remainder = path, 0, b""
                self.combat = self.block = self.result = None
                self.side = None
            with path.open("rb") as stream:
                stream.seek(self.offset)
                chunk = stream.read(262144)
                self.offset = stream.tell()
            lines = (self.remainder + chunk).split(b"\n")
            self.remainder = lines.pop()[-32768:]
            for line in lines:
                self.feed(line.decode("utf-8", errors="replace").rstrip("\r"))
        except OSError:
            self.status = "HDT 日志暂时不可读，稍后自动重试"

    def feed(self, line):
        if "BobsBuddyInvoker." not in line:
            return
        match = COMBAT.search(line)
        if match:
            self.combat = (match[1], int(match[2]))
            self.block = self.result = None
            self.side = None
            self.input_complete = False
            self.sides_seen = set()
            self.status = f"HDT 正在准备第 {match[2]} 回合模拟"
            return
        if "StartShoppingAsync >>" in line:
            self.combat = None
            self.block = None
            return
        if self.combat is None:
            return
        text = line.partition(" >> ")[2]
        if "----- Simulation Input -----" in text:
            self.block = {"game_id": self.combat[0], "turn": self.combat[1], "my_board": [], "enemy_board": [],
                          "iterations": None, "received_at": monotonic()}
            self.side = None
            self.input_complete = False
            self.sides_seen = set()
        elif self.block is not None:
            if text.startswith("Player:"):
                self.side = "my_board"
                self.sides_seen.add(self.side)
                found = re.search(r"heroPower=([\w_]+)", text)
                if found:
                    self.block["my_hero_power"] = found[1]
            elif text.startswith("Opponent:"):
                self.side = "enemy_board"
                self.sides_seen.add(self.side)
                found = re.search(r"heroPower=([\w_]+)", text)
                if found:
                    self.block["enemy_hero_power"] = found[1]
            elif text.startswith("----- End of Input"):
                self.side = None
                self.input_complete = len(self.sides_seen) == 2
            elif self.side and (unit := UNIT.fullmatch(text)):
                extras = (unit[4] or "").split(", ")
                if len(self.block[self.side]) < 7:
                    self.block[self.side].append({"name": unit[1], "atk": int(unit[2]), "hp": int(unit[3]),
                                                   "golden": "G" in extras, "effects": unit[4] or ""})
            elif "Iterations=" in text:
                found = re.search(r"Iterations=(\d+)", text)
                if found:
                    self.block["iterations"] = int(found[1])
            elif (rates := ODDS.search(text)):
                values = [float(n) for n in rates.groups()]
                if self.input_complete and all(0 <= n <= 100 for n in values) and abs(sum(values) - 100) <= 1:
                    self.result = {**self.block, "win": values[0], "tie": values[1], "loss": values[2],
                                   "source": "HDT / Bob’s Buddy", "received_at": monotonic()}
                    self.status = "HDT 已输出模拟结果，等待双方开战阵容核对"
            elif "Exception" in text or "unsupported" in text.lower():
                self.result = None
                self.status = "HDT 模拟不可用，等待下一场有效结果"

    def current(self):
        if (self.result and self.combat == (self.result["game_id"], self.result["turn"])
                and monotonic() - self.result["received_at"] <= 100):
            return {k: v for k, v in self.result.items() if k != "received_at"}
        return None

    def match(self, info, phase):
        result = self.result
        if (phase != "combat" or not result or not isinstance(info, dict)
                or info.get("before_attacks") is not True or info.get("turn") != result["turn"]
                or monotonic() - result["received_at"] > 100):
            return None
        try:
            if (signature(info["my_board"]) != signature(result["my_board"])
                    or signature(info["enemy_board"]) != signature(result["enemy_board"])):
                return None
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        return {k: v for k, v in result.items() if k != "received_at"}


def describe_odds(result):
    return (f"HDT / Bob’s Buddy · T{result['turn']} · 胜 {result['win']:g}% / 平 {result['tie']:g}% / "
            f"负 {result['loss']:g}% · {result.get('iterations') or '未知'} 次模拟 · "
            + ("画面已核对" if result.get("verification") == "visible_boards_matched" else "HDT同场输入/输出"))
