"""Load local resources off the Tk thread and publish results through a queue."""
import json
import os
import queue
from pathlib import Path
from threading import Event, Thread
from time import monotonic


class StartupDiagnostics:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "desktop-startup.jsonl"
        self.started = monotonic()
        self.last_tick = self.started
        self.stopped = Event()
        self.record("startup_begin")
        Thread(target=self._watch, name="ui-heartbeat-watch", daemon=True).start()

    def record(self, stage, error_type=""):
        # Never accept exception messages, settings, endpoints, or keys here.
        row = {"pid": os.getpid(), "elapsed_ms": round((monotonic() - self.started) * 1000),
               "stage": stage, "error_type": error_type}
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > 262144:
                self.path.replace(self.path.with_suffix(".previous.jsonl"))
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
        except OSError:
            pass

    def tick(self):
        self.last_tick = monotonic()

    def _watch(self):
        last_dump = 0
        while not self.stopped.wait(.5):
            now = monotonic()
            if now - self.last_tick < 3 or now - last_dump < 20:
                continue
            last_dump = now
            self.record("ui_heartbeat_delayed")
            try:
                import faulthandler
                with (self.folder / "desktop-stacks.txt").open("w", encoding="utf-8") as stream:
                    # Stack locations only; frame locals and credentials are excluded.
                    faulthandler.dump_traceback(file=stream, all_threads=True)
            except (OSError, RuntimeError):
                pass

    def close(self):
        self.stopped.set()


class StartupLoader:
    def __init__(self, settings_store, history_folder, find_logs, read_client, catalog_status, read_history):
        self.settings_store = settings_store
        self.history_folder = history_folder
        self.find_logs = find_logs
        self.read_client = read_client
        self.catalog_status = catalog_status
        self.read_history = read_history
        self.messages = queue.SimpleQueue()
        self.closed = Event()
        self.thread = Thread(target=self._run, name="desktop-resource-loader", daemon=True)

    def start(self):
        self.thread.start()

    def _run(self):
        try:
            self.messages.put(("stage", "正在恢复本地连接…"))
            self.messages.put(("settings", self.settings_store.load()))
        except Exception as exc:
            self.messages.put(("error", ("本地连接恢复失败，请手动填写。", type(exc).__name__)))
        try:
            self.messages.put(("stage", "正在后台核对客户端与牌库…"))
            self.read_client(self.find_logs())
            result = self.catalog_status()
            self.messages.put(("catalog", result["text"]))
        except Exception as exc:
            self.messages.put(("error", ("牌库初始化失败，请重试启动。", type(exc).__name__)))
            self.messages.put(("failed", None))
            return
        if self.closed.is_set():
            return
        self.messages.put(("ready", None))
        try:
            self.messages.put(("history", self.read_history(self.history_folder)))
        except Exception as exc:
            self.messages.put(("error", ("历史记录读取失败，新对局仍可运行。", type(exc).__name__)))

    def close(self):
        self.closed.set()
