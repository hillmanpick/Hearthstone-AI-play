import json
import logging
import os
import random
from collections import deque
from pathlib import Path
from threading import Condition, Thread
from time import monotonic, sleep

from tavern_agent import (
    DEFEND, EVERY_ACTION, GOALS, NORMAL, NO_MODEL, ONCE_PER_TURN, UPGRADE, WIN,
    Endpoint, Tavern, action_label, ask_model, card_name, choose_candidates, model_context,
)
from .live import Move, RetryableVisionError, move_for_option, request_move, test_vision
from .combat_memory import CombatMemory
from .power_log import PowerLog
from .recruit import RecruitStrategy, TRIBES, compare_roster_changes, int_field, lookup
from .recruit_search import project_effects
from .decision_log import DecisionLog
from .observation import ActionVerifier
from .game_state import StateMemory
from .tactics import rules_context
from .turn_plan import plan_turn
from .windows_game import GameNotForeground, WindowsGame, WindowUnavailable
from .api_protocols import base_url
from .combat_journal import CombatJournal
from .combat_engine import CombatEngine, combat_signature, describe_odds
from .match_audit import MatchAudit


logger = logging.getLogger(__name__)
MODES = {"local": NO_MODEL, "turn": ONCE_PER_TURN, "action": EVERY_ACTION}
HOME_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home()))
RECRUIT_DEADLINE_MARGIN = 3.0
FAST_VISION_TIMEOUT_SECONDS = 12.0
PHASE_PROBE_TIMEOUT_SECONDS = 8.0
PHASE_PROBE_LIMIT = 3
OBSERVED_END_BUTTON = (779, 460)  # Repeatedly observed from fresh recruit frames in local decision logs.


def recruit_request_budget(deadline, now, margin=RECRUIT_DEADLINE_MARGIN):
    """Return a bounded model wait that reserves time before the known turn deadline."""
    if not isinstance(deadline, (int, float)) or not isinstance(now, (int, float)):
        return 25.0
    remaining = deadline - now
    return 0.0 if remaining <= margin else min(25.0, remaining - margin)


def recruit_deadline_due(deadline, now, margin=RECRUIT_DEADLINE_MARGIN):
    return (isinstance(deadline, (int, float)) and isinstance(now, (int, float))
            and deadline - now <= margin)


def deadline_probe_should_pause(phase, deadline_due, attempted_turn, turn):
    """Pause after the single deadline probe fails to establish a phase transition."""
    return (deadline_due and attempted_turn is not False and attempted_turn == turn
            and phase not in ("combat", "choose", "queue", "result", "home", "lobby"))


def number(data, key, minimum, maximum):
    value = data.get(key)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{key} 必须在 {minimum} 到 {maximum} 之间。")
    return value


def display_card(card):
    return {
        "id": card.get("id"), "name": card_name(card),
        "atk": card.get("atk"), "hp": card.get("hp"),
        "price": card.get("price"), "costs_health": card.get("costs_health", False),
        "text": card.get("text_zh") or card.get("text") or "",
    }


