"""Read-only advice: one vision worker; local frames invalidate stale suggestions."""
import json
from datetime import datetime, timedelta
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic

from PIL import ImageChops

from .live import RetryableVisionError, request_move
from .recruit import ACTION_NAMES, RecruitStrategy, int_field, observed_minion
from .turn_plan import plan_turn
from .windows_game import WindowUnavailable, GameNotForeground


def scene_changed(before, after):
    if before.size != after.size:
        return True
    # Exclude the clock and left sidebar. Compare card/hand/resource regions;
    # a cursor or a single animated pixel must not invalidate every response.
    for box in ((.23, .25, .77, .46), (.25, .50, .75, .68),
                (.34, .81, .68, .96), (.63, .91, .83, .99)):
        pixels = tuple(round(v * (before.width if i % 2 == 0 else before.height))
                       for i, v in enumerate(box))
        a = before.crop(pixels).resize((80, 28)).convert("L")
        b = after.crop(pixels).resize((80, 28)).convert("L")
        if sum(ImageChops.difference(a, b).histogram()[40:]) / (80 * 28) > .18:
            return True
    return False


def describe(option):
    label = ACTION_NAMES.get(option.kind, option.kind)
    slot = f"第 {option.from_slot + 1} 张" if option.from_slot is not None else ""
    zone = "商店" if option.kind == "buy" else "手牌" if option.kind in ("play", "spell", "magnetize") else "场上"
    target = f" → {option.target_name}" if option.target_name else ""
    card = observed_minion(option)
    name = (card.get("name_zh") or card.get("name")) if card else option.name
    return f"{label} {zone + slot + ' ' if slot else ''}{name or label}{target}".strip()


def make_advice(move, planner, captured_at, now, latency):
    state = dict(move.recruit_state)
    seconds = int_field(state, "seconds", 0, 120)
    age = max(0, now - captured_at)
    if seconds is not None:
        state["seconds"] = max(0, seconds - int(age))
        if age >= seconds:
            return None
    known = move.phase == "recruit"
    next_step = "画面变化后重新分析；后续动作只作条件计划。"
    if known:
        routes = plan_turn(state, move.options, budget=.06)
        option, reason = planner.decide(state, move.options, turn_plans=routes, advice=move.advice)
        if option is None:
            first = "局面尚未读清，请勿依据旧建议操作"
            alternatives, sequence = [], []
        else:
            first = describe(option)
            alternatives = []
            for kind, name, _ in planner.last_ranked:
                other = next((x for x in move.options if x.kind == kind and x.name == name and x != option), None)
                if other and describe(other) not in alternatives:
                    alternatives.append(describe(other))
                if len(alternatives) >= 2: break
            if move.advice and move.advice.alternative:
                alternatives.append("模型比较：" + move.advice.alternative)
            # Search paths may contain unobserved draws and are deliberately
            # not presented as instructions to carry out blindly.
            sequence = [first]
            if option.kind == "buy":
                next_step = "买入后，确认手牌出现该牌；场上有空位时评估上场，再重算剩余金币。"
            elif option.kind in ("play", "spell", "power", "activate", "choice"):
                next_step = "先完成这一项；目标、发现结果或牌面变化后，等待新建议。"
    else:
        option = None
        reason = move.reason or "按当前可见阶段判断。"
        sequence, alternatives = [], []
        first = {"home": "请手动进入酒馆战棋", "lobby": "准备好后，请手动点击开始",
                 "queue": "正在匹配，等待进入对局", "combat": "正在战斗，等待下个招募回合",
                 "result": "已看到结算；准备下一局时手动返回大厅"}.get(move.phase, "等待识别清晰画面")
        if move.phase == "choose" and move.action == "click":
            first = "确认当前已选英雄" if move.choice == "confirm" else "选择画面标出的免费英雄"
            # The model's observed position is a visual reference only.
            if move.point:
                first += f"（从左约 {move.point[0] / 10:g}%、从上约 {move.point[1] / 10:g}%）"
    uncertain = []
    if known:
        for field in ("gold", "tier", "seconds", "board_count", "hand_count"):
            if state.get(field) is None: uncertain.append(field)
        if option and option.anonymous: uncertain.append("卡名未识别，只按可见身材与费用估值")
        if option and observed_minion(option) is None and option.kind not in ("end", "freeze", "refresh", "upgrade"):
            uncertain.append("效果未完整核对")
    lifetime = min(12.0, max(0.0, seconds - age - 1)) if seconds is not None else 12.0
    if lifetime <= 0: return None
    valid = move.phase not in ("unknown",) and (not known or option is not None)
    return {"mode": "coach", "valid": valid, "phase": move.phase, "turn": state.get("turn"),
            "first": first, "reason": reason, "steps": sequence, "alternatives": alternatives,
            "next_condition": next_step, "uncertainty": uncertain,
            "confidence": "需核对" if uncertain or not valid else "按当前已识别信息推荐",
            "observed_at": (datetime.now().astimezone() - timedelta(seconds=age)).isoformat(timespec="seconds"),
            "capture_age_seconds": round(age, 2), "model_seconds": round(latency, 2),
            "expires_at_monotonic": now + lifetime,
            "disclaimer": "局部推荐，不保证全局最优；不执行游戏输入。"}


