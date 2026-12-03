"""Agent-managed local simulator. No HDT process or HDT log file is involved."""
import atexit
import json
import os
import queue
import subprocess
from copy import deepcopy
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from .catalog import status as catalog_status
from .recruit import lookup

KEYWORDS = {"嘲讽": "TAUNT", "圣盾": "DIVINE_SHIELD", "复生": "REBORN", "风怒": "WINDFURY",
            "烈毒": "VENOMOUS", "剧毒": "POISONOUS", "坚韧": "BACON_RESILIENT", "潜行": "STEALTH"}


def engine_directory():
    root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "HearthstoneDeckTracker"
    folders = [p for p in root.glob("app-*") if all((p / file).is_file() for file in
                ("BobsBuddy.dll", "BobsBuddy.Common.dll", "HearthDb.dll"))]
    def version(path):
        try:
            return tuple(int(n) for n in path.name.removeprefix("app-").split("."))
        except ValueError:
            return ()
    return max(folders, key=version) if folders else None


def combat_signature(info):
    return json.dumps(info, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def minion_payload(unit):
    if not isinstance(unit, dict):
        raise ValueError("随从数据不完整")
    card = lookup(unit.get("id") or unit.get("name", ""))
    if not card or card["kind"] != "minion":
        raise ValueError("存在未识别随从，等待补读卡牌")
    if (type(unit.get("atk")) is not int or type(unit.get("hp")) is not int
            or not 0 <= unit["atk"] <= 1000000 or not 1 <= unit["hp"] <= 1000000):
        raise ValueError("随从攻血未读清")
    result = {key: deepcopy(unit[key]) for key in ("atk", "hp", "golden", "entity_id", "log_counters", "enchantments") if key in unit}
    result["id"] = card["id"]
    result["keywords"] = [KEYWORDS.get(k, k.upper()) for k in unit.get("keywords", []) if isinstance(k, str)]
    return result


def build_payload(info):
    actual = isinstance(info, dict) and info.get("before_attacks") is True
    historical = isinstance(info, dict) and info.get("source_type") == "historical_opponent_snapshot"
    if not (actual or historical):
        raise ValueError("仅计算已读清的攻击前阵容或最近两回合内见过的对手")
    turn = info.get("turn")
    if type(turn) is not int or not 1 <= turn <= 60:
        raise ValueError("回合未读清")
    warnings = []
    payload = {"turn": turn, "iterations": 2500 if historical else 4000,
               "budget_ms": 650 if historical else 900}
    races = info.get("available_races")
    if not isinstance(races, list) or not races:
        warnings.append("可用种族未完整读取，随机召唤牌池可能有偏差")
        races = ["BEAST", "DEMON", "DRAGON", "ELEMENTAL", "MECHANICAL", "MURLOC", "NAGA", "PIRATE", "QUILBOAR", "UNDEAD"]
    payload["available_races"] = races
    for prefix, target in (("my", "player"), ("enemy", "opponent")):
        board = info.get(prefix + "_board")
        if not isinstance(board, list) or len(board) > 7:
            raise ValueError("双方开战阵容未读清")
        tier = info.get(prefix + "_tier")
        if type(tier) is not int or not 1 <= tier <= 7:
            raise ValueError("双方酒馆等级未读清")
        player = {"tier": tier, "board": [minion_payload(unit) for unit in board],
                  "health": info.get(prefix + "_health") or 40, "counters": info.get(prefix + "_counters") or {}}
        if any(not isinstance(unit.get("keywords"), list) for unit in board):
            warnings.append(("己方" if prefix == "my" else "对手") + "部分关键词未完整读取")
        if any(unit.get("enchantments") for unit in board):
            warnings.append("附魔与场上光环可能重复计入可见属性，需按实际战斗校验")
        powers = info.get(prefix + "_hero_powers")
        if not isinstance(powers, list):
            warnings.append(("己方" if prefix == "my" else "对手") + "英雄技能未完整读取")
            powers = []
        resolved_powers = []
        for power in powers:
            if not isinstance(power, dict):
                warnings.append("英雄技能格式不完整")
                continue
            definition = lookup(power.get("id") or power.get("name", ""))
            if not definition or definition["kind"] != "hero_power":
                warnings.append("存在未识别英雄技能")
                continue
            resolved_powers.append({**power, "id": definition["id"]})
        player["hero_powers"] = resolved_powers
        if any(info.get(prefix + "_" + key) for key in ("trinkets", "quests", "objectives", "hand")):
            warnings.append("饰品、任务、手牌或额外目标未完整映射")
        if info.get(prefix + "_context_complete") is not True:
            warnings.append(("己方" if prefix == "my" else "对手") + "成长计数与额外效果可能缺失")
        payload[target] = player
    return payload, warnings


def describe_odds(result):
    kind = "近似胜率" if result.get("approximate") else "模拟胜率"
    return (f"内置计算 · T{result['turn']} · {kind} · 胜 {result['win']:g}% / 平 {result['tie']:g}% / "
            f"负 {result['loss']:g}% · {result['iterations']} 次 · {result['duration_ms']} ms")


class CombatEngine:
    def __init__(self, *, autostart=True):
        self.status = "正在初始化内置战斗计算（无需启动 HDT）"
        self.metadata = None
        self.result = None
        self.signature = None
        self.pending = False
        self.process = None
        self.jobs = queue.Queue(maxsize=1)
        self.replies = queue.SimpleQueue()
        self.closed = Event()
        self.responses = queue.Queue()
        self.thread = Thread(target=self._run, name="agent-combat", daemon=True)
        self.started = False
        if autostart:
            self.start()
        atexit.register(self.close)

    def start(self):
        if not self.started and not self.closed.is_set():
            self.started = True
            self.thread.start()

    def _start(self):
        folder = engine_directory()
        worker = Path(__file__).with_name("data") / "CombatWorker.exe"
        if not folder or not worker.is_file():
            raise ValueError("未找到本地战斗库或计算组件；无需运行 HDT，但需保留已安装的战斗库")
        self.responses = queue.Queue()
        self.process = subprocess.Popen([str(worker), str(folder), str(os.getpid())], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        process, responses = self.process, self.responses
        def read():
            try:
                for line in process.stdout:
                    if len(line) <= 1048576:
                        responses.put(json.loads(line.lstrip("\ufeff")))
            except (OSError, ValueError):
                pass
            responses.put(None)
        Thread(target=read, name="combat-output", daemon=True).start()
        metadata = self._exchange({"command": "probe"})
        self.metadata = metadata
        if not metadata.get("ok"):
            raise ValueError("本地战斗库加载失败")
        self._check_version()
        self.status = f"内置计算已就绪 · Bob’s Buddy {metadata['engine_version']} · 无需启动 HDT"

    def _check_version(self):
        current = catalog_status()
        metadata = self.metadata
        if int(metadata["card_build"]) != current["build"]:
            raise ValueError(f"战斗库 Build {metadata['card_build']} 与当前牌库 {current['build']} 不同，停止胜率计算")
        if current["client_version"] and current["client_version"].split(".")[:2] != metadata["game_version"].split(".")[:2]:
            raise ValueError("战斗库与游戏客户端版本不同，停止胜率计算")

    def _exchange(self, payload):
        request_id = uuid4().hex
        self.process.stdin.write(json.dumps({**payload, "request_id": request_id}, ensure_ascii=True) + "\n")
        self.process.stdin.flush()
        response = self.responses.get(timeout=15)
        if not response or response.get("request_id") != request_id:
            raise ValueError("内置计算进程未返回匹配结果")
        return response["result"]

    def _run(self):
        try:
            self._start()
        except Exception as exc:
            self.status = str(exc) if isinstance(exc, ValueError) else "内置计算初始化失败"
            self._terminate()
        while not self.closed.is_set():
            try:
                job = self.jobs.get(timeout=.3)
            except queue.Empty:
                continue
            info, signature = job
            try:
                if not self.process or self.process.poll() is not None:
                    self._start()
                self._check_version()
                payload, warnings = build_payload(info)
                self.status = f"正在本地模拟 T{info['turn']} 战斗"
                result = self._exchange(payload)
                if not result.get("ok"):
                    raise ValueError("本场计算失败：" + str(result.get("detail", "机制不受支持")))
                warnings.extend(result.get("warnings") or [])
                result.update(turn=info["turn"], opponent=info.get("opponent", "未知对手"),
                              source="Agent 内置 Bob’s Buddy",
                              verification="historical_snapshot" if info.get("source_type") == "historical_opponent_snapshot" else "visible_boards_matched",
                              warnings=list(dict.fromkeys(warnings)), approximate=bool(warnings),
                              source_type=info.get("source_type", "observed_battle"), source_turn=info.get("source_turn"),
                              my_board=info["my_board"], enemy_board=info["enemy_board"], signature=signature)
                self.replies.put((signature, result, ""))
            except Exception as exc:
                error = str(exc) if isinstance(exc, ValueError) else "内置战斗计算失败，稍后重试"
                if isinstance(exc, (queue.Empty, OSError, BrokenPipeError)):
                    self._terminate()
                self.replies.put((signature, None, error))
            finally:
                self.pending = not self.jobs.empty()

    def submit(self, info):
        self.start()
        try:
            build_payload(info)
            signature = combat_signature(info)
        except (ValueError, TypeError) as exc:
            self.status = str(exc)
            return
        if self.closed.is_set() or signature == self.signature:
            return
        if self.pending and info.get("source_type") == "historical_opponent_snapshot":
            return
        if self.pending:
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                pass
        self.signature = signature
        self.result = None
        self.pending = True
        self.jobs.put_nowait((deepcopy(info), signature))

    def poll(self):
        try:
            while True:
                signature, result, error = self.replies.get_nowait()
                if signature == self.signature:
                    self.result = result
                    self.status = error or describe_odds(result)
        except queue.Empty:
            pass

    def current(self):
        return self.result

    def _terminate(self):
        process, self.process = self.process, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()

    def close(self):
        self.closed.set()
        self._terminate()
