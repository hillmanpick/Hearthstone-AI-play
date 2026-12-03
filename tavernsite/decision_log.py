"""Local, bounded decision records for finding and replaying strategy mistakes."""
import json
from dataclasses import asdict
from pathlib import Path
from time import time_ns


class DecisionLog:
    def __init__(self, path):
        self.path = Path(path)
        self.failed = False

    def record(self, state, options, selected, reason, ranked, projections, outcome, secret="", planning=None, advice=None, timing=None):
        # Endpoint configuration and screenshots are deliberately outside this schema.
        record = {
            "schema": 1, "time_ns": time_ns(), "state": {key: state[key] for key in (
                "turn", "tier", "gold", "effective_health", "seconds", "board", "hand", "shop",
                "board_count", "hand_count", "frozen", "activations_checked", "hero", "hero_power", "trinkets",
                "quests", "rewards", "missions", "counters", "activation_state", "gem_stats", "stale_fields",
                "observation_sources") if key in state},
            "options": [asdict(option) for option in options],
            "selected": asdict(selected) if selected else None, "reason": reason,
            "ranked": ranked, "projections": [{"action": asdict(option), **asdict(value)}
                for option, value in projections.items()],
            "outcome": outcome,
            "planning": [{"action": asdict(option), **asdict(value)} for option, value in (planning or {}).items()],
            "model_advice": asdict(advice) if advice else None,
            "timing": timing or {},
        }
        line = json.dumps(record, ensure_ascii=False)
        if secret:
            line = line.replace(secret, "[redacted]")
            line = line.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "[redacted]")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > 4_000_000:
                self.path.replace(self.path.with_suffix(".previous.jsonl"))
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
            self.failed = False
        except OSError:
            self.failed = True