class CoachSession:
    def __init__(self, runner, client, powerlog=None, *, clock=monotonic, request=request_move):
        self.runner, self.client, self.powerlog = runner, client, powerlog
        self.clock, self.request = clock, request
        self.queue = SimpleQueue()
        self.pending = None
        self.advice_frame = None
        self.last_frame = None
        self.last_request_at = -100.0
        self.next_request_at = 0.0
        self.failures = 0
        self.generation = 0
        self.planner = RecruitStrategy(runner.live_tribe)

    def clear(self, reason):
        runner = self.runner
        with runner.cv:
            if runner.coach_advice.get("valid"):
                runner.coach_advice = {"mode": "coach", "valid": False, "first": reason}
                runner.live_plan = reason
                runner.log("建议已失效", reason, "local")
            runner.live_status = reason
        self.persist({"mode": "coach", "valid": False, "first": reason})

    def persist(self, advice):
        path = self.runner.save_path.parent / "coach-advice.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".pending.json")
            temp.write_text(json.dumps(advice, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)
        except OSError:
            pass

    def publish(self, advice, frame):
        runner = self.runner
        with runner.cv:
            if not runner.live_enabled: return
            runner.coach_advice = advice
            if advice["valid"]:
                runner.coach_suggestions += 1
            runner.live_phase = advice["phase"]
            runner.live_plan = advice["first"]
            runner.live_status = "教练建议已更新 · 由你操作"
            runner.log("下一步建议", advice["first"], "local")
            runner.log("建议理由", advice["reason"], "local")
            if advice["alternatives"]:
                runner.log("备选方案", " / ".join(advice["alternatives"]), "local")
            if runner.match_audit:
                runner.match_audit.record(advice["phase"], "coach_advice", advice["turn"],
                                          result={"first": advice["first"], "valid": advice["valid"],
                                                  "model_seconds": advice["model_seconds"]})
        self.advice_frame = frame.copy()
        # This supplemental local record contains advice, never API secrets.
        self.persist(advice)

    def launch(self, identity, frame, image, now):
        runner = self.runner
        with runner.cv:
            if runner.calls >= runner.limit:
                self.clear("请求额度已用完；教练已停止")
                runner.live_enabled = False
                return
            runner.calls += 1
            endpoint, revision = runner.endpoint, runner.revision
            runner.live_status = "正在分析当前局面 · 你可继续操作"
        self.generation += 1
        token = self.generation
        self.pending = (token, identity, frame.copy(), now, revision)
        self.last_request_at = now
        def work():
            try:
                value = self.request(endpoint, image, "赢下对局", [], True,
                                     scope="coach", timeout_seconds=12)
                self.queue.put((token, value, None))
            except Exception as exc:
                self.queue.put((token, None, exc))
        Thread(target=work, name="coach-vision", daemon=True).start()

    def tick(self):
        runner = self.runner
        now = self.clock()
        try:
            identity, frame, image = self.client.capture()
            runner.live_focus_lost = False
        except WindowUnavailable as exc:
            runner.live_focus_lost = isinstance(exc, GameNotForeground)
            self.clear("请将炉石置于前台以观察；教练不会自动切换窗口")
            # Discard an in-flight reply after focus changes, even if the
            # foreground is restored before that reply arrives.
            if self.pending:
                p = self.pending
                self.pending = (*p[:4], -1)
            return
        if runner.coach_advice.get("valid"):
            expired = now >= runner.coach_advice["expires_at_monotonic"]
            if expired or self.advice_frame is not None and scene_changed(self.advice_frame, frame):
                self.clear("局面变化或建议过期，正在重新分析")
        try:
            token, reply, error = self.queue.get_nowait()
        except Empty:
            token = None
        if token is not None and self.pending and token == self.pending[0]:
            _, original_identity, original_frame, captured_at, revision = self.pending
            self.pending = None
            self.last_frame = original_frame
            if revision != runner.revision or not runner.live_enabled:
                self.next_request_at = now
                return
            if error:
                self.failures += 1
                self.clear("模型连接暂时失败，教练将自动重试")
                self.next_request_at = now + min(12, 2 * self.failures)
                with runner.cv:
                    runner.log("教练分析失败", f"{type(error).__name__} · 重试 {self.failures}；未发送游戏输入")
                    if runner.match_audit:
                        runner.match_audit.record(runner.live_phase, "coach_request_failed",
                                                  result={"category": getattr(error, "category", type(error).__name__)})
                if isinstance(error, ValueError) and not isinstance(error, RetryableVisionError):
                    self.clear("模型配置错误，请检查中转站连接；教练已停止")
                    runner.live_enabled = False
                return
            move, tokens = reply
            self.failures = 0
            with runner.cv:
                runner.input_tokens += tokens[0]
                runner.output_tokens += tokens[1]
                runner.live_model_time = round(now - captured_at, 2)
            if original_identity != identity or scene_changed(original_frame, frame):
                self.clear("分析期间局面已变化，旧建议已丢弃")
                self.next_request_at = now
                return
            if self.powerlog:
                self.powerlog.poll()
            # Only corroborate visible fields; never infer hidden opponent cards.
            state = runner.state_memory.observe(move.recruit_state, self.powerlog) if move.phase == "recruit" else {}
            from dataclasses import replace
            move = replace(move, recruit_state=state)
            advice = make_advice(move, self.planner, captured_at, now, now - captured_at)
            if advice:
                self.publish(advice, frame)
            else:
                self.clear("回复已超过当前回合时限，正在读取新局面")
            if move.phase == "combat" and move.board_info:
                runner.live_memory.observe(move.phase, move.board_info)
                runner.save_combat_history()
                if move.board_info.get("before_attacks"):
                    runner.combat_engine.submit(move.board_info)
            if move.phase == "result" and move.action == "done":
                runner.live_result = f"第 {move.placement} 名" if move.placement else "已看到结算"
                if runner.match_audit:
                    runner.match_audit.record("result", "observed_result", result={"placement": move.placement})
                runner.live_enabled = False
                return
        changed = self.last_frame is None or scene_changed(self.last_frame, frame)
        if (not self.pending and now >= self.next_request_at and
                (changed or now - self.last_request_at >= 8)):
            self.launch(identity, frame, image, now)

    def run(self, deadline):
        while self.runner.live_enabled and self.clock() < deadline:
            self.tick()
            with self.runner.cv:
                self.runner.cv.wait_for(lambda: not self.runner.live_enabled, .4)
        self.clear("教练已停止；旧建议不再有效")
