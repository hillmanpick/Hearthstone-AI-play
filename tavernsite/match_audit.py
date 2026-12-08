"""Bounded, local match lifecycle evidence; sending an input is never success."""
import json
import os
from pathlib import Path
from time import time_ns
from uuid import uuid4


class MatchAudit:
    def __init__(self, folder):
        self.path = Path(folder) / "match-audit.json"
        self.session_id = uuid4().hex
        self.events = []
        self.phase = None
        self.turn = None
        self.completed = False

    def record(self, phase, outcome, turn=None, kind=None, timing=None, result=None):
        self.phase = phase
        if type(turn) is int:
            self.turn = turn
        event = {"sequence": len(self.events) + 1, "time_ns": time_ns(),
                 "phase": phase, "turn": self.turn, "outcome": outcome, "action": kind}
        if timing:
            event["timing"] = timing
        if result:
            event["result"] = result
        self.events.append(event)
        self.events = self.events[-1200:]
        self.completed |= phase == "result" and outcome == "observed_result"
        self.save()

    def snapshot(self):
        return {"schema": 1, "session_id": self.session_id, "completed": self.completed,
                "phase": self.phase, "turn": self.turn,
                "confirmed": sum(e["outcome"] == "effect_confirmed" for e in self.events),
                "unresolved": sum(e["outcome"] == "effect_unresolved" for e in self.events),
                "rejected": sum(e["outcome"] == "input_rejected" for e in self.events),
                "expired": sum(e["outcome"] == "stale_response" for e in self.events)}

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            pending = self.path.with_suffix(".pending.json")
            pending.write_text(json.dumps({**self.snapshot(), "events": self.events},
                                          ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(pending, self.path)
        except OSError:
            pass
