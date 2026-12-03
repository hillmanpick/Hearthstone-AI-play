"""Versioned public card snapshots, independent of the compiled rule engine."""
import hashlib
import json
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.request import Request, urlopen

SOURCE = "https://api.hearthstonejson.com/v1"
BUNDLED = Path(__file__).with_name("data") / "cards.json"
CACHE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TavernAgentDjango" / "card-data.json"
_client_version = ""


@lru_cache(maxsize=1)
def native_cards():
    import taverngym
    return json.loads(taverngym.catalog_json())


@lru_cache(maxsize=1)
def engine_version():
    import taverngym
    return taverngym.game_version()


def _build(version):
    return int(version.rsplit(".", 1)[-1])


def validate(snapshot):
    if (not isinstance(snapshot, dict) or snapshot.get("schema") != 1 or
            type(snapshot.get("build")) is not int or not 100000 <= snapshot["build"] <= 10000000 or
            not isinstance(snapshot.get("cards"), list) or not 500 <= len(snapshot["cards"]) <= 20000):
        raise ValueError("牌库快照格式或条目数量不正确")
    ids = set()
    for card in snapshot["cards"]:
        if (not isinstance(card, dict) or not isinstance(card.get("id"), str) or not card["id"] or
                card["id"] in ids or not isinstance(card.get("kind"), str) or
                any(not isinstance(card.get(key), str) for key in ("name", "name_zh", "text", "text_zh")) or
                any(type(card.get(key)) is not int or not 0 <= card[key] <= 1000000 for key in ("atk", "hp", "tier", "cost")) or
                not isinstance(card.get("races"), list) or type(card.get("in_pool")) is not bool):
            raise ValueError("牌库存在重复 ID 或无效卡牌字段")
        ids.add(card["id"])
    return snapshot