class Runner:
    def __init__(self, save_path=None, *, live_only=False, coach_mode=False):
        self.coach_mode = coach_mode
        self.coach_advice = {}
        self.coach_suggestions = 0
        self.live_only = live_only
        self.save_path = save_path or HOME_DATA / "TavernAgentDjango" / "session.json"
        self.cv = Condition()
        self.tavern = None
        self.view = None
        self.running = False
        self.repeat = False
        self.delay = 450
        self.next_action_at = 0.0
        self.goal = WIN if live_only else NORMAL
        self.temporary = None
        self.revision = 0
        self.turn = None
        self.turn_actions = 0
        self.previous = deque(maxlen=3)
        self.events = deque(maxlen=80)
        self.event_id = 0
        self.mode = "local"
        self.limit = 16
        self.output_limit = 256
        self.endpoint = None
        self.verified = False
        self.vision_verified = False
        self.api_status = ""
        self.pending = False
        self.pending_revision = None
        self.called_turn = None
        self.calls = self.input_tokens = self.output_tokens = 0
        self.save_failed = False
        self.live_enabled = False
        self.live_queue = not self.coach_mode
        self.live_busy = False
        self.live_status = "等待启动"
        self.live_phase = None
        self.live_result = ""
        self.live_history = deque(maxlen=5)
        self.live_seen_match = False
        self.live_focus_lost = False
        self.live_memory = CombatMemory()
        self.live_estimate = ""
        self.combat_engine = CombatEngine(autostart=not live_only)
        self.combat_polled_at = 0
        self.combat_last_result = None
        self.live_combat_info = None
        self.combat_journal = None
        self.live_model_time = None
        self.live_plan_ms = None
        self.live_input_ms = None
        self.live_tribe = "Auto"
        self.live_plan = ""
        self.live_ranked = ""
        self.live_log_folder = None
        self.live_log_checked = False
        self.live_log_matched = False
        self.verifier = ActionVerifier()
        self.state_memory = StateMemory()
        self.match_audit = None
        self.decision_log = DecisionLog(self.save_path.parent / "live-decisions.jsonl")
        if not live_only:
            self.restore()
            Thread(target=self.run, name="tavern-runner", daemon=True).start()

    def log(self, title, detail="", source="system"):
        self.event_id += 1
        self.events.append({"id": self.event_id, "title": title, "detail": detail, "source": source})

    def invalidate(self):
        self.revision += 1
        self.called_turn = None

    def finished(self):
        return bool(self.tavern and self.tavern.finished())

    def start(self):
        self.tavern = Tavern(random.randrange(2**32))
        self.tavern.advance_opponents()
        self.view = self.tavern.view()
        self.temporary = None
        self.turn = None
        self.turn_actions = 0
        self.previous.clear()
        self.running = True
        self.invalidate()
        self.next_action_at = monotonic() + self.delay / 1000
        self.log("已开始新的八人模拟对局")
        self.checkpoint()

    def checkpoint(self):
        if not self.tavern:
            return
        try:
            self.save_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.save_path.with_suffix(".tmp")
            data = {"game": self.tavern.game.state_json(), "goal": self.goal, "temporary": self.temporary}
            temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.save_path)
            self.save_failed = False
        except OSError:
            if not self.save_failed:
                self.log("保存失败", "检查本机应用数据目录。")
            self.save_failed = True

    def restore(self):
        if not self.save_path.is_file():
            return
        try:
            data = json.loads(self.save_path.read_text(encoding="utf-8"))
            self.tavern = Tavern(saved=data["game"])
            self.view = self.tavern.view()
            self.goal = data["goal"] if data["goal"] in GOALS else NORMAL
            self.temporary = data.get("temporary")
            if not self.finished():
                self.log("上次对局已载入", "等待继续。")
        except (OSError, ValueError, KeyError, TypeError):
            self.log("存档无法读取", "可新开一局。")

    def commands_game(self, operation, data):
        if operation == "start":
            self.start()
        elif operation == "pause":
            self.running = False
            self.invalidate()
            self.checkpoint()
        elif operation == "resume":
            if self.tavern and not self.finished():
                self.running = True
                self.next_action_at = monotonic()
        elif operation == "speed":
            self.delay = number(data, "delay", 60, 5000)
        elif operation == "repeat":
            if type(data.get("enabled")) is not bool:
                raise ValueError("连续开局选项无效。")
            self.repeat = data["enabled"]
        else:
            self.set_goal(operation, data.get("goal"))

    def set_goal(self, operation, goal):
        if self.live_only:
            # Accept older default values for compatibility, but never retain a forced tactic.
            if operation == "clear" or operation == "default" and isinstance(goal, str) and goal in GOALS:
                self.goal = WIN
                self.temporary = None
                self.log("对局目标", "赢下整局、争取第一；保血、升本和买刷随局势自动判断。")
                self.invalidate()
                return
            raise ValueError("实机目标固定为赢下对局；保血和升本由 Agent 根据局势判断。")
        if operation == "default" and isinstance(goal, str) and goal in GOALS:
            self.goal = goal
            self.log(f"长期目标已切换为「{goal}」")
        elif operation == "temporary" and goal in (DEFEND, UPGRADE):
            if not self.tavern or self.finished():
                raise ValueError("请先开启一局模拟对局。")
            turn = self.view["turn"]
            if self.view["phase"] == "hero_select" or self.view["me"]["ended_turn"]:
                turn += 1
            self.temporary = (goal, turn)
            self.log(f"第 {turn} 回合临时目标为「{goal}」")
        elif operation == "clear":
            self.temporary = None
            self.log(f"已恢复长期目标「{self.goal}」")
        else:
            raise ValueError("目标无效。")
        self.invalidate()
        self.next_action_at = monotonic()
        self.checkpoint()

    def commands_api(self, operation, data):
        if operation == "mode":
            mode = data.get("mode")
            if not isinstance(mode, str) or mode not in MODES:
                raise ValueError("选招模式无效。")
            self.mode = mode
            self.invalidate()
            return
        limit = number(data, "limit", 0, 9999)
        output_limit = number(data, "output_limit", 32, 4096)
        fields = [data.get(key, "") for key in ("base", "model", "key")]
        if not all(isinstance(value, str) and len(value) <= 2048 for value in fields):
            raise ValueError("中转站配置格式无效。")
        base, model, key = fields
        protocol = data.get("protocol", "chat")
        endpoint = None
        if base or model or key:
            if not key and self.endpoint:
                candidate = Endpoint.make(base, model, self.endpoint.key, output_limit, protocol)
                if candidate.url == self.endpoint.url:
                    key = self.endpoint.key
            endpoint = Endpoint.make(base, model, key, output_limit, protocol)
        if operation in ("test", "test_vision"):
            if self.pending:
                raise ValueError("已有 API 请求，等当前请求返回后再测试。")
            if endpoint is None:
                raise ValueError("请先填写中转站配置。")
            if self.calls >= limit:
                raise ValueError("已达到请求上限，请提高上限后重试。")
        previous = self.endpoint
        current = endpoint
        self.endpoint = endpoint
        self.limit = limit
        self.output_limit = output_limit
        if previous != current:
            self.verified = False
            self.vision_verified = False
        self.api_status = "配置已保存。" if self.verified or not endpoint else "配置已保存，等待连接测试。"
        self.invalidate()
        if operation == "test":
            self.verified = False
            self.begin_request(endpoint)
        elif operation == "test_vision":
            self.vision_verified = False
            self.pending = True
            self.calls += 1
            self.api_status = "正在测试图片输入…"
            Thread(target=self.vision_probe, args=(endpoint,), name="relay-vision-check", daemon=True).start()

    def vision_probe(self, endpoint):
        try:
            test_vision(endpoint)
            error = ""
        except ValueError as exc:
            error = str(exc)
        except Exception:
            error = "图片测试失败。"
        with self.cv:
            self.pending = False
            if endpoint == self.endpoint:
                self.vision_verified = not error
                self.api_status = error or "图片测试通过。"
            self.cv.notify()

    def command(self, data):
        operation = data.get("operation")
        with self.cv:
            if operation in ("live_start", "live_stop"):
                self.command_live(operation, data.get("log_window"))
            elif operation == "live_tribe":
                tribe = data.get("tribe")
                if not isinstance(tribe, str) or tribe not in TRIBES or self.live_busy:
                    raise ValueError("请在启动实机前选择阵容。")
                self.live_tribe = tribe
            elif operation == "live_log_folder":
                folder = data.get("folder")
                if not isinstance(folder, str) or self.live_busy:
                    raise ValueError("请在启动实机前设置日志目录。")
                self.live_log_folder = Path(folder) if folder else None
            elif self.live_enabled and operation in ("start", "resume", "temporary", "test", "test_vision", "save_api"):
                raise ValueError("请先停止实机对局。")
            elif operation in ("start", "pause", "resume", "speed", "repeat", "default", "temporary", "clear"):
                self.commands_game(operation, data)
            elif operation in ("mode", "save_api", "test", "test_vision"):
                self.commands_api(operation, data)
            else:
                raise ValueError("操作无效。")
            self.cv.notify()

    def command_live(self, operation, log_window=None):
        if operation == "live_stop":
            self.coach_advice = {}
            self.live_enabled = False
            self.live_focus_lost = False
            self.live_status = "已停止"
            return
        if self.live_enabled or self.live_busy:
            raise ValueError("已有实机任务。")
        if not self.endpoint or not self.vision_verified:
            raise ValueError("请先填写支持图片输入的中转站并通过图片测试。")
        if self.pending:
            raise ValueError("请等待正在进行的模拟请求返回。")
        if self.calls >= self.limit:
            raise ValueError("请求额度已用完。")
        self.running = False
        self.goal = WIN
        self.temporary = None
        self.invalidate()
        self.live_enabled = True
        self.live_busy = True
        self.live_queue = not self.coach_mode
        self.coach_advice = {}
        self.coach_suggestions = 0
        self.live_phase = None
        self.live_result = ""
        self.live_history.clear()
        self.live_seen_match = False
        self.live_focus_lost = False
        self.live_memory = CombatMemory()
        self.live_estimate = ""
        self.combat_engine.close()
        self.combat_engine = CombatEngine()
        self.combat_last_result = None
        self.live_combat_info = None
        self.combat_journal = CombatJournal(self.save_path.parent / "combat-history")
        self.live_model_time = None
        self.live_plan = ""
        self.live_ranked = ""
        self.live_log_checked = False
        self.live_log_matched = False
        self.live_status = "等待客户端截图"
        self.log("已启动实时教练 · 仅观察和建议" if self.coach_mode else "已启动实机模式")
        Thread(target=self.run_live, args=(log_window if type(log_window) is int and log_window > 0 else None,),
               name="hearthstone-client", daemon=True).start()

    def live_snapshot(self):
        with self.cv:
            return {"active": self.live_enabled, "status": self.live_status, "phase": self.live_phase,
                    "coach_mode": self.coach_mode, "coach_advice": dict(self.coach_advice),
                    "coach_suggestions": self.coach_suggestions,
                    "result": self.live_result, "busy": self.live_busy, "focus_lost": self.live_focus_lost,
                    "objective": WIN, "objective_description": GOALS[WIN],
                    "estimate": self.live_estimate, "recorded_fights": len(self.live_memory.details),
                    "fights": list(self.live_memory.details), "engine_status": self.combat_engine.status,
                    "session_id": self.combat_journal.session_id if self.combat_journal else None,
                    "history_folder": str(self.save_path.parent / "combat-history"),
                    "model_time": self.live_model_time, "plan": self.live_plan,
                    "plan_ms": self.live_plan_ms, "input_ms": self.live_input_ms,
                    "confirmed_actions": self.verifier.confirmed, "unresolved_actions": self.verifier.unresolved}

    def save_combat_history(self):
        if self.combat_journal:
            was_failed = self.combat_journal.failed
            self.combat_journal.save(list(self.live_memory.details), self.endpoint.key if self.endpoint else "")
            if self.combat_journal.failed and not was_failed:
                self.log("对战记录保存失败", "当前记录仍在内存中，请检查本地目录权限。")

    def poll_combat_engine(self):
        if monotonic() - self.combat_polled_at < .5:
            return
        self.combat_polled_at = monotonic()
        self.combat_engine.poll()
        with self.cv:
            result = self.combat_engine.current() if self.live_enabled else None
            if result and result != self.combat_last_result:
                self.combat_last_result = result
                if result.get("source_type") == "historical_opponent_snapshot":
                    self.live_estimate = ("下场预估（对手阵容来自 T" + str(result.get("source_turn"))
                                          + "）· " + describe_odds(result))
                    self.log("下一战预估", self.live_estimate)
                elif (self.live_phase == "combat" and self.live_combat_info
                      and result.get("signature") == combat_signature(self.live_combat_info)):
                    self.live_estimate = describe_odds(result)
                    self.log("本场战斗胜率", self.live_estimate)
                    self.live_memory.attach_odds(self.live_combat_info, result)
                    self.save_combat_history()

    def run_live(self, log_window=None):
        client = WindowsGame(log_window, read_only=self.coach_mode)
        deadline = monotonic() + 45 * 60
        planner = RecruitStrategy(self.live_tribe)
        self.verifier = ActionVerifier()
        self.state_memory = StateMemory()
        self.match_audit = MatchAudit(self.save_path.parent)
        powerlog = PowerLog(self.live_log_folder) if self.live_log_folder else None
        while True:
            with self.cv:
                if not self.live_enabled:
                    break
                if monotonic() >= deadline:
                    self.live_status = "已达 45 分钟实机时限"
                    break
            try:
                if self.coach_mode:
                    from .coach import CoachSession
                    CoachSession(self, client, powerlog).run(deadline)
                else:
                    self.play_live(client, planner, powerlog, deadline)
                with self.cv:
                    if self.live_enabled and monotonic() < deadline:
                        self.cv.wait_for(lambda: not self.live_enabled, 0.25)
                    else:
                        break
            except ValueError as exc:
                with self.cv:
                    if not self.live_enabled:
                        break
                    self.live_status = str(exc)
                    self.log("需要检查模型或动作配置", self.live_status)
                    # Data-dependent action failures are reobserved. Configuration
                    # errors remain visible and do not consume an interaction.
                    if any(status in self.live_status for status in ("HTTP 400", "HTTP 401", "HTTP 403", "HTTP 404", "图片输入")):
                        self.live_enabled = False
                        break
                    self.cv.wait_for(lambda: not self.live_enabled, 0.5)
            except Exception as exc:
                logger.exception("Hearthstone client loop failed")
                with self.cv:
                    if not self.live_enabled:
                        break
                    self.live_status = f"程序短暂错误（{type(exc).__name__}），保持对局并重试"
                    self.log("实机自动恢复", self.live_status)
                    self.cv.wait_for(lambda: not self.live_enabled, 0.5)
        with self.cv:
            if self.match_audit and not self.match_audit.completed:
                self.match_audit.record(self.live_phase, "stopped_incomplete")
            self.live_enabled = False
            self.live_busy = False
            self.live_focus_lost = False

    def play_live(self, client, planner, powerlog, deadline):
        if self.coach_mode:
            raise ValueError("教练模式禁止进入自动操作流程")
        interval = 0.0
        consecutive_errors = 0
        previous_error = ""
        capture_error = ""
        last_observation = None
        verifier = self.verifier
        state_memory = self.state_memory
        rules = ""
        recovery = ""
        recovery_reads = 0
        recovery_turn = None
        hand_followup = False
        recruit_deadline = None
        recruit_deadline_turn = None
        deadline_end_attempted_turn = False
        phase_probe_count = 0
        while True:
            with self.cv:
                self.cv.wait_for(lambda: not self.live_enabled, interval)
                if not self.live_enabled:
                    return
                if monotonic() >= deadline:
                    self.live_status = "已达 45 分钟实机时限"
                    return
            captured_at = monotonic()
            try:
                identity, frame, image = client.capture()
            except WindowUnavailable as exc:
                with self.cv:
                    if self.live_enabled:
                        self.live_status = str(exc)
                        if isinstance(exc, GameNotForeground) and not self.live_focus_lost:
                            self.log("炉石失去前台焦点，暂停操作")
                        elif not isinstance(exc, GameNotForeground) and str(exc) != capture_error:
                            self.log("截图待恢复", str(exc))
                        self.live_focus_lost = isinstance(exc, GameNotForeground)
                        capture_error = str(exc)
                interval = 1.0
                continue

            with self.cv:
                if not self.live_enabled:
                    return
                capture_error = ""
                if self.live_focus_lost:
                    self.live_focus_lost = False
                    self.log("炉石已回到前台，继续观察")
                if self.calls >= self.limit:
                    self.live_status = "请求额度用完，实机已停止"
                    self.live_enabled = False
                    return
                self.calls += 1
                request_scope = "hand" if hand_followup else "fast"
                hand_followup = False  # One short hand check; other frames use the fast observation contract.
                deadline_now = monotonic()
                deadline_due = self.live_phase == "recruit" and recruit_deadline_due(recruit_deadline, deadline_now)
                request_budget = (PHASE_PROBE_TIMEOUT_SECONDS
                                  if deadline_due and deadline_end_attempted_turn == recruit_deadline_turn else
                                  min(FAST_VISION_TIMEOUT_SECONDS,
                                      recruit_request_budget(recruit_deadline, deadline_now))
                                  if self.live_phase == "recruit" else FAST_VISION_TIMEOUT_SECONDS)
                if (deadline_due and
                        deadline_end_attempted_turn != recruit_deadline_turn):
                    revision = self.revision
                    protect_deadline = True
                else:
                    protect_deadline = False
                    if deadline_due:
                        request_scope = "phase"
                if request_scope == "phase":
                    phase_probe_count += 1
                self.live_status = ("截止后快速确认转场" if deadline_due and
                                    deadline_end_attempted_turn == recruit_deadline_turn else
                                    "快速复核当前手牌与发现" if request_scope == "hand" else
                                    "等待视觉模型选招")
                endpoint = self.endpoint
                goal = GOALS[self.goal]
                history = list(self.live_history)
                allow_queue = self.live_queue
                revision = self.revision
                opponent_memory = self.live_memory.context()
                estimate = self.live_estimate
                plan = planner.plan.summary if planner.plan else f"阵容偏好：{TRIBES[self.live_tribe]}"

            if protect_deadline:
                sent_end = self.send_deadline_end(client, revision)
                if self.match_audit:
                    self.match_audit.record("recruit", "deadline_end_sent" if sent_end else "deadline_end_rejected",
                                            self.match_audit.turn, "end",
                                            result={"remaining_seconds": round(max(0.0, recruit_deadline - monotonic()), 3),
                                                    "safety_margin_seconds": RECRUIT_DEADLINE_MARGIN,
                                                    "source": "locally_observed_fresh_end_control"})
                if sent_end:
                    self.log("回合截止保护", "只剩安全余量，已跳过模型等待并尝试结束本回合", "local")
                    self.live_history.append("recruit deadline guard: end attempt; no model wait")
                else:
                    self.log("回合截止保护未执行", "前台、焦点或结束按钮目标校验未通过；不使用过期坐标", "local")
                # An attempt counts even if input validation rejected it.
                deadline_end_attempted_turn = recruit_deadline_turn
                interval = .12 if sent_end else .05
                continue

            started = monotonic()
            try:
                move, tokens = request_move(endpoint, image, goal, history, allow_queue, opponent_memory, estimate, plan,
                                            " · ".join(filter(None, (recovery, verifier.context()))), rules,
                                            request_scope, request_budget)
            except RetryableVisionError as exc:
                consecutive_errors += 1
                deadline_remaining = (recruit_deadline - monotonic()
                                      if self.live_phase == "recruit" and recruit_deadline is not None else None)
                if self.match_audit:
                    self.match_audit.record(
                        self.live_phase or "unknown", "api_failure",
                        kind=getattr(exc, "category", "request_failed"),
                        timing={"elapsed_seconds": getattr(exc, "elapsed_seconds", None)},
                        result={"stage": getattr(exc, "stage", "response"),
                                "attempt": consecutive_errors, "scope": request_scope,
                                "deadline_remaining_seconds": round(deadline_remaining, 3)
                                if deadline_remaining is not None else None})
                with self.cv:
                    if self.live_enabled:
                        self.live_model_time = round(monotonic() - started, 2)
                        self.live_status = f"{exc} 自动重试 {consecutive_errors}"
                        if str(exc) != previous_error or consecutive_errors in (1, 3, 6):
                            self.log("视觉请求待恢复", self.live_status)
                previous_error = str(exc)
                if deadline_remaining is not None and deadline_remaining <= RECRUIT_DEADLINE_MARGIN:
                    if deadline_end_attempted_turn != recruit_deadline_turn:
                        sent_end = self.send_deadline_end(client, revision)
                        deadline_end_attempted_turn = recruit_deadline_turn
                        if self.match_audit:
                            self.match_audit.record("recruit", "deadline_end_sent" if sent_end else "deadline_end_rejected",
                                                    self.match_audit.turn, "end",
                                                    result={"remaining_seconds": round(max(0.0, deadline_remaining), 3),
                                                            "safety_margin_seconds": RECRUIT_DEADLINE_MARGIN,
                                                            "source": "request_budget_expired"})
                        self.log("回合截止保护", "模型预算已耗尽；" +
                                 ("已尝试结束本回合" if sent_end else "当前画面校验未通过，未冒险沿用坐标"), "local")
                    else:
                        if self.match_audit:
                            self.match_audit.record("recruit", "deadline_probe_stalled", self.match_audit.turn,
                                                    result={"stage": getattr(exc, "stage", "response"),
                                                            "action": "bounded_phase_recovery",
                                                            "attempt": phase_probe_count,
                                                            "maximum_attempts": PHASE_PROBE_LIMIT})
                        if phase_probe_count >= PHASE_PROBE_LIMIT:
                            with self.cv:
                                self.live_status = "阶段识别连续失败，已停止；请检查模型连接"
                                self.live_enabled = False
                            self.log("阶段恢复失败", "已达三次阶段复核上限；停止空耗请求，日志保留失败阶段", "local")
                            return
                        self.live_status = "阶段复核暂时失败，退避后自动重试"
                        self.log("阶段自动恢复", f"复核 {phase_probe_count}/{PHASE_PROBE_LIMIT} 失败；不执行旧回合动作", "local")
                    interval = min(4.0, max(1.0, phase_probe_count * 1.5))
                    continue
                interval = min(4.0, consecutive_errors * .6)
                continue
            if consecutive_errors:
                with self.cv:
                    if self.live_enabled:
                        self.log("视觉请求已恢复", f"连续异常 {consecutive_errors} 次后恢复")
            consecutive_errors = 0
            previous_error = ""
            interval = 0.20
            corroborated = 0
            # A slow model response can arrive after combat damage; do not overwrite
            # the captured pre-attack stats with a later live log state.
            if powerlog and move.phase == "recruit":
                powerlog.poll()
                for side in ("my", "enemy"):
                    visible = move.board_info.get(side + "_board")
                    if isinstance(visible, list) and len(visible) <= 7:
                        matched = [lookup(unit["name"]) if isinstance(unit, dict) and
                                   isinstance(unit.get("name"), str) else None for unit in visible]
                        if matched and all(matched):
                            rows = powerlog.visible_board([card["id"] for card in matched])
                            if rows:
                                for unit, logged in zip(visible, rows):
                                    if logged["atk"] >= 0 and logged["hp"] > 0:
                                        unit.update(logged)
                                        corroborated += 1
            with self.cv:
                self.input_tokens += tokens[0]
                self.output_tokens += tokens[1]
                self.live_model_time = round(monotonic() - started, 2)
                if not self.live_enabled:
                    return
                if revision != self.revision:
                    continue
                previous_phase = self.live_phase
                self.live_phase = move.phase
                if request_scope == "phase" and move.phase == "unknown":
                    if phase_probe_count >= PHASE_PROBE_LIMIT:
                        self.live_status = "连续三次无法识别阶段，已停止"
                        self.live_enabled = False
                        if self.match_audit:
                            self.match_audit.record("unknown", "phase_recovery_exhausted")
                        return
                    # Keep the old deadline guard until a real phase is observed.
                    self.live_phase = previous_phase
                    interval = min(4.0, max(1.0, phase_probe_count * 1.5))
                    continue
                if move.phase in ("combat", "choose", "queue", "result", "home", "lobby"):
                    recruit_deadline = None
                    recruit_deadline_turn = None
                    deadline_end_attempted_turn = False
                    phase_probe_count = 0
                if move.phase == "recruit" and previous_phase != "recruit":
                    planner.begin_recruit()
                if self.match_audit and (move.phase != previous_phase or move.phase == "recruit"):
                    self.match_audit.record(move.phase, "observed", move.recruit_state.get("turn"),
                                            timing={"model_seconds": self.live_model_time,
                                                    "request_scope": request_scope})
                if move.phase != "combat":
                    self.live_combat_info = None
                    if self.combat_last_result:
                        if self.combat_last_result.get("source_type") == "historical_opponent_snapshot":
                            self.live_estimate = ("下场预估（对手阵容来自 T" + str(self.combat_last_result.get("source_turn"))
                                                  + "）· " + describe_odds(self.combat_last_result))
                        else:
                            self.live_estimate = "上场结果（非下场预测） · " + describe_odds(self.combat_last_result)
                elif move.board_info.get("before_attacks") is True:
                    if previous_phase != "combat" or (self.live_combat_info and self.live_combat_info.get("turn") != move.board_info.get("turn")):
                        self.live_estimate = "新一场战斗，等待内置模拟结果"
                    self.live_combat_info = move.board_info
                    self.combat_engine.submit(move.board_info)
                if powerlog and not self.live_log_checked and move.phase in ("recruit", "combat"):
                    self.live_log_checked = True
                    self.log("局面来源", "已读取可用日志，按可见阵容核对" if powerlog.entities
                             else "Power.log 暂无可用事件，使用画面识别")
                if corroborated and not self.live_log_matched:
                    self.live_log_matched = True
                    self.log("日志已核对随从属性", f"{corroborated} 个可见随从")
                recorded, prediction = self.live_memory.observe(move.phase, move.board_info)
                if recorded:
                    self.log("已记录对手阵容", recorded)
                    self.save_combat_history()
                if prediction and not (self.combat_last_result and self.live_phase == "combat"
                                       and self.combat_last_result["turn"] == move.board_info.get("turn")):
                    self.live_estimate = prediction
                option = None
                if move.phase != "recruit":
                    verdict = verifier.observe(move.phase, {})
                    if verdict.outcome not in ("none", "pending"):
                        self.log("操作结果核对", verdict.reason)
                        if self.match_audit:
                            self.match_audit.record(move.phase, "effect_" + verdict.outcome,
                                                    kind=verdict.action.kind if verdict.action else None)
                if move.phase == "recruit":
                    if move.parse_diagnostics:
                        self.log("候选解析诊断", " / ".join(move.parse_diagnostics), "local")
                    recruit = state_memory.observe(move.recruit_state, powerlog)
                    observed_turn = int_field(recruit, "turn", 1, 100)
                    observed_seconds = int_field(recruit, "seconds", 0, 120)
                    if observed_seconds is not None and observed_seconds > 0:
                        observed_deadline = captured_at + observed_seconds
                        if observed_turn is not None and observed_turn != recruit_deadline_turn:
                            recruit_deadline_turn = observed_turn
                            recruit_deadline = observed_deadline
                            deadline_end_attempted_turn = False
                            phase_probe_count = 0
                        else:
                            recruit_deadline = (observed_deadline if recruit_deadline is None else
                                                min(recruit_deadline, observed_deadline))
                    forecast = self.live_memory.forecast(recruit)
                    if forecast:
                        self.combat_engine.submit(forecast)
                    observed_options = move.options
                    observed_advice = move.advice
                    rules = rules_context(recruit)
                    verdict = verifier.observe("recruit", recruit)
                    if verdict.outcome == "pending":
                        self.live_status = verdict.reason
                        self.log("正在确认操作", verdict.reason, "local")
                        interval = .25
                        continue
                    if verdict.outcome not in ("none", "pending"):
                        self.log("操作已确认" if verdict.outcome == "confirmed" else "操作尚未确认", verdict.reason, "local")
                        if verdict.outcome == "confirmed" and verdict.action:
                            planner.confirmed(recruit, verdict.action)
                        if self.match_audit:
                            self.match_audit.record("recruit", "effect_" + verdict.outcome,
                                                    recruit.get("turn"), verdict.action.kind)
                        self.decision_log.record(recruit, observed_options, verdict.action, verdict.reason, (), {},
                                                 "effect_" + verdict.outcome, endpoint.key)
                        if verdict.outcome == "unresolved":
                            recovery = verdict.reason
                            # Do not immediately repeat an unconfirmed destructive or paid input.
                            observed_options = tuple(item for item in observed_options if
                                planner.action_key(item) != planner.action_key(verdict.action))
                    seconds = int_field(recruit, "seconds", 0, 120)
                    if seconds is not None:
                        recruit["seconds"] = max(0, seconds - int(monotonic() - captured_at))
                        if not recruit.get("pending_choice") and monotonic() - captured_at >= seconds:
                            self.live_status = "模型回复到达时本帧回合时限已过，立即重读"
                            recovery = self.live_status
                            if self.match_audit:
                                self.match_audit.record("recruit", "stale_response", recruit.get("turn"))
                            if request_scope == "phase" and phase_probe_count >= PHASE_PROBE_LIMIT:
                                self.live_status = "阶段复核持续过期，已达恢复上限"
                                self.live_enabled = False
                                return
                            interval = .05
                            continue
                    if deadline_probe_should_pause(
                            move.phase, recruit_deadline_due(recruit_deadline, monotonic()),
                            deadline_end_attempted_turn, recruit_deadline_turn):
                        if self.match_audit:
                            self.match_audit.record("recruit", "deadline_probe_stalled", recruit.get("turn"),
                                                    result={"observed_phase": move.phase,
                                                            "action": "bounded_phase_recovery",
                                                            "attempt": phase_probe_count,
                                                            "maximum_attempts": PHASE_PROBE_LIMIT})
                        if phase_probe_count >= PHASE_PROBE_LIMIT:
                            self.live_status = "阶段复核仍未确认转场，已达恢复上限"
                            self.live_enabled = False
                            self.log("阶段恢复失败", "三次新帧仍无法确认转场；停止空耗请求", "local")
                            return
                        self.live_status = "等待真实阶段变化，自动复核"
                        interval = min(4.0, max(1.0, phase_probe_count * 1.5))
                        continue
                    if recruit_deadline_due(recruit_deadline, monotonic()):
                        self.live_status = "回合安全截止内；等待结束/战斗转场，不再消费金币"
                        if self.match_audit:
                            self.match_audit.record("recruit", "deadline_phase_probe_only",
                                                    recruit.get("turn"),
                                                    result={"deadline_end_attempted":
                                                            deadline_end_attempted_turn == recruit_deadline_turn,
                                                            "remaining_seconds": round(max(0.0, recruit_deadline - monotonic()), 3)})
                        interval = 1.0
                        continue
                    if recruit.get("turn") != recovery_turn:
                        recovery_reads = 0
                        recovery_turn = recruit.get("turn")
                    risk = self.live_memory.risk(move.board_info, recruit.get("tier"), recruit.get("turn"))
                    matchup = self.live_memory.matchup(move.board_info, recruit.get("tier"), recruit.get("turn"))
                    tempo = compare_roster_changes(matchup, observed_options, recruit)
                    remaining = int_field(recruit, "seconds", 0, 120)
                    planning_started = monotonic()
                    projections = project_effects(recruit, observed_options) if remaining is None or remaining > 6 else {}
                    routes = plan_turn(recruit, observed_options) if remaining is None or remaining > 5 else {}
                    option, detail = planner.decide(recruit, observed_options, risk, self.goal, tempo, projections,
                                                  routes, move.advice)
                    self.live_plan_ms = round((monotonic() - planning_started) * 1000, 1)
                    if option in routes:
                        self.log("回合行动规划", " → ".join(routes[option].steps), "local")
                    if move.advice is not None:
                        self.log("模型策略比较", move.advice.reason + "；另一选择：" + move.advice.alternative, "model")
                    if planner.plan and self.live_plan != planner.plan.summary:
                        self.live_plan = planner.plan.summary
                    if planner.plan:
                        self.live_plan = planner.plan.summary
                    if planner.last_ranked:
                        labels = {"buy": "买", "play": "打", "sell": "卖", "upgrade": "升本",
                                  "refresh": "刷", "freeze": "冻", "power": "技能", "spell": "法术",
                                  "activate": "发动", "inspect": "读牌", "position": "站位", "end": "结束"}
                        summary = " / ".join(
                            f"{labels.get(kind, kind)} {name}={score}"
                            for kind, name, score in planner.last_ranked
                        )
                        if summary != self.live_ranked:
                            self.live_ranked = summary
                            self.log("招募候选评分", summary, "local")
                    if option is None:
                        recovery_reads += 1
                        recovery = detail
                        if recovery_reads >= 2:
                            recovery += "；上次重读仍未补齐。逐项数清场上和手牌数量，优先读金币、每张随从的类型及攻血，不要只返回等待。"
                        move = Move("recruit", "wait", None, None, detail)
                    else:
                        recovery = ""
                        recovery_reads = 0
                        move = move_for_option(option, detail)
                else:
                    if move.phase in ("combat", "choose", "queue", "result", "lobby", "home"):
                        recruit_deadline = None
                        recruit_deadline_turn = None
                    recovery = ""
                    recovery_reads = 0
                self.live_seen_match |= move.phase in ("choose", "recruit", "combat")
                if self.live_seen_match or move.phase == "queue":
                    self.live_queue = False
                if move.action == "done":
                    result = [f"第 {move.placement} 名" if move.placement else "",
                              f"{move.rating} 分" if move.rating is not None else ""]
                    self.live_result = " · ".join(filter(None, result))
                    self.live_status = "模型识别到结算" if self.live_seen_match else "模型识别到已有结算"
                    self.log(self.live_status, self.live_result)
                    if self.match_audit:
                        self.match_audit.record("result", "observed_result",
                                                result={"placement": move.placement, "rating": move.rating})
                    self.live_enabled = False
                    return
                if move.action == "wait":
                    if self.match_audit and move.phase == "recruit":
                        self.match_audit.record("recruit", "needs_observation", recruit.get("turn"))
                    if move.phase == "recruit":
                        self.decision_log.record(recruit, observed_options, None, move.reason, planner.last_ranked,
                                                 projections, "needs_observation", endpoint.key)
                    detail = move.reason or f"画面阶段：{move.phase}"
                    self.live_status = f"等待画面变化 · {detail}"
                    if (move.phase, detail) != last_observation:
                        self.log("等待可执行动作", detail, "local" if move.phase == "recruit" else "model")
                    last_observation = (move.phase, detail)
                    interval = {"queue": 1.5, "combat": 0.7, "choose": 0.25}.get(move.phase, 0.65)
                    continue
                input_started = monotonic()
                if powerlog:
                    powerlog.poll()
                log_before = (powerlog.action_snapshot() if powerlog and option and
                              move.phase == "recruit" and option.kind in ("buy", "play", "magnetize", "sell")
                              else None)
                sent = self.send_live_move(client, identity, frame, move, revision,
                                           focus_budget=max(0, min(4.0, 12.0 - (monotonic() - started)))
                                           if option and option.kind in ("buy", "play", "magnetize", "power") else 0)
                self.live_input_ms = round((monotonic() - input_started) * 1000, 1)
                if self.match_audit:
                    self.match_audit.record(move.phase, "input_sent" if sent else "input_rejected",
                                            kind=move.gameplay_kind or move.choice or move.action,
                                            timing={"model_seconds": self.live_model_time,
                                                    "input_ms": self.live_input_ms})
                self.log("耗时分段", f"模型 {self.live_model_time:.2f} 秒 · 本地策略 {self.live_plan_ms or 0:.0f}ms · 输入及焦点等待 {self.live_input_ms:.0f}ms", "local")
                if sent:
                    if option:
                        planner.sent(recruit, option)
                        verifier.sent(recruit, option)
                        self.confirm_logged_action(powerlog, log_before, option, recruit,
                                                   planner, verifier)
                        if option.kind in ("buy", "choice", "spell"):
                            hand_followup = True
                        elif option.kind in ("play", "magnetize"):
                            hand_count = recruit.get("hand_count")
                            hand_followup = type(hand_count) is int and hand_count > 1
                    self.live_queue &= move.phase != "lobby"
                    choice = {"hero": "已点击英雄头像", "confirm": "已点击确认",
                              "free_option": "已点击免费选项"}.get(move.choice)
                    self.live_history.append(f"{move.phase} {choice or move.action} {move.reason}")
                    self.live_status = "已点击开始，等待匹配" if move.phase == "lobby" else "已发送客户端操作"
                    if choice:
                        self.live_status = f"{choice}，正在复查客户端画面"
                        interval = 0.22
                    self.log(choice or "实机操作", move.reason, "local" if move.phase == "recruit" else "model")
                    if move.action == "drag":
                        self.log("已发送按住拖拽", f"{move.gameplay_kind} · {move.point} → {move.destination} · 松开后等待牌区变化确认", "local")
                    last_observation = None
                else:
                    rejected = getattr(client, "last_rejection", "") or "画面已变化或失去焦点"
                    self.live_status = "输入未发送 · " + rejected
                    self.log("输入校验未通过", rejected, "local")
                    recovery = "上一操作未发送：" + rejected + "；请重新定位当前目标和拖拽终点，不要沿用旧坐标。"
                if move.phase == "recruit":
                    self.decision_log.record(recruit, observed_options, option, move.reason, planner.last_ranked,
                                             projections, "input_sent" if sent else "input_rejected", endpoint.key,
                                             planning=routes, advice=observed_advice,
                                             timing={"model_seconds": self.live_model_time, "planning_ms": self.live_plan_ms,
                                                     "input_and_focus_ms": self.live_input_ms,
                                                     "mouse_action": move.action, "source": move.point,
                                                     "destination": move.destination})
            retry_failed = False
            transition_check = getattr(client, "check_drag_transition", None)
            if (sent and move.phase == "recruit" and move.action == "drag" and option
                    and verifier.pending is not None
                    and option.kind in ("buy", "play", "sell", "spell", "magnetize")
                    and callable(transition_check)):
                try:
                    transition, fresh_frame = transition_check(identity, frame, move)
                except WindowUnavailable:
                    transition, fresh_frame = "unavailable", None
                if transition == "unchanged" and fresh_frame is not None:
                    if self.match_audit:
                        self.match_audit.record("recruit", "input_retry_no_visible_effect", recruit.get("turn"),
                                                option.kind)
                    retry_started = monotonic()
                    retried = self.send_live_move(client, identity, fresh_frame, move, revision, focus_budget=0)
                    retry_ms = round((monotonic() - retry_started) * 1000, 1)
                    if self.match_audit:
                        self.match_audit.record("recruit", "input_retry_sent" if retried else "input_retry_rejected",
                                                recruit.get("turn"), option.kind,
                                                timing={"input_ms": retry_ms})
                    if retried:
                        self.live_history.append(f"recruit {option.kind} bounded retry after unchanged target zones")
                        self.log("拖拽未见变化，复核后重试一次",
                                 f"源区和目标区连续两帧未变化 · {retry_ms:.0f}ms · 不再追加重试", "local")
                        if log_before is not None:
                            self.confirm_logged_action(powerlog, log_before, option, recruit,
                                                       planner, verifier)
                        if verifier.pending is not None:
                            try:
                                retry_transition, _ = transition_check(identity, fresh_frame, move)
                            except WindowUnavailable:
                                retry_transition = "unavailable"
                            if retry_transition != "changed":
                                hand_followup = False
                                recovery = (f"{option.kind} 拖拽和一次重试后均未确认效果；"
                                            "不能假定牌已进入手牌。重读本帧商店、手牌和金币，重新定位牌中心。")
                                self.live_status = "拖拽效果未确认，立即重新定位"
                                if self.match_audit:
                                    self.match_audit.record("recruit", "input_no_effect_reobserve",
                                                            recruit.get("turn"), option.kind,
                                                            result={"next_scope": "fast",
                                                                    "transition": retry_transition})
                                self.log("操作未生效，重新定位", recovery, "local")
                    else:
                        retry_failed = True
                        hand_followup = False
                        recovery = "上次拖拽重试被拒，重新观察商店与手牌，不假定购买成功。"
                        self.log("拖拽重试已放弃", "复核期间焦点或画面变化，不复用旧坐标", "local")
                elif transition == "changed":
                    self.log("拖拽后画面变化", "已跳过重试，下一帧按新画面确认效果", "local")
            if sent and move.follow_up and not retry_failed:
                with self.cv:
                    if not self.live_enabled or revision != self.revision:
                        continue
                    try:
                        played = client.play_bought_minion(identity, frame, move)
                    except WindowUnavailable:
                        played = False
                    if played:
                        self.live_history.append("recruit 已在复查手牌后继续打出随从")
                        self.log("连续操作", "观察到商店及手牌变化后，已尝试打出新随从")

    def confirm_logged_action(self, powerlog, before, option, state, planner, verifier):
        """Use bounded local log deltas to confirm a card action without model latency."""
        if not powerlog or before is None:
            return False
        card = lookup(option.name)
        card_id = card["id"] if card else (option.name if isinstance(option.name, str) and
                                            option.name.startswith("BG") else None)
        zone = {"buy": "shop", "play": "hand", "magnetize": "hand", "sell": "board"}.get(option.kind)
        visible = state.get(zone) if zone else None
        source_entity = None
        if (isinstance(visible, list) and type(option.from_slot) is int and
                0 <= option.from_slot < len(visible)):
            source = visible[option.from_slot]
            if isinstance(source, dict) and source.get("stats_source") == "matched_power_log":
                source_entity = source.get("entity_id")
        for attempt in range(4):
            powerlog.poll()
            if powerlog.confirm_transition(before, option.kind, card_id, option.from_slot,
                                           source_entity=source_entity):
                verdict = verifier.confirmed_from_local_log(option)
                if verdict.outcome != "confirmed":
                    return False
                if option.kind == "play":
                    after = dict(state)
                    board = list(state.get("board") or [])
                    hand = list(state.get("hand") or [])
                    played = (card["id"] if card else
                              hand[option.from_slot] if type(option.from_slot) is int and
                              0 <= option.from_slot < len(hand) else option.name)
                    board.append(played)
                    if type(option.from_slot) is int and 0 <= option.from_slot < len(hand):
                        hand.pop(option.from_slot)
                    after.update(board=board, hand=hand,
                                 board_count=len(board), hand_count=len(hand))
                    planner.confirmed(after, option)
                if self.match_audit:
                    self.match_audit.record("recruit", "effect_confirmed", state.get("turn"),
                                            option.kind,
                                            result={"source": "matched_power_log"})
                self.log("操作已由日志确认", f"{option.kind} · 实体区域迁移已记录", "local")
                return True
            if attempt < 3:
                sleep(.08)
        return False

    def send_deadline_end(self, client, revision):
        """One guarded fresh-frame end-turn attempt inside the reserved deadline margin."""
        if getattr(self, "coach_mode", False):
            return False
        try:
            identity, frame, _ = client.capture()
        except WindowUnavailable as exc:
            self.live_status = str(exc)
            return False
        move = Move("unknown", "click", OBSERVED_END_BUTTON, None,
                    "回合截止保护；仅尝试结束，不继续等待模型", gameplay_kind="end")
        try:
            return self.send_live_move(client, identity, frame, move, revision, focus_budget=0)
        except WindowUnavailable as exc:
            client.last_rejection = str(exc)
            self.live_status = str(exc)
            return False

    def send_live_move(self, client, identity, frame, move, revision, focus_budget=4.0):
        """Hold a short-lived decision through focus loss; client revalidates pixels."""
        if getattr(self, "coach_mode", False):
            client.last_rejection = "教练模式只提供建议，禁止游戏输入"
            return False
        expires = monotonic() + focus_budget
        waiting = False
        while True:
            if not self.live_enabled or revision != self.revision:
                return False
            if waiting and monotonic() >= expires:
                return False
            try:
                sent = client.act(identity, frame, move)
            except GameNotForeground as exc:
                if not waiting:
                    self.log("等待炉石恢复焦点", str(exc) + "；短暂保留已选动作，不重复请求模型")
                waiting = self.live_focus_lost = True
                self.live_status = "已选好动作，等待炉石焦点恢复"
                if monotonic() >= expires:
                    return False
                # Condition.wait releases the lock so Stop and UI focus recovery can run.
                self.cv.wait_for(lambda: not self.live_enabled or revision != self.revision,
                                 min(.10, max(0, expires - monotonic())))
                continue
            except WindowUnavailable as exc:
                client.last_rejection = str(exc)
                self.live_status = str(exc)
                return False
            if waiting:
                self.live_focus_lost = False
                self.log("焦点恢复后已复核", "沿用本次模型决策发送操作" if sent else "画面或目标已变化，放弃旧动作")
            return sent

    def begin_request(self, endpoint, context="", candidates=(), plan=None):
        revision = self.revision
        self.pending = True
        self.pending_revision = revision if plan else None
        self.api_status = "等待模型选招…" if plan else "正在测试连接…"
        self.calls += 1
        Thread(
            target=self.request_done, args=(endpoint, context, candidates, revision, plan),
            name="relay-request", daemon=True,
        ).start()

    def request_done(self, endpoint, context, candidates, revision, plan):
        result = None
        error = None
        try:
            result = ask_model(endpoint, context, candidates)
        except ValueError as exc:
            error = str(exc)
        except Exception:
            error = "请求处理失败。"
        with self.cv:
            self.pending = False
            self.pending_revision = None
            if result:
                self.input_tokens += result[2][0]
                self.output_tokens += result[2][1]
            if plan is None:
                if endpoint == self.endpoint:
                    self.verified = bool(result)
                    self.api_status = result[1] if result else error
            elif revision != self.revision or not self.running:
                self.log("已忽略过期的模型回复")
            else:
                fallback, reason = plan
                if error:
                    self.verified = False
                    self.api_status = error
                    self.execute(fallback, reason, "fallback")
                else:
                    self.api_status = "模型已返回合法动作。"
                    self.execute(result[0], result[1], "model")
            self.cv.notify()

    def execute(self, action, reason, source):
        label = action_label(action, self.view)
        turn = self.view["turn"]
        self.tavern.step(action)
        self.view = self.tavern.view()
        self.turn_actions += 1
        self.previous.append(label)
        stage = "选英雄" if turn == 0 else f"第 {turn} 回合"
        self.log(label, f"{stage} · {reason}", source)
        if self.temporary and self.view["turn"] > self.temporary[1]:
            self.temporary = None
            self.log(f"临时目标已结束，恢复「{self.goal}」")
        if self.finished():
            place = self.view["me"]["placement"]
            self.log(f"对局结束 · 第 {place} 名" if place else "对局结束")
            self.running = self.repeat
        self.next_action_at = monotonic() + (1.5 if self.finished() else self.delay / 1000)
        self.checkpoint()

    def decision(self):
        if self.finished():
            if self.repeat:
                self.start()
            else:
                self.running = False
            return
        view = self.view
        if self.turn != view["turn"]:
            self.turn = view["turn"]
            self.turn_actions = 0
        actions = self.tavern.legal()
        if not actions:
            self.running = False
            self.log("当前无可执行动作，已暂停")
            return
        goal = self.temporary[0] if self.temporary and self.temporary[1] == self.turn else self.goal
        fallback, reason = self.tavern.fallback(view, actions, goal)
        if self.turn_actions >= 24 and 0 in actions:
            self.execute(0, "达到回合决策步数上限。", "local")
            return
        api_ready = (
            self.mode != "local" and self.verified and self.calls < self.limit
            and not self.pending and self.turn_actions < 24 and len(actions) > 1
        )
        if api_ready and (self.mode == "action" or self.called_turn != self.turn):
            candidates = choose_candidates(actions, fallback)
            context = model_context(view, candidates, goal, fallback, list(self.previous))
            self.called_turn = self.turn
            self.begin_request(self.endpoint, context, candidates, (fallback, reason))
        else:
            self.execute(fallback, reason, "local")

    def run(self):
        with self.cv:
            while True:
                if not self.running or (self.pending and self.pending_revision == self.revision):
                    self.cv.wait()
                    continue
                wait = self.next_action_at - monotonic()
                if wait > 0:
                    self.cv.wait(wait)
                else:
                    try:
                        self.decision()
                    except Exception:
                        self.running = False
                        self.log("模拟器处理失败，已暂停")
                        logger.exception("Tavern decision failed")

    def snapshot(self):
        with self.cv:
            api_status = self.api_status
            if self.mode != "local" and self.calls >= self.limit and not self.pending:
                api_status = "请求额度用完，使用本地规则。"
            state = {
                "running": self.running, "finished": self.finished(), "repeat": self.repeat, "delay": self.delay,
                "goal": self.goal, "temporary": self.temporary, "events": list(self.events),
                "api": {
                    "base": base_url(self.endpoint) if self.endpoint else "",
                    "protocol": self.endpoint.protocol if self.endpoint else "chat",
                    "model": self.endpoint.model if self.endpoint else "",
                    "has_key": bool(self.endpoint and self.endpoint.key),
                    "verified": self.verified, "vision_verified": self.vision_verified,
                    "status": api_status, "mode": self.mode,
                    "pending": self.pending, "limit": self.limit, "output_limit": self.output_limit,
                    "calls": self.calls, "input": self.input_tokens, "output": self.output_tokens,
                },
                "game": None,
            }
            if self.view:
                me = self.view["me"]
                state["game"] = {
                    **{key: self.view[key] for key in ("turn", "phase", "alive", "version")},
                    **{key: me[key] for key in ("gold", "health", "armor", "tier", "placement")},
                    **{key: [display_card(card) for card in me[key]] for key in ("shop", "board", "hand")},
                    "hero": display_card(me["hero"]) if me["hero"] else None,
                    "options": [display_card(card) for card in (me.get("pending") or {}).get("options") or []],
                }
            return state
