"""Version-independent local settings; API keys use Windows current-user DPAPI."""
import base64
import ctypes
import json
import os
import tempfile
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from .api_protocols import PROTOCOLS

ENTROPY = b"TavernAgent.ConnectionSettings.v1"


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class ConnectionSettings:
    base: str = ""
    model: str = ""
    key: str = field(default="", repr=False)
    protocol: str = "chat"
    limit: int = 240
    tribe: str = "Auto"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data, encrypt):
    if os.name != "nt":
        raise SettingsError("此版本的密钥加密需要 Windows，未保存密钥。")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    method = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    method.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    method.restype = wintypes.BOOL
    source_buffer = ctypes.create_string_buffer(data)
    entropy_buffer = ctypes.create_string_buffer(ENTROPY)
    source = DATA_BLOB(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    entropy = DATA_BLOB(len(ENTROPY), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = DATA_BLOB()
    try:
        # UI_FORBIDDEN only: do not enable LOCAL_MACHINE protection.
        if not method(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(output)):
            raise SettingsError("Windows 无法加密密钥。" if encrypt else
                                "无法解密本地密钥，请在当前 Windows 账户下重新填写并保存。")
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        ctypes.memset(source_buffer, 0, len(source_buffer))
        if output.pbData:
            ctypes.memset(output.pbData, 0, output.cbData)
            kernel.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def settings_path():
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / "AppData" / "Local"
    return root / "TavernAgentDjango" / "connection.json"


def validate(settings):
    if (not isinstance(settings, ConnectionSettings)
            or any(not isinstance(value, str) or len(value) > 2048 for value in
                   (settings.base, settings.model, settings.key, settings.protocol, settings.tribe))
            or settings.protocol not in PROTOCOLS or type(settings.limit) is not int
            or not 1 <= settings.limit <= 9999):
        raise SettingsError("连接设置格式不正确，未覆盖已保存配置。")


class ConnectionStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else settings_path()

    def save(self, settings):
        validate(settings)
        encrypted = base64.b64encode(_dpapi(settings.key.encode("utf-8"), True)).decode("ascii") if settings.key else ""
        data = {"schema": 1, "protection": "windows-dpapi-current-user", "base": settings.base,
                "model": settings.model, "protocol": settings.protocol, "limit": settings.limit,
                "tribe": settings.tribe, "key_dpapi": encrypted}
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".connection-", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
        except OSError:
            raise SettingsError("连接设置保存失败，请检查本地应用目录权限。") from None
        finally:
            if temporary is not None:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass

    def load(self):
        try:
            if not self.path.exists():
                return None, ""
            if self.path.stat().st_size > 65536:
                raise ValueError
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or data.get("schema") != 1
                    or data.get("protection") != "windows-dpapi-current-user"
                    or "key" in data or "api_key" in data):
                raise ValueError
            settings = ConnectionSettings(base=data.get("base", ""), model=data.get("model", ""),
                                          protocol=data.get("protocol", "chat"), limit=data.get("limit", 240),
                                          tribe=data.get("tribe", "Auto"))
            validate(settings)
            encrypted = data.get("key_dpapi", "")
            if not isinstance(encrypted, str) or len(encrypted) > 40000:
                raise ValueError
        except (OSError, ValueError, TypeError):
            return None, "本地连接设置无法读取，已保留原文件，请重新填写后保存。"
        try:
            raw = base64.b64decode(encrypted, validate=True) if encrypted else b""
            key = _dpapi(raw, False).decode("utf-8") if raw else ""
            restored = ConnectionSettings(base=settings.base, model=settings.model, protocol=settings.protocol,
                                          limit=settings.limit, tribe=settings.tribe, key=key)
            validate(restored)
            return restored, ""
        except (ValueError, OSError):
            return settings, "地址和模型已恢复；本地密钥无法解密，请重新填写后保存。"

    def clear(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise SettingsError("清除本地连接失败，请检查目录权限。") from None
