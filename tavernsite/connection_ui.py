"""Local connection preferences shared by every desktop executable version."""
from tavern_agent import Endpoint
from .api_protocols import PROTOCOLS
from .connection_settings import ConnectionSettings, SettingsError
from .recruit import TRIBES


class ConnectionPreferences:
    def restore_connection(self):
        settings, warning = self.settings_store.load()
        self.apply_restored_connection(settings, warning)

    def apply_restored_connection(self, settings, warning):
        if settings is not None:
            self.base.set(settings.base)
            self.key.set(settings.key)
            self.model.set(settings.model)
            self.protocol.set(PROTOCOLS[settings.protocol])
            self.limit.set(str(settings.limit))
            self.tribe.set(TRIBES.get(settings.tribe, TRIBES["Auto"]))
            self.last_saved_settings = settings if not warning else None
            self.api_status.set("已恢复本地连接；首次运行请测试图片连接。")
            self.settings_status.set(warning or "已恢复本地连接 · Key 由 Windows 加密")
        elif warning:
            self.settings_status.set(warning)

    def connection_preferences(self):
        base, model, key = self.base.get().strip(), self.model.get().strip(), self.key.get().strip()
        if not base:
            raise SettingsError("请先填写中转站地址。")
        protocol = self.protocol_id()
        # Empty model IDs can be saved before fetching the model list.
        Endpoint.make(base, model or "model-list", key, 2400, protocol)
        try:
            limit = int(self.limit.get())
        except ValueError:
            raise SettingsError("请求上限必须是 1–9999 的整数。") from None
        if not 1 <= limit <= 9999:
            raise SettingsError("请求上限必须是 1–9999 的整数。")
        tribe = next((name for name, label in TRIBES.items() if label == self.tribe.get()), "Auto")
        return ConnectionSettings(base=base, model=model, key=key, protocol=protocol, limit=limit, tribe=tribe)

    def save_connection(self, silent=False):
        try:
            settings = self.connection_preferences()
            if settings != self.last_saved_settings:
                self.settings_store.save(settings)
                self.last_saved_settings = settings
            self.settings_status.set("连接已保存本地 · Key 由 Windows 加密")
            return True
        except (ValueError, OSError) as exc:
            # These errors are deliberately written without addresses, keys or upstream responses.
            self.settings_status.set("自动保存未完成；请填写有效连接后点击保存。" if silent else str(exc))
            return False

    def forget_connection(self):
        if self.runner.live_snapshot()["busy"] or self.probe is not None or self.listing:
            self.settings_status.set("请先停止对局或等待连接请求结束，再清除配置。")
            return
        try:
            self.settings_store.clear()
        except SettingsError as exc:
            self.settings_status.set(str(exc))
            return
        self.runner.command({"operation": "save_api", "base": "", "model": "", "key": "", "limit": 240,
                             "output_limit": 2400, "protocol": "chat"})
        self.last_saved_settings = None
        self.base.set("")
        self.key.set("")
        self.model.set("")
        self.model_box.configure(values=())
        self.api_status.set("已清除连接；请填写新的模型接口。")
        self.settings_status.set("已清除本地连接及已保存的 Key")