def read_snapshot(path):
    if Path(path).stat().st_size > 30_000_000:
        raise ValueError("牌库快照过大")
    return validate(json.loads(Path(path).read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def active_snapshot():
    choices = []
    for path in (BUNDLED, CACHE):
        try:
            choices.append(read_snapshot(path))
        except (OSError, ValueError, TypeError):
            continue
    if choices:
        return max(choices, key=lambda value: (value["build"], value.get("fetched_at", "")))
    return {"schema": 1, "build": _build(engine_version()), "cards": native_cards(),
            "source": "bundled native engine", "fetched_at": ""}


def simulation_compatible():
    if active_snapshot()["build"] != _build(engine_version()):
        return False
    return not _client_version or _client_version.split(".")[:2] == engine_version().split(".")[:2]


def set_client_from_logs(folder):
    global _client_version
    _client_version = ""
    if not folder:
        return
    try:
        logs = sorted(Path(folder).glob("*/Hearthstone.log"), key=lambda path: path.stat().st_mtime, reverse=True)
        for path in logs[:3]:
            with path.open(encoding="utf-8", errors="replace") as stream:
                header = stream.read(128_000)
            found = re.search(r"BattleNet version: Product = (\d+\.\d+\.\d+\.\d+)", header)
            if found:
                _client_version = found[1]
                break
    except OSError:
        return


def status():
    snapshot = active_snapshot()
    compatible = simulation_compatible()
    text = f"牌库 Build {snapshot['build']} · 引擎 {engine_version()}"
    if _client_version:
        text = f"客户端 {_client_version} · " + text
    text += " · 可用机制试算" if compatible else " · 旧引擎试算已停用"
    return {"build": snapshot["build"], "client_version": _client_version,
            "engine_version": engine_version(), "simulation_compatible": compatible,
            "cards": len(snapshot["cards"]), "fetched_at": snapshot.get("fetched_at", ""), "text": text}


def normalize(english, chinese, build):
    if not isinstance(english, list) or not isinstance(chinese, list) or min(len(english), len(chinese)) < 10000:
        raise ValueError("公开卡牌数据不完整")
    en = {card["id"]: card for card in english if isinstance(card, dict) and isinstance(card.get("id"), str)}
    zh = {card["id"]: card for card in chinese if isinstance(card, dict) and isinstance(card.get("id"), str)}
    if set(en) != set(zh):
        raise ValueError("中英文卡牌数据版本不一致")
    by_dbf = {card.get("dbfId"): card["id"] for card in english}
    native = {card["id"]: card for card in native_cards()}
    result = []
    kinds = {"MINION": "minion", "HERO": "hero", "HERO_POWER": "hero_power",
             "SPELL": "spell", "BATTLEGROUND_SPELL": "spell"}
    for id, card in en.items():
        previous = native.get(id)
        if not (previous or card.get("set") == "BATTLEGROUNDS" or card.get("battlegroundsPremiumDbfId") or
                card.get("battlegroundsNormalDbfId") or card.get("battlegroundsHero")):
            continue
        kind = kinds.get(card.get("type"))
        if previous and previous["kind"] not in ("minion", "hero", "hero_power", "spell", "tavern_spell"):
            kind = previous["kind"]
        if not kind:
            continue
        item = {"id": id, "name": card.get("name", ""), "name_zh": zh[id].get("name", ""),
                "text": card.get("text", ""), "text_zh": zh[id].get("text", ""), "kind": kind,
                "atk": card.get("attack", 0), "hp": card.get("health", 0), "tier": card.get("techLevel", 0),
                "cost": card.get("cost", 0), "races": card.get("races") or ([card["race"]] if card.get("race") else []),
                "golden_id": by_dbf.get(card.get("battlegroundsPremiumDbfId")),
                "normal_id": by_dbf.get(card.get("battlegroundsNormalDbfId")),
                "in_pool": bool(card.get("isBattlegroundsPoolMinion") or card.get("isBattlegroundsPoolSpell") or
                                card.get("battlegroundsHero") and not card.get("battlegroundsSkinParentId")),
                "implemented": False, "data_build": build}
        if previous:
            # Keep simulation eligibility only for unchanged mechanics, not merely a matching ID.
            fields = ("atk", "hp", "tier", "text")
            canonical = lambda text: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()
            unchanged = all(canonical(item[key]) == canonical(previous[key]) if key == "text" else
                            item[key] == previous[key] for key in fields)
            item["implemented"] = bool(previous["implemented"] and unchanged)
        result.append(item)
    return validate({"schema": 1, "build": build, "source": SOURCE + f"/{build}/",
                     "fetched_at": datetime.now(timezone.utc).isoformat(), "cards": result})


def _download(url, maximum):
    request = Request(url, headers={"User-Agent": "TavernAgent-CardUpdater/1.0"})
    with urlopen(request, timeout=15) as response:
        if not response.geturl().startswith(SOURCE + "/"):
            raise ValueError("牌库下载跳转到了未认可的来源")
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("公开牌库数据过大")
    return data


def save_snapshot(snapshot, destination=None):
    validate(snapshot)
    path = Path(destination) if destination is not None else CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    content = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="card-data-", suffix=".pending", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def refresh_online(force=False):
    index = _download(SOURCE + "/", 4_000_000).decode("utf-8")
    builds = [int(value) for value in re.findall(r'href="/v1/(\d+)/', index)]
    if not builds:
        raise ValueError("未能从公开目录读取牌库版本")
    build = max(builds)
    current = active_snapshot()["build"]
    if build < current or build == current and not force:
        return {"build": current, "changed": False}
    urls = [SOURCE + f"/{build}/{locale}/cards.json" for locale in ("enUS", "zhCN")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        raw = list(pool.map(lambda url: _download(url, 30_000_000), urls))
    snapshot = normalize(*(json.loads(data) for data in raw), build)
    snapshot["sha256"] = dict(zip(("enUS", "zhCN"), (hashlib.sha256(data).hexdigest() for data in raw)))
    save_snapshot(snapshot)
    return {"build": build, "changed": True}


def activate_download():
    active_snapshot.cache_clear()
    from .recruit import knowledge_index, lookup, support_card
    from .combat_memory import card_index, estimate
    for function in (knowledge_index, lookup, support_card, card_index, estimate):
        function.cache_clear()
    return status()
