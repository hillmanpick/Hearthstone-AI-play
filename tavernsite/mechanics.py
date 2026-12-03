"""Versioned keyword definitions and explicit mechanism capability boundaries."""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def definitions():
    try:
        value = json.loads(Path(__file__).with_name("data").joinpath("mechanics.json").read_text(encoding="utf-8"))
        if type(value.get("build")) is not int or not isinstance(value.get("keywords"), dict):
            return {}
        return value
    except (OSError, ValueError):
        return {}


def keyword_context():
    from .catalog import active_snapshot
    value = definitions()
    if value.get("build") != active_snapshot()["build"]:
        return {"status": "关键词定义与当前牌库版本未匹配，需读当前牌面说明"}
    return {"build": value["build"], "rules": value["keywords"],
            "scope": "These are keyword definitions, not proof that a complete combat engine supports them."}


def capability_report():
    from .catalog import status
    return {"catalog": status(), "keyword_definition_build": definitions().get("build"),
            "supported": ["fresh-observation action verification", "bounded recruit sequence search",
                          "observed buy/spell mission progress and terminal reward valuation",
                          "unique highest-attack Tavern acquisition", "model advice with local preconditions"],
            "partial": ["hero/trinket/quest observation", "multi-card synergy valuation", "mission rewards"],
            "unsupported": ["complete 37.2 combat simulation", "unobserved historical counters",
                            "all card-specific missions and attachments", "optimal full-game policy"],
            "performance_verified": False}
