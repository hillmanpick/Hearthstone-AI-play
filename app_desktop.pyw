import queue
import tkinter as tk
from threading import Thread
from time import monotonic

from tavernsite.live import list_models, relay_base
from tavernsite.recruit import TRIBES
from tavernsite.runner import Runner
from tavernsite.desktop_ui import DesktopUI
from tavernsite.api_protocols import PROTOCOLS
from tavernsite.connection_settings import ConnectionStore
from tavernsite.connection_ui import ConnectionPreferences
from tavernsite.desktop_startup import StartupDiagnostics, StartupLoader
from tavern_agent import WIN
from tavernsite.catalog import activate_download, refresh_online, set_client_from_logs, status as catalog_status
from tavernsite.combat_journal import recent_sessions
from tavernsite.windows_game import (
    WindowUnavailable, confirm_hearthstone, controller_is_foreground, focus_hearthstone,
    hearthstone_log_folder, show_live_log, maintain_live_log, emergency_stop_pressed, find_hearthstone_logs, ensure_readable_game,
    find_hearthstone_window,
)


class Desktop(ConnectionPreferences, DesktopUI):
    def __init__(self, root, *, settings_store=None):
        self.root = root
        self.settings_store = settings_store if settings_store is not None else ConnectionStore()
        self.startup_diagnostics = StartupDiagnostics(self.settings_store.path.parent)
        self.starting = True
        self.startup_failed = False
        self.closed = False
        self.refresh_callback = None
        self.catalog_callback = None
        self.last_saved_settings = None
        self.runner = Runner(live_only=True, coach_mode=True)
        self.startup_loader = StartupLoader(self.settings_store, self.runner_history_folder, find_hearthstone_logs,
                                            set_client_from_logs, catalog_status, recent_sessions)
        self.messages = queue.SimpleQueue()
        self.listing = False
        self.catalog_updating = False
        self.catalog_pending = False
        self.catalog_messages = queue.SimpleQueue()
        self.probe = None
        self.handoff = None
        self.game_window = None
        self.overlay_handle = None
        self.overlay_at = 0
        self.overlay_preview = False
        self.last_event = 0
        self.was_active = False
        self.focus_recovery_at = None
        self.focus_error = ""
        self.base = tk.StringVar()
        self.key = tk.StringVar()
        self.model = tk.StringVar()
        self.protocol = tk.StringVar(value=PROTOCOLS["chat"])
        self.limit = tk.StringVar(value="240")
        self.goal = tk.StringVar(value=WIN)
        self.tribe = tk.StringVar(value=TRIBES["Auto"])
        self.plan = tk.StringVar()
        self.api_status = tk.StringVar(value="填入中转站地址，获取模型并测试图片连接。")
        self.live_status = tk.StringVar(value="等待启动")
        self.usage = tk.StringVar()
        self.combat = tk.StringVar()
        self.settings_status = tk.StringVar(value="填写一次后保存，下次自动恢复")
        self.catalog_text = tk.StringVar(value="正在后台读取版本与牌库…")
        self.settings_status.set("正在后台恢复本地连接…")
        self.engine_preview = self.runner.combat_engine
        self.build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.report_callback_exception = self.report_ui_error
        self.startup_loader.start()
        self.refresh()

    @property
    def runner_history_folder(self):
        return self.runner.save_path.parent / "combat-history"

    def close(self):
        if self.closed:
            return
        self.closed = True
        for name in ("refresh_callback", "catalog_callback"):
            callback = getattr(self, name, None)
            if callback:
                try:
                    self.root.after_cancel(callback)
                except tk.TclError:
                    pass
                setattr(self, name, None)
        if self.base.get().strip():
            self.save_connection(silent=True)
        self.stop()
        self.runner.combat_engine.close()
        self.startup_loader.close()
        self.startup_diagnostics.close()
        self.root.destroy()

    def report_ui_error(self, error_class, _error, _traceback):
        self.startup_diagnostics.record("ui_callback_error", error_class.__name__)
        self.live_status.set("界面更新异常，正在恢复 · " + error_class.__name__)

    def finish_startup(self):
        if not self.starting:
            return
        self.starting = False
        self.startup_failed = False
        self.startup_diagnostics.record("startup_ready")
        self.runner.log("启动完成", "连接配置、牌库与战斗计算均在后台检查；开始前请测试模型图片连接。")
        self.live_status.set("已就绪 · 连接配置和本地牌库已在后台读取")
        self.runner.combat_engine.start()
        self.catalog_callback = self.root.after(500, self._initial_catalog_update)
        import sys
        if "--start-live" in sys.argv:
            # Explicit launch flag only: a normal launch never starts spending API quota.
            self.root.after(800, lambda: self.prepare(True))

    def _initial_catalog_update(self):
        self.catalog_callback = None
        if not self.closed:
            self.update_catalog(False)

    def update_catalog(self, force=True):
        if self.catalog_updating:
            return
        self.catalog_updating = True
        self.catalog_text.set("正在联网检查牌库… " + catalog_status()["text"])

        def task():
            try:
                self.catalog_messages.put((refresh_online(force=force), ""))
            except Exception:
                self.catalog_messages.put((None, "联网更新失败，保留已有牌库"))
        Thread(target=task, name="card-catalog-update", daemon=True).start()

    def fetch_models(self):
        if self.starting or self.startup_failed or self.listing:
            return
        base, key = self.base.get(), self.key.get()
        protocol = self.protocol_id()
        self.save_connection(silent=True)
        self.listing = True
        self.api_status.set("正在获取模型列表…")

        def task():
            try:
                models = list_models(base, key) if protocol == "chat" else list_models(base, key, protocol)
                self.messages.put((base, key, protocol, models, ""))
            except (ValueError, OSError) as exc:
                self.messages.put((base, key, protocol, [], str(exc)))

        Thread(target=task, name="relay-models", daemon=True).start()

    def protocol_id(self):
        return next((key for key, label in PROTOCOLS.items() if label == self.protocol.get()), "chat")

    def change_protocol(self, _event=None):
        self.model_box.configure(values=())
        self.api_status.set("协议已切换。填写对应地址和模型 ID，再测试图片连接。")

    def prepare(self, start_after):
        if self.starting or self.startup_failed:
            self.live_status.set("正在恢复配置与本地牌库，请稍候…" if self.starting else "本地初始化失败，请重新启动或查看启动日志。")
            return
        if self.listing or self.probe is not None or self.handoff is not None:
            return
        try:
            limit = int(self.limit.get())
            config = {"operation": "save_api", "base": relay_base(self.base.get()),
                      "key": self.key.get(), "model": self.model.get(), "limit": limit, "output_limit": 2400,
                      "protocol": self.protocol_id()}
            if not config["model"].strip():
                raise ValueError("请先选择模型。")
            self.runner.command(config)
            self.save_connection(silent=True)
            if start_after and self.runner.snapshot()["api"]["vision_verified"]:
                self.start()
                return
            self.runner.command({**config, "operation": "test_vision"})
        except ValueError as exc:
            self.api_status.set(str(exc))
            return
        self.api_status.set("正在测试图片输入…")
        self.probe = start_after

    def change_goal(self, _event=None):
        self.goal.set(WIN)
        self.runner.command({"operation": "default", "goal": WIN})

    def start(self):
        self.overlay_preview = False
        self.panel_mode.set("●  实时教练 · 你来操作")
        try:
            self.handoff = find_hearthstone_window()
        except WindowUnavailable as exc:
            self.live_status.set(str(exc))
            return
        self.live_status.set("已绑定炉石窗口；请自行切到游戏，教练仅观察")
        self.root.after(250, self.finish_handoff)

    def preview_overlay(self):
        if self.runner.live_snapshot()["busy"] or self.handoff is not None:
            return
        try:
            self.game_window = find_hearthstone_window()
        except WindowUnavailable as exc:
            self.live_status.set(str(exc))
            return
        self.overlay_preview = True
        self.panel_mode.set("悬浮窗预览 · 未启动对局")
        self.panel_status.set("日志、胜率和对手记录将在这里显示")
        self.root.after(250, self.finish_overlay_preview)

    def finish_overlay_preview(self):
        if not self.overlay_preview or self.game_window is None:
            return
        try:
            self.live_panel.deiconify()
            self.live_panel.update_idletasks()
            self.overlay_handle = show_live_log(self.live_panel.winfo_id(), self.game_window,
                                                self.overlay_width, self.overlay_height)
            maintain_live_log(self.overlay_handle, self.game_window, self.overlay_width, self.overlay_height)
        except WindowUnavailable as exc:
            self.stop()
            self.live_status.set(str(exc))

    def finish_handoff(self):
        hwnd, self.handoff = self.handoff, None
        if hwnd is None:
            return
        try:
            tribe = next(key for key, label in TRIBES.items() if label == self.tribe.get())
            self.runner.command({"operation": "live_tribe", "tribe": tribe})
            folder = hearthstone_log_folder(hwnd)
            if not self.runner.coach_mode and ensure_readable_game(hwnd):
                self.runner.log("已放大炉石窗口", "提升卡牌文字可读性，再读取当前局面")
            set_client_from_logs(folder)
            self.catalog_text.set(catalog_status()["text"])
            self.runner.log("版本核对", catalog_status()["text"])
            self.runner.command({"operation": "live_log_folder", "folder": str(folder or "")})
            self.change_goal()
            self.live_panel.update_idletasks()
            self.live_panel.deiconify()
            self.live_panel.update_idletasks()
            panel = show_live_log(self.live_panel.winfo_id(), hwnd, self.overlay_width, self.overlay_height)
            self.game_window, self.overlay_handle = hwnd, panel
            maintain_live_log(panel, hwnd, self.overlay_width, self.overlay_height)
            self.runner.command({"operation": "live_start", "log_window": int(panel)})
        except (WindowUnavailable, ValueError) as exc:
            self.live_panel.withdraw()
            self.live_status.set(str(exc))
            return
        self.was_active = True

    def stop(self):
        switching = self.handoff is not None
        self.handoff = None
        self.focus_recovery_at = None
        self.focus_error = ""
        self.runner.command({"operation": "live_stop"})
        self.live_panel.withdraw()
        self.game_window = self.overlay_handle = None
        self.overlay_preview = False
        if switching:
            self.root.deiconify()

    def recover_focus(self, live):
        if live.get("coach_mode"):
            self.focus_recovery_at = None
            self.focus_error = ""
            return
        own_focus = controller_is_foreground(self.root.winfo_id()) or controller_is_foreground(self.live_panel.winfo_id())
        if not (live["active"] and live["focus_lost"] and own_focus):
            self.focus_recovery_at = None
            self.focus_error = ""
            return
        now = monotonic()
        if self.focus_recovery_at is None:
            self.focus_recovery_at = now + .20
        elif now >= self.focus_recovery_at:
            self.focus_recovery_at = now + 5.0
            try:
                # Recover only from this console. Other foreground applications keep focus.
                hwnd = focus_hearthstone()
                confirm_hearthstone(hwnd)
                self.focus_error = ""
            except WindowUnavailable as exc:
                self.focus_error = str(exc)
        self.live_status.set(self.focus_error or "控制台占用了前台，即将切回炉石…")

    def refresh(self):
        if self.closed:
            return
        try:
            self.refresh_state()
        except Exception as exc:
            self.report_ui_error(type(exc), exc, None)
        finally:
            if not self.closed:
                self.refresh_callback = self.root.after(160, self.refresh)

    def refresh_state(self):
        self.startup_diagnostics.tick()
        self.runner.poll_combat_engine()
        state = self.runner.snapshot()
        live = self.runner.live_snapshot()
        if (live["active"] or self.overlay_preview) and emergency_stop_pressed():
            self.stop()
            live = self.runner.live_snapshot()
        api = state["api"]
        for _ in range(12):
            try:
                kind, payload = self.startup_loader.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "stage":
                self.live_status.set(payload)
                self.startup_diagnostics.record("resource_loading")
            elif kind == "settings":
                settings, warning = payload
                self.apply_restored_connection(settings, warning)
                self.startup_diagnostics.record("connection_restored" if settings else "connection_empty")
            elif kind == "catalog":
                self.catalog_text.set(payload)
                self.startup_diagnostics.record("catalog_ready")
            elif kind == "history":
                self.archived_sessions = payload
                self.history_key = None
                self.update_combat_tabs(live)
                self.startup_diagnostics.record("history_loaded")
            elif kind == "error":
                message, error_type = payload
                self.settings_status.set(message)
                self.startup_diagnostics.record("resource_error_" + error_type)
            elif kind == "ready":
                self.finish_startup()
            elif kind == "failed":
                self.starting = False
                self.startup_failed = True
                self.live_status.set("启动初始化失败 · 查看本地 desktop-startup.jsonl")
                self.runner.log("启动初始化失败", "本地牌库读取失败；请检查本地启动诊断文件。")
                self.startup_diagnostics.record("startup_failed")
        try:
            catalog_result, catalog_error = self.catalog_messages.get_nowait()
        except queue.Empty:
            pass
        else:
            self.catalog_updating = False
            if catalog_result and catalog_result["changed"]:
                self.catalog_pending = True
            if catalog_error:
                self.catalog_text.set(catalog_error + " · " + catalog_status()["text"])
            elif self.catalog_pending and live["busy"]:
                self.catalog_text.set(f"新牌库 Build {catalog_result['build']} 已下载，本局结束后启用")
            elif not self.catalog_pending:
                self.catalog_text.set("已核对公开最新版 · " + catalog_status()["text"])
        if self.catalog_pending and not live["busy"]:
            self.catalog_pending = False
            self.catalog_text.set(activate_download()["text"])
            self.runner.log("牌库已更新", self.catalog_text.get())
        self.catalog_button.configure(state="disabled" if self.catalog_updating else "normal")
        try:
            base, key, protocol, models, error = self.messages.get_nowait()
        except queue.Empty:
            pass
        else:
            self.listing = False
            if (base, key, protocol) == (self.base.get(), self.key.get(), self.protocol_id()):
                self.model_box.configure(values=models)
                if models and self.model.get() not in models:
                    self.model.set(models[0])
                self.api_status.set(error or f"已获取 {len(models)} 个模型。")
                if models and not error:
                    self.save_connection(silent=True)
        if self.probe is not None and not api["pending"]:
            start_after, self.probe = self.probe, None
            self.api_status.set(api["status"])
            if start_after and api["vision_verified"]:
                self.start()
        if live["status"] != "等待启动" and self.handoff is None:
            self.live_status.set(" · ".join(filter(None, (live["status"], live["result"]))))
        self.recover_focus(live)
        if self.was_active and not live["active"]:
            self.live_panel.withdraw()
            self.root.deiconify()
        self.was_active = live["active"]
        if (live["active"] or self.overlay_preview) and self.overlay_handle and monotonic() - self.overlay_at >= .5:
            self.overlay_at = monotonic()
            try:
                maintain_live_log(self.overlay_handle, self.game_window, self.overlay_width, self.overlay_height)
            except WindowUnavailable:
                pass
        latency = f"    最近模型请求 {live['model_time']:.2f} 秒" if live["model_time"] is not None else ""
        if live.get("plan_ms") is not None:
            latency += f"  本地策略 {live['plan_ms']:.0f}ms"
        self.usage.set(f"请求 {api['calls']} / {api['limit']}    Token {api['input']} 入 / {api['output']} 出{latency}")
        self.combat.set(f"已记录 {live['recorded_fights']} 场开战阵容"
                        + f" · 操作确认 {live['confirmed_actions']} / 未确认 {live['unresolved_actions']}"
                        + (f" · {live['estimate']}" if live["estimate"] else ""))
        self.plan.set(live["plan"])
        if not self.overlay_preview:
            self.panel_status.set(" · ".join(filter(None, (live["status"], live["plan"]))))
        self.tribe_box.configure(state="disabled" if live["busy"] else "readonly")
        configuring = self.starting or self.startup_failed or self.listing or self.probe is not None or self.handoff is not None or live["busy"]
        for button in (self.start_button, self.load_button, self.test_button):
            button.configure(state="disabled" if configuring else "normal")
        for field in self.fields:
            field.configure(state="disabled" if self.starting or self.probe is not None or live["busy"] else "normal")
        self.protocol_box.configure(state="disabled" if configuring else "readonly")
        self.save_connection_button.configure(state="disabled" if configuring else "normal")
        self.forget_connection_button.configure(state="disabled" if configuring else "normal")
        self.stop_button.configure(state="normal" if live["active"] or self.handoff is not None else "disabled")
        events = [item for item in state["events"] if item["id"] > self.last_event]
        if events:
            self.last_event = events[-1]["id"]
            self.append_events(events)
        self.update_dashboard(api, live)


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "--coach-report":
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from tavernsite.coach import make_advice
        from tavernsite.live import Move, parse_move
        from tavernsite.recruit import RecruitStrategy
        from tavernsite.windows_game import WindowsGame
        with TemporaryDirectory(prefix="coach-check-") as folder:
            runner = Runner(save_path=Path(folder) / "session.json", live_only=True, coach_mode=True)
            runner.live_enabled = True
            client = Mock()
            game = WindowsGame(read_only=True)
            move = Move("lobby", "click", (770, 780), None, "fixture")
            blocked = not runner.send_live_move(client, None, None, move, runner.revision)
            deadline_blocked = not runner.send_deadline_end(client, runner.revision)
            native_blocked = not game.act(None, None, move)
            report = {"coach_mode": runner.coach_mode, "automatic_queue_disabled": not runner.live_queue,
                      "runner_input_blocked": blocked, "deadline_input_blocked": deadline_blocked,
                      "native_input_blocked": native_blocked, "client_act_never_called": not client.act.called,
                      "client_capture_never_called_for_deadline": not client.capture.called}
            runner.combat_engine.close()
        Path(sys.argv[2]).write_text(json.dumps(report, indent=2), encoding="utf-8")
        sys.exit(0 if all(report.values()) else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "--settings-check":
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from uuid import uuid4
        from tavernsite.connection_settings import ConnectionSettings
        with TemporaryDirectory(prefix="tavern-settings-check-") as folder:
            store = ConnectionStore(Path(folder) / "connection.json")
            original = ConnectionSettings(base="https://example.invalid/v1", model="vision-fixture",
                                          key="test-only-" + uuid4().hex)
            store.save(original)
            restored, warning = ConnectionStore(store.path).load()
            raw = store.path.read_text(encoding="utf-8")
            report = {"dpapi_roundtrip": restored == original and not warning,
                      "plaintext_key_absent": original.key not in raw,
                      "shared_local_settings": store.path.name == "connection.json"}
        Path(sys.argv[2]).write_text(json.dumps(report, indent=2), encoding="utf-8")
        sys.exit(0 if all(report.values()) else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "--startup-check":
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tavernsite.desktop_startup import StartupDiagnostics, StartupLoader
        from tavernsite.connection_settings import ConnectionStore
        events = []
        with TemporaryDirectory(prefix="tavern-startup-check-") as folder:
            root = Path(folder)
            diagnostics = StartupDiagnostics(root)
            loader = StartupLoader(ConnectionStore(root / "connection.json"), root / "history",
                                   lambda: "dummy-log-path", lambda value: events.append(("client", value)),
                                   lambda: {"text": "fixture catalog"}, lambda value: [{"session_id": "fixture"}])
            loader.start()
            queued = []
            deadline = monotonic() + 5
            while monotonic() < deadline:
                try:
                    item = loader.messages.get(timeout=.05)
                    queued.append(item[0])
                    if item[0] == "history":
                        break
                except queue.Empty:
                    pass
            loader.close()
            diagnostics.tick()
            diagnostics.record("startup_ready")
            diagnostics.close()
            report = {"settings": "settings" in queued, "client_and_catalog_background": events == [("client", "dummy-log-path")],
                      "catalog": "catalog" in queued, "ready": "ready" in queued, "history": "history" in queued,
                      "diagnostics_created": (root / "desktop-startup.jsonl").is_file()}
        Path(sys.argv[2]).write_text(json.dumps(report, indent=2), encoding="utf-8")
        sys.exit(0 if all(report.values()) else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "--combat-report":
        import json
        from pathlib import Path
        from time import sleep
        from tavernsite.combat_engine import CombatEngine
        engine = CombatEngine()
        for _ in range(200):
            engine.poll()
            if engine.metadata:
                break
            sleep(.05)
        report = {"metadata": engine.metadata, "status": engine.status, "requires_hdt_running": False}
        engine.submit({"turn": 1, "opponent": "打包自检", "my_tier": 1, "enemy_tier": 1, "before_attacks": True,
                       "my_board": [{"name": "UNG_999t2t1", "atk": 10, "hp": 10, "keywords": []}],
                       "enemy_board": [{"name": "UNG_999t2t1", "atk": 1, "hp": 1, "keywords": []}]})
        for _ in range(300):
            engine.poll()
            if not engine.pending:
                break
            sleep(.05)
        engine.poll()
        report["actual_simulation"] = engine.current()
        engine.close()
        Path(sys.argv[2]).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        sys.exit(0 if report["actual_simulation"] and report["actual_simulation"]["win"] == 100 else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "--catalog-report":
        import json
        from pathlib import Path
        from tavernsite.catalog import BUNDLED, read_snapshot
        from tavernsite.recruit import lookup
        # This offline diagnostic must not enumerate every desktop window or
        # depend on a live Hearthstone process. The app populates the runtime
        # client version when a client is actually attached.
        report = catalog_status()
        bundled = read_snapshot(BUNDLED)
        report["bundled_build"] = bundled["build"]
        report["bundled_cards"] = len(bundled["cards"])
        report["objective"] = WIN
        report["manual_tactical_goal_selection"] = False
        report["new_card"] = lookup("BG37_001")
        from tavernsite.mechanics import capability_report, keyword_context
        report["capabilities"] = capability_report()
        report["keyword_rules"] = keyword_context()
        Path(sys.argv[2]).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        sys.exit(0)
    root = tk.Tk()
    Desktop(root)
    root.mainloop()
