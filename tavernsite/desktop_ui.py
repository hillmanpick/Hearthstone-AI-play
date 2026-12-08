"""Native desktop presentation; game input and decision logic live elsewhere."""

import tkinter as tk
from tkinter import ttk
from .api_protocols import PROTOCOLS
from .combat_ui import CombatUI


BG = "#f3f5f8"
WHITE = "#ffffff"
INK = "#19283d"
MUTED = "#6b778b"
LINE = "#e4e9f0"
NAVY = "#142238"
SIDE_TEXT = "#b4c2d6"
TEAL = "#087f75"
FONT = "Microsoft YaHei UI"


class DesktopUI(CombatUI):
    def build(self):
        self.root.title("酒馆战棋 Agent · 实时教练")
        self.root.geometry("1180x800")
        self.root.minsize(1020, 740)
        self.root.configure(background=BG)
        self.app_icon = tk.PhotoImage(width=32, height=32)
        self.app_icon.put(NAVY, to=(0, 0, 32, 32))
        self.app_icon.put("#7fe2cc", to=(7, 8, 25, 12))
        self.app_icon.put("#7fe2cc", to=(14, 12, 18, 25))
        self.root.iconphoto(True, self.app_icon)
        self.root.option_add("*Font", (FONT, 10))
        self.root.option_add("*TCombobox*Listbox.background", WHITE)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)
        self.root.option_add("*TCombobox*Listbox.selectBackground", TEAL)
        self.root.option_add("*TCombobox*Listbox.selectForeground", WHITE)
        self._styles()
        self.badge = tk.StringVar(value="待启动")
        self.metric_calls = tk.StringVar(value="0 / 240")
        self.metric_latency = tk.StringVar(value="—")
        self.metric_actions = tk.StringVar(value="0")
        self.metric_fights = tk.StringVar(value="0")
        self.token_text = tk.StringVar(value="Token  0 入 / 0 出")
        self.action_detail = tk.StringVar(value="未确认 0 次")
        self.timing_text = tk.StringVar(value="连接模型后显示请求耗时")
        self.plan_display = tk.StringVar(value="启动后显示当前阵容方向与行动计划")
        self.combat_display = tk.StringVar(value="对局开始后记录开战阵容与操作结果")
        self.follow_log = tk.BooleanVar(value=True)
        self.engine_text = tk.StringVar(value="内置战斗计算")

        shell = tk.Frame(self.root, background=BG)
        shell.pack(fill="both", expand=True)
        sidebar = tk.Frame(shell, background=NAVY, width=292)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        self._sidebar(sidebar)

        main = tk.Frame(shell, background=BG)
        main.pack(side="left", fill="both", expand=True, padx=26, pady=22)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)
        header = tk.Frame(main, background=BG)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        tk.Label(header, text="实时教练", font=(FONT, 23, "bold"),
                 background=BG, foreground=INK).pack(anchor="w")
        tk.Label(header, text="看清每一步决策，掌握对局进度。", font=(FONT, 10),
                 background=BG, foreground=MUTED).pack(anchor="w", pady=(5, 0))

        current = self._card(main)
        current.grid(row=1, column=0, sticky="ew")
        current_body = tk.Frame(current, background=WHITE)
        current_body.pack(fill="both", expand=True, padx=20, pady=14)
        line = tk.Frame(current_body, background=WHITE)
        line.pack(fill="x")
        tk.Label(line, text="当前状态", background=WHITE, foreground=MUTED,
                 font=(FONT, 10)).pack(side="left")
        self.status_badge = tk.Label(line, textvariable=self.badge, background="#edf1f6",
                                     foreground=MUTED, font=(FONT, 9, "bold"), padx=11, pady=4)
        self.status_badge.pack(side="right")
        self.status_label = tk.Label(current_body, textvariable=self.live_status,
                                    background=WHITE, foreground=INK,
                                    font=(FONT, 14, "bold"), anchor="nw", justify="left", height=2)
        self.status_label.pack(fill="x", pady=(10, 7))
        self.plan_label = tk.Label(current_body, textvariable=self.plan_display, background=WHITE,
                                  foreground=MUTED, anchor="nw", justify="left", font=(FONT, 10), height=1)
        self.plan_label.pack(fill="x")
        current_body.bind("<Configure>", lambda e: (
            self.status_label.configure(wraplength=max(200, e.width)),
            self.plan_label.configure(wraplength=max(200, e.width))))

        metrics = tk.Frame(main, background=BG)
        metrics.grid(row=2, column=0, sticky="ew", pady=8)
        metrics.columnconfigure(tuple(range(4)), weight=1, uniform="metric")
        for index, (title, value, detail) in enumerate((
            ("模型请求", self.metric_calls, self.token_text),
            ("最近请求耗时", self.metric_latency, "秒 / 次"),
            ("建议次数", self.metric_actions, self.action_detail),
            ("开战记录", self.metric_fights, "场阵容已记录"),
        )):
            card = self._card(metrics)
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 5,
                                                                       0 if index == 3 else 5))
            tk.Label(card, text=title, background=WHITE, foreground=MUTED,
                     font=(FONT, 9)).pack(anchor="w", padx=14, pady=(10, 6))
            tk.Label(card, textvariable=value, background=WHITE, foreground=INK,
                     font=(FONT, 20, "bold")).pack(anchor="w", padx=14)
            label = tk.Label(card, background=WHITE, foreground=MUTED, font=(FONT, 8),
                             anchor="w", justify="left")
            label.configure(**({"textvariable": detail} if isinstance(detail, tk.Variable)
                               else {"text": detail}))
            label.pack(anchor="w", fill="x", padx=14, pady=(4, 10))
            card.bind("<Configure>", lambda e, item=label: item.configure(wraplength=max(90, e.width - 28)))

        history = self._card(main)
        history.grid(row=3, column=0, sticky="nsew")
        history.columnconfigure(0, weight=1)
        history.rowconfigure(1, weight=1)
        log_header = tk.Frame(history, background=WHITE)
        log_header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 10))
        tk.Label(log_header, text="实时运行日志", font=(FONT, 12, "bold"),
                 background=WHITE, foreground=INK).pack(side="left")
        ttk.Checkbutton(log_header, text="跟随最新", variable=self.follow_log,
                        style="Card.TCheckbutton", command=self._follow_latest).pack(side="right")
        self.build_combat_tabs(history)
        log_body = tk.Frame(self.history_tabs, background="#101d30")
        self.history_tabs.add(log_body, text="实时日志")
        self.history_tabs.add(self.opponent_tab, text="对手阵容")
        self.history_tabs.add(self.odds_tab, text="战斗胜率")
        scroll = ttk.Scrollbar(log_body, style="Log.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        self.log = tk.Text(log_body, state="disabled", wrap="word", height=8,
                           padx=14, pady=13, background="#101d30", foreground="#d8e2ef",
                           relief="flat", borderwidth=0, highlightthickness=0,
                           font=(FONT, 10), spacing1=4, spacing3=8,
                           selectbackground="#365277", yscrollcommand=scroll.set,
                           cursor="arrow", takefocus=True)
        self.log.pack(fill="both", expand=True)
        self.empty_log = tk.Label(log_body, text="等待第一条运行记录\n\n配置模型并启动后，在这里查看决策与操作结果。",
                                  background="#101d30", foreground="#8fa4bf", font=(FONT, 10),
                                  justify="center")
        self.empty_log.place(relx=.5, rely=.5, anchor="center")
        scroll.configure(command=self.log.yview)
        for tag, color in (("title", "#76d6c2"), ("warning", "#ffc785"), ("detail", "#c5d2e4")):
            self.log.tag_configure(tag, foreground=color)
        log_footer = tk.Frame(history, background=WHITE)
        log_footer.grid(row=2, column=0, sticky="ew", padx=16, pady=10)
        tk.Label(log_footer, textvariable=self.timing_text, background=WHITE, foreground=MUTED,
                 font=(FONT, 8)).pack(anchor="w")

        combat = tk.Label(main, textvariable=self.combat_display, background=BG, foreground=MUTED,
                          font=(FONT, 9), anchor="w", justify="left")
        combat.grid(row=4, column=0, sticky="ew", pady=(11, 10))
        combat.bind("<Configure>", lambda e: combat.configure(wraplength=max(200, e.width)))
        actions = tk.Frame(main, background=BG)
        actions.grid(row=5, column=0, sticky="ew")
        tk.Label(actions, text="你来操作 · 教练仅观察前台画面并提供建议", background=BG, foreground=MUTED,
                 font=(FONT, 9)).pack(side="left")
        self.start_button = ttk.Button(actions, text="开始策略教练", style="Primary.TButton",
                                       command=lambda: self.prepare(True))
        self.start_button.pack(side="right")
        self.stop_button = ttk.Button(actions, text="停止运行", style="Stop.TButton", command=self.stop)
        self.stop_button.pack(side="right", padx=(10, 10))
        self._floating_log()

    def _styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TButton", font=(FONT, 10), padding=(12, 8), borderwidth=0,
                        background="#e9edf3", foreground=INK, focusthickness=1, focuscolor=TEAL)
        style.map("TButton", background=[("active", "#dce5ee"), ("disabled", "#e9edf3")],
                  foreground=[("disabled", "#8c96a5")])
        style.configure("Primary.TButton", background=TEAL, foreground=WHITE,
                        font=(FONT, 11, "bold"), padding=(24, 12), focuscolor="#86d1c8")
        style.map("Primary.TButton", background=[("disabled", "#c4d9d5"), ("active", "#066b63")],
                  foreground=[("disabled", "#6a8b85")])
        style.configure("Stop.TButton", foreground="#b14747", background="#fae9e9", padding=(16, 12))
        style.map("Stop.TButton", background=[("disabled", "#e9edf3"), ("active", "#f5d7d7")],
                  foreground=[("disabled", "#8c96a5")])
        for widget in ("TEntry", "TCombobox", "TSpinbox"):
            name = "Side." + widget
            style.configure(name, fieldbackground="#22334c", background="#22334c", foreground=WHITE,
                            bordercolor="#3a4a62", lightcolor="#3a4a62", darkcolor="#3a4a62",
                            arrowcolor=SIDE_TEXT, padding=(9, 7), insertcolor=WHITE, selectbackground=TEAL)
            style.map(name, fieldbackground=[("disabled", "#1d2c42"), ("readonly", "#22334c")],
                      foreground=[("disabled", "#8595ad"), ("readonly", WHITE)],
                      bordercolor=[("focus", "#4cb6a8")], lightcolor=[("focus", "#4cb6a8")],
                      darkcolor=[("focus", "#4cb6a8")],
                      selectforeground=[("!disabled", WHITE)])
        style.configure("Side.TButton", background="#2b405c", foreground="#e6edf7",
                        font=(FONT, 9), padding=(7, 8))
        style.map("Side.TButton", background=[("disabled", "#203149"), ("active", "#375471")],
                  foreground=[("disabled", "#7e8fa7")])
        style.configure("Card.TCheckbutton", background=WHITE, foreground=MUTED, font=(FONT, 9))
        style.map("Card.TCheckbutton", background=[("active", WHITE)])
        style.configure("Log.Vertical.TScrollbar", background="#2d405b", troughcolor="#101d30",
                        borderwidth=0, arrowsize=12)
        style.map("Log.Vertical.TScrollbar", background=[("active", "#48607f")])
        style.configure("History.TNotebook", background=WHITE, borderwidth=0)
        style.configure("History.TNotebook.Tab", font=(FONT, 9), padding=(14, 7), background="#edf1f6")
        style.map("History.TNotebook.Tab", background=[("selected", "#dff1ed")], foreground=[("selected", TEAL)])
        style.configure("Battle.Treeview", font=(FONT, 9), rowheight=27, fieldbackground=WHITE,
                        background=WHITE, foreground=INK)
        style.configure("Battle.Treeview.Heading", font=(FONT, 9, "bold"), padding=5)

    @staticmethod
    def _card(parent):
        return tk.Frame(parent, background=WHITE, highlightbackground=LINE, highlightthickness=1)

    def _sidebar(self, sidebar):
        canvas = tk.Canvas(sidebar, background=NAVY, highlightthickness=0, width=280)
        scroll = ttk.Scrollbar(sidebar, command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scroll.set)
        content = tk.Frame(canvas, background=NAVY)
        window = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))
        body = tk.Frame(content, background=NAVY)
        body.pack(fill="both", expand=True, padx=18, pady=20)
        brand = tk.Frame(body, background=NAVY)
        brand.pack(fill="x")
        mark = tk.Canvas(brand, width=37, height=37, background=NAVY, highlightthickness=0)
        mark.pack(side="left", padx=(0, 10))
        mark.create_rectangle(0, 0, 37, 37, fill="#1b554f", outline="")
        mark.create_line(9, 12, 28, 12, fill="#7fe2cc", width=3)
        mark.create_line(18, 12, 18, 27, fill="#7fe2cc", width=3)
        tk.Label(brand, text="TAVERN", font=("Segoe UI", 16, "bold"), background=NAVY,
                 foreground=WHITE).pack(anchor="w")
        tk.Label(body, text="酒馆战棋 · 桌面对局助手", background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 9)).pack(anchor="w", pady=(9, 22))

        self._side_heading(body, "模型连接")
        self.fields = []
        self.protocol_box = ttk.Combobox(body, textvariable=self.protocol, values=list(PROTOCOLS.values()),
                                         state="readonly", style="Side.TCombobox", width=22)
        self.protocol_box.pack(fill="x", pady=(8, 0))
        self.protocol_box.bind("<<ComboboxSelected>>", self.change_protocol)
        for label, variable, hidden in (("中转站地址 · Base URL", self.base, False),
                                        ("API Key", self.key, True)):
            tk.Label(body, text=label, background=NAVY, foreground=SIDE_TEXT,
                     font=(FONT, 9)).pack(anchor="w", pady=(9, 5))
            field = ttk.Entry(body, textvariable=variable, show="•" if hidden else "",
                              style="Side.TEntry")
            field.pack(fill="x")
            self.fields.append(field)
        tk.Label(body, text="模型", background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 9)).pack(anchor="w", pady=(9, 5))
        self.model_box = ttk.Combobox(body, textvariable=self.model, style="Side.TCombobox")
        self.model_box.pack(fill="x")
        self.fields.append(self.model_box)
        row = tk.Frame(body, background=NAVY)
        row.pack(fill="x", pady=(10, 7))
        row.columnconfigure((0, 1), weight=1, uniform="connect")
        self.load_button = ttk.Button(row, text="获取模型", style="Side.TButton", command=self.fetch_models)
        self.load_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.test_button = ttk.Button(row, text="测试图片连接", style="Side.TButton",
                                      command=lambda: self.prepare(False))
        self.test_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.api_label = tk.Label(body, textvariable=self.api_status, background=NAVY,
                                  foreground="#88cbbb", font=(FONT, 8), wraplength=246,
                                  anchor="w", justify="left", height=2)
        self.api_label.pack(fill="x")
        persistence = tk.Frame(body, background=NAVY)
        persistence.pack(fill="x", pady=(5, 0))
        persistence.columnconfigure((0, 1), weight=1, uniform="saved-connection")
        self.save_connection_button = ttk.Button(persistence, text="保存连接", style="Side.TButton",
                                                  command=self.save_connection)
        self.save_connection_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.forget_connection_button = ttk.Button(persistence, text="清除已保存", style="Side.TButton",
                                                    command=self.forget_connection)
        self.forget_connection_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        tk.Label(body, textvariable=self.settings_status, background=NAVY, foreground="#88cbbb",
                 font=(FONT, 8), wraplength=225, justify="left", anchor="w").pack(fill="x", pady=(6, 0))
        tk.Frame(body, background="#2b3a50", height=1).pack(fill="x", pady=(11, 14))

        self._side_heading(body, "对局偏好")
        tk.Label(body, text="对局目标", background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 9)).pack(anchor="w", pady=(10, 5))
        self.objective_label = tk.Label(body, textvariable=self.goal, background="#1b554f", foreground="#9aead9",
                                        font=(FONT, 11, "bold"), padx=10, pady=8, anchor="w")
        self.objective_label.pack(fill="x")
        tk.Label(body, text="争取第一；保血、升本与买刷自动判断", background=NAVY,
                 foreground=SIDE_TEXT, font=(FONT, 8), wraplength=224,
                 justify="left", anchor="w").pack(fill="x", pady=(6, 0))
        choices = tk.Frame(body, background=NAVY)
        choices.pack(fill="x", pady=(10, 0))
        choices.columnconfigure(0, weight=1)
        tk.Label(choices, text="阵容偏好", background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 9)).grid(row=0, column=0, sticky="w", pady=(0, 5))
        from .recruit import TRIBES
        self.tribe_box = ttk.Combobox(choices, textvariable=self.tribe, values=list(TRIBES.values()),
                                     width=6, state="readonly", style="Side.TCombobox")
        self.tribe_box.grid(row=1, column=0, sticky="ew")
        limits = tk.Frame(body, background=NAVY)
        limits.pack(fill="x", pady=(12, 0))
        tk.Label(limits, text="单局请求上限", background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 9)).pack(side="left")
        ttk.Spinbox(limits, textvariable=self.limit, from_=1, to=9999, width=6,
                     style="Side.TSpinbox").pack(side="right")

        footer = tk.Frame(body, background=NAVY)
        footer.pack(fill="x", pady=(14, 0))
        ttk.Button(footer, text="预览游戏悬浮窗", style="Side.TButton", command=self.preview_overlay).pack(fill="x", pady=(0, 7))
        ttk.Button(footer, text="检查内置战斗计算", style="Side.TButton", command=self.recheck_combat_engine).pack(fill="x")
        tk.Label(footer, textvariable=self.engine_text, background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 8), wraplength=225, anchor="w", justify="left").pack(fill="x", pady=(7, 2))
        tk.Label(footer, text="API Key 使用当前 Windows 账户加密保存", background=NAVY, foreground="#8497b1",
                 font=(FONT, 8)).pack(anchor="w", pady=(9, 0))
        self.catalog_button = ttk.Button(footer, text="检查牌库更新", style="Side.TButton",
                                         command=self.update_catalog)
        self.catalog_button.pack(fill="x", pady=(8, 0))
        tk.Label(footer, textvariable=self.catalog_text, background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 8), wraplength=246, anchor="w", justify="left").pack(fill="x", pady=(8, 0))

    @staticmethod
    def _side_heading(parent, text):
        tk.Label(parent, text=text, background=NAVY, foreground=WHITE,
                 font=(FONT, 10, "bold")).pack(anchor="w")

    def _floating_log(self):
        self.overlay_width, self.overlay_height = 360, 410
        self.live_panel = tk.Toplevel(self.root)
        self.live_panel.withdraw()
        self.live_panel.title("酒馆助手 · 策略建议")
        self.live_panel.geometry(f"{self.overlay_width}x{self.overlay_height}")
        self.live_panel.resizable(False, False)
        self.live_panel.configure(background=NAVY)
        self.live_panel.protocol("WM_DELETE_WINDOW", self.stop)
        panel = tk.Frame(self.live_panel, background=NAVY)
        panel.pack(fill="both", expand=True, padx=8, pady=7)
        top = tk.Frame(panel, background=NAVY)
        top.pack(fill="x")
        self.panel_mode = tk.StringVar(value="●  教练 · 你来操作")
        tk.Label(top, textvariable=self.panel_mode, background=NAVY, foreground="#7fe2cc",
                 font=(FONT, 8, "bold")).pack(side="left")
        tk.Label(top, text="F8 停止 · 点击穿透", background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 8)).pack(side="right")
        self.panel_status = tk.StringVar()
        tk.Label(panel, textvariable=self.panel_status, background=NAVY, foreground=WHITE,
                 font=(FONT, 9, "bold"), wraplength=335, justify="left", anchor="w", height=3).pack(fill="x", pady=4)
        self.coach_detail = tk.StringVar(value="等待读取当前局面；不执行点击或拖拽。")
        tk.Label(panel, textvariable=self.coach_detail, background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 8), wraplength=335, justify="left", anchor="nw", height=8).pack(fill="x")
        self.panel_odds = tk.StringVar(value="战斗胜率：等待本场模拟")
        tk.Label(panel, textvariable=self.panel_odds, background="#1d3549", foreground="#8ee0cf",
                 font=(FONT, 8), wraplength=265, justify="left", anchor="w", height=3, padx=5).pack(fill="x", pady=(0, 4))
        self.panel_opponent = tk.StringVar(value="对手阵容：等待开战记录")
        tk.Label(panel, textvariable=self.panel_opponent, background=NAVY, foreground=SIDE_TEXT,
                 font=(FONT, 8), wraplength=275, justify="left", anchor="w", height=2).pack(fill="x")
        self.panel_log = tk.Text(panel, height=4, wrap="word", state="disabled", font=(FONT, 8),
                                background=NAVY, foreground=SIDE_TEXT, relief="flat", highlightthickness=0)
        self.panel_log.pack(fill="both", expand=True)

    def update_dashboard(self, api, live):
        if live.get("coach_mode"):
            advice = live.get("coach_advice") or {}
            self.panel_mode.set("●  实时教练 · 你来操作" if live["active"] else "●  教练已停止")
            if advice.get("valid"):
                detail = ("原因：" + advice.get("reason", "") +
                          "\n备选：" + (" / ".join(advice.get("alternatives", [])) or "暂无足够证据比较") +
                          "\n随后：" + advice.get("next_condition", "重新分析") +
                          "\n需核对：" + ("、".join(advice.get("uncertainty", [])) or "按可见信息推荐，不保证全局最优") +
                          "\n观察时间：" + advice.get("observed_at", "")[-14:] +
                          f" · 耗时 {advice.get('model_seconds', 0):.1f}s")
            else:
                detail = "当前没有有效建议。\n局面变化、切换窗口或建议过期后会重新分析。\n教练不执行鼠标输入、不自动开局。"
            self.coach_detail.set(detail)
            self.panel_status.set(advice.get("first") or live["status"])
        self.update_combat_tabs(live)
        self.engine_text.set(live.get("engine_status", "内置战斗计算等待阵容"))
        estimate = live.get("estimate") or "等待双方开战阵容 · 内置计算"
        self.panel_odds.set(estimate)
        fights = live.get("fights", [])
        if fights:
            last = fights[-1]
            self.panel_opponent.set(f"T{last['turn']} · {last['opponent']} · {len(last['enemy_board'])} 个随从已记录")
        request_limit = api["limit"] if api.get("has_key") else (self.limit.get().strip() or "—")
        self.metric_calls.set(f"{api['calls']} / {request_limit}")
        self.metric_latency.set(f"{live['model_time']:.1f}" if live["model_time"] is not None else "—")
        self.metric_actions.set(str(live.get("coach_suggestions", 0) if live.get("coach_mode") else live["confirmed_actions"]))
        self.metric_fights.set(str(live["recorded_fights"]))
        self.token_text.set(f"Token  {api['input']:,} 入 / {api['output']:,} 出")
        self.action_detail.set("仅提供建议 · 你来操作" if live.get("coach_mode") else f"未确认 {live['unresolved_actions']} 次")
        self.plan_display.set(live["plan"] or "启动后显示当前阵容方向与行动计划")
        self.combat_display.set(live["estimate"] or
                               "购买、出牌等操作将通过后续画面确认；开战后记录对手阵容。")
        timings = []
        if live.get("plan_ms") is not None:
            timings.append(f"本地策略 {live['plan_ms']:.0f} ms")
        if live.get("input_ms") is not None:
            timings.append(f"最近输入 {live['input_ms']:.0f} ms")
        self.timing_text.set("  ·  ".join(timings) or "连接模型后显示请求与本地执行耗时")
        if getattr(self, "starting", False):
            text, bg, fg = "正在初始化", "#e8efff", "#3c64aa"
        elif getattr(self, "startup_failed", False):
            text, bg, fg = "初始化失败", "#fae9e9", "#b14747"
        elif self.handoff is not None:
            text, bg, fg = "连接游戏", "#fff3db", "#997029"
        elif live["active"] and live["focus_lost"]:
            text, bg, fg = "等待前台", "#fff3db", "#997029"
        elif live["active"]:
            text, bg, fg = "运行中", "#e0f4ed", TEAL
        elif self.probe is not None:
            text, bg, fg = "测试连接", "#e8efff", "#3c64aa"
        elif live["busy"]:
            text, bg, fg = "正在停止", "#fff3db", "#997029"
        else:
            text, bg, fg = "待启动", "#edf1f6", MUTED
        self.badge.set(text)
        self.status_badge.configure(background=bg, foreground=fg)

    def _follow_latest(self):
        if self.follow_log.get():
            self.log.see("end")

    def append_events(self, events):
        self.empty_log.place_forget()
        for log, cap in ((self.log, 300), (self.panel_log, 36)):
            log.configure(state="normal")
            for event in events:
                warning = any(word in event["title"] for word in ("失败", "超时", "未通过", "未确认", "失去"))
                if log is self.log:
                    log.insert("end", event["title"] + "\n", "warning" if warning else "title")
                    if event["detail"]:
                        log.insert("end", event["detail"] + "\n", "detail")
                else:
                    log.insert("end", f"{event['title']}  {event['detail']}\n")
            if int(log.index("end").split(".")[0]) > cap:
                log.delete("1.0", f"end-{cap}lines")
            if log is self.panel_log or self.follow_log.get():
                log.see("end")
            log.configure(state="disabled")
