"""Opponent history and local HDT integration controls."""
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .combat_journal import recent_sessions


def board_text(board):
    from .recruit import lookup
    rows = []
    for index, unit in enumerate(board or []):
        card = lookup(unit.get("name", ""))
        name = card.get("name_zh") or card.get("name") if card else unit.get("name", "未知牌")
        gold = " · 金色" if unit.get("golden") else ""
        effects = unit.get("effects") or " / ".join(unit.get("keywords") or [])
        rows.append(f"{index + 1}. {name}  {unit.get('atk', '?')}/{unit.get('hp', '?')}{gold}"
                    + (f" · {effects}" if effects else ""))
    return "\n".join(rows) or "空场"


class CombatUI:
    def build_combat_tabs(self, parent):
        self.history_tabs = ttk.Notebook(parent, style="History.TNotebook")
        self.history_tabs.grid(row=1, column=0, sticky="nsew", padx=8)
        self.opponent_tab = tk.Frame(self.history_tabs, background="#ffffff")
        self.odds_tab = tk.Frame(self.history_tabs, background="#ffffff")
        self.opponent_tree = self._battle_tree(self.opponent_tab, ("session", "turn", "opponent", "count"),
                                              ("对局", "回合", "对手", "随从数"))
        self.opponent_tree.bind("<<TreeviewSelect>>", self.show_opponent)
        self.opponent_detail = self._details(self.opponent_tab)
        self.odds_tree = self._battle_tree(self.odds_tab, ("turn", "opponent", "win", "tie", "loss"),
                                          ("回合", "对手", "胜", "平", "负"))
        self.odds_tree.bind("<<TreeviewSelect>>", self.show_odds)
        self.odds_detail = self._details(self.odds_tab)
        self.history_rows = []
        self.history_key = None
        self.archived_sessions = []
        self.last_session_id = None

    @staticmethod
    def _battle_tree(parent, columns, labels):
        frame = tk.Frame(parent, background="#ffffff")
        frame.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side="right", fill="y")
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse",
                            height=3, yscrollcommand=scroll.set, style="Battle.Treeview")
        for key, label in zip(columns, labels):
            tree.heading(key, text=label)
            tree.column(key, width=140 if key in ("opponent", "session") else 65, minwidth=42,
                        stretch=True, anchor="w" if key in ("opponent", "session") else "center")
        tree.pack(fill="both", expand=True)
        scroll.configure(command=tree.yview)
        return tree

    @staticmethod
    def _details(parent):
        frame = tk.Frame(parent, background="#ffffff")
        frame.pack(fill="both", expand=True, pady=(6, 0))
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side="right", fill="y")
        text = tk.Text(frame, wrap="word", height=4, relief="flat", state="disabled", padx=10, pady=6,
                        background="#f3f6fa", foreground="#19283d", font=("Microsoft YaHei UI", 9),
                        yscrollcommand=scroll.set)
        text.pack(fill="both", expand=True)
        scroll.configure(command=text.yview)
        return text

    @staticmethod
    def _set_detail(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", text)
        widget.configure(state="disabled")

    def update_combat_tabs(self, live):
        fights = live.get("fights", [])
        key = (live.get("session_id"), repr(fights))
        if key == self.history_key:
            return
        self.history_key = key
        if live.get("session_id") is not None and live.get("session_id") != self.last_session_id:
            self.archived_sessions = recent_sessions(self.runner.save_path.parent / "combat-history")
            self.last_session_id = live.get("session_id")
        rows = [("本局", row) for row in reversed(fights)]
        for session in self.archived_sessions:
            if session.get("session_id") == live.get("session_id"):
                continue
            label = session.get("started_at", "历史对局")[:16].replace("T", " ") + " UTC"
            rows.extend((label, row) for row in reversed(session.get("fights", [])) if isinstance(row, dict))
        self.history_rows = rows
        selected = self.opponent_tree.selection()
        for tree in (self.opponent_tree, self.odds_tree):
            tree.delete(*tree.get_children())
        for index, (label, row) in enumerate(rows):
            enemy = row.get("enemy_board", [])
            self.opponent_tree.insert("", "end", iid=str(index), values=(label, row.get("turn", "?"),
                                                                          row.get("opponent", "未知"), len(enemy)))
            odds = row.get("odds") if row.get("odds_signature") else None
            rates = tuple(f"{odds[k]:g}%" for k in ("win", "tie", "loss")) if odds else ("—", "—", "—")
            self.odds_tree.insert("", "end", iid=str(index), values=(row.get("turn", "?"), row.get("opponent", "未知"), *rates))
        if rows:
            choice = selected[0] if selected and int(selected[0]) < len(rows) else "0"
            self.opponent_tree.selection_set(choice)
            self.odds_tree.selection_set(choice)
            self.show_opponent()
            self.show_odds()
        else:
            self._set_detail(self.opponent_detail, "暂无记录。战斗开场读取到双方阵容后自动保存；重启后仍可查看。")
            self._set_detail(self.odds_detail, "等待双方攻击前阵容；由 Agent 后台计算，无需启动 HDT。")

    def show_opponent(self, _event=None):
        selection = self.opponent_tree.selection()
        if not selection:
            return
        label, row = self.history_rows[int(selection[0])]
        text = (f"{label} · 第 {row.get('turn')} 回合 · {row.get('opponent')} · 对手 {row.get('enemy_tier', '?')} 本\n"
                + board_text(row.get("enemy_board")) + "\n\n己方开战阵容\n" + board_text(row.get("my_board")))
        self._set_detail(self.opponent_detail, text)

    def show_odds(self, _event=None):
        selection = self.odds_tree.selection()
        if not selection:
            return
        label, row = self.history_rows[int(selection[0])]
        odds = row.get("odds")
        text = f"{label} · T{row.get('turn')} · {row.get('opponent')}\n"
        if odds:
            text += (f"来源：{odds['source']} · {odds.get('iterations') or '未知'} 次模拟\n"
                     + ("双方开战画面已核对。" if odds.get("verification") == "visible_boards_matched" else
                        f"对手阵容来自第 {odds.get('source_turn')} 回合，可能已经变化。")
                     + "此结果只适用于该场战斗，不能当作下一场胜率。")
            if odds.get("warnings"):
                text += "\n近似计算，未完整计入：\n" + "\n".join(odds["warnings"])
            if odds.get("engine_version"):
                text += f"\n计算库 {odds['engine_version']} · 游戏 {odds.get('game_version')} · Build {odds.get('card_build')}"
        else:
            text += "尚无匹配的模拟结果。可能双方攻击前阵容未读齐、计算尚未完成或战斗库版本不兼容。无需启动 HDT。"
        self._set_detail(self.odds_detail, text)

    def recheck_combat_engine(self):
        from .combat_engine import CombatEngine
        self.runner.combat_engine.close()
        self.runner.combat_engine = CombatEngine()
        self.engine_preview = self.runner.combat_engine
        self.engine_text.set("正在重新检查内置战斗库。")
