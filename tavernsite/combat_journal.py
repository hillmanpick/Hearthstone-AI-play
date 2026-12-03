"""One bounded, atomic JSON document per live run, no endpoint settings."""
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class CombatJournal:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.session_id = uuid4().hex
        self.path = self.folder / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + self.session_id[:8] + ".json")
        self.started = datetime.now(timezone.utc).isoformat()
        self.failed = False

    def save(self, rows, secret=""):
        data = {"schema": 1, "session_id": self.session_id, "started_at": self.started, "fights": rows[-40:]}
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if secret:
            text = text.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "[redacted]")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(text, encoding="utf-8")
            temp.replace(self.path)
            self.failed = False
        except OSError:
            self.failed = True


def recent_sessions(folder, limit=20):
    rows = []
    try:
        paths = sorted(Path(folder).glob("*.json"), reverse=True)[:limit]
        for path in paths:
            if path.stat().st_size > 2_000_000:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("schema") == 1 and isinstance(data.get("fights"), list):
                    rows.append(data)
            except (ValueError, OSError, AttributeError):
                continue
    except OSError:
        pass
    return rows
