import ctypes
import io
import os
import time
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab


ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("event",)
    _fields_ = [("type", wintypes.DWORD), ("event", INPUTUNION)]


if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT)
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    user32.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD)
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.IsIconic.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_callback, wintypes.LPARAM)
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


class WindowUnavailable(RuntimeError):
    pass


class GameNotForeground(WindowUnavailable):
    pass


def send_mouse(flags, dx=0, dy=0):
    packet = INPUT(type=0, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0))
    if user32.SendInput(1, ctypes.byref(packet), ctypes.sizeof(INPUT)) != 1:
        raise WindowUnavailable("Windows 未接受鼠标输入（SendInput），检查游戏与Agent是否权限等级不同")


def move_mouse(x, y):
    # ABSOLUTE | VIRTUALDESK uses the whole virtual display, including negative coordinates.
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    if width <= 1 or height <= 1:
        raise WindowUnavailable("无法读取显示器坐标范围")
    nx = round((x - left) * 65535 / (width - 1))
    ny = round((y - top) * 65535 / (height - 1))
    if not (0 <= nx <= 65535 and 0 <= ny <= 65535):
        raise WindowUnavailable("鼠标目标超出显示器范围")
    send_mouse(0x0001 | 0x8000 | 0x4000, nx, ny)


def drag_mouse(hwnd, start, end):
    """Press once, hold along the whole path, settle, release exactly once."""
    move_mouse(*start)
    time.sleep(.012)
    if user32.GetForegroundWindow() != hwnd:
        raise GameNotForeground("按下前炉石失去焦点，未发送拖拽")
    send_mouse(0x0002)
    try:
        time.sleep(.040)
        steps = 8
        for part in range(1, steps + 1):
            if user32.GetForegroundWindow() != hwnd:
                raise WindowUnavailable("拖拽过程中失去焦点，已释放左键；需重新观察，不能直接重发")
            move_mouse(round(start[0] + (end[0] - start[0]) * part / steps),
                       round(start[1] + (end[1] - start[1]) * part / steps))
            time.sleep(.012)
        time.sleep(.050)
        if user32.GetForegroundWindow() != hwnd:
            raise WindowUnavailable("落点停留时失去焦点，已释放左键；需重新观察")
    finally:
        send_mouse(0x0004)


def controller_is_foreground(controller):
    hwnd = user32.GetAncestor(controller, 2)
    return bool(hwnd and hwnd == user32.GetForegroundWindow())


def executable_path(hwnd):
    pid = wintypes.DWORD()
    if not hwnd or not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return None
    process = kernel32.OpenProcess(0x1000, False, pid.value)
    if not process:
        return None
    try:
        size = wintypes.DWORD(4096)
        image = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(size)):
            return Path(image.value)
        return None
    finally:
        kernel32.CloseHandle(process)


def is_hearthstone(hwnd):
    path = executable_path(hwnd)
    return path is not None and path.name.casefold() == "hearthstone.exe"


def hearthstone_log_folder(hwnd):
    path = executable_path(hwnd)
    if path and path.name.casefold() == "hearthstone.exe":
        return path.parent / "Logs"
    return None


def find_hearthstone_logs():
    """Find the running client's log directory without changing focus."""
    if os.name != "nt":
        return None
    folders = []

    @enum_callback
    def collect(hwnd, _):
        if is_hearthstone(hwnd):
            folder = hearthstone_log_folder(hwnd)
            if folder and folder not in folders:
                folders.append(folder)
        return True

    user32.EnumWindows(collect, 0)
    return folders[0] if len(folders) == 1 else None


def focus_hearthstone():
    if os.name != "nt":
        raise WindowUnavailable("实机连接需要 Windows。")
    windows = []

    @enum_callback
    def collect(hwnd, _):
        rect = wintypes.RECT()
        if (user32.IsWindowVisible(hwnd) and is_hearthstone(hwnd) and
                (user32.IsIconic(hwnd) or user32.GetClientRect(hwnd, ctypes.byref(rect))
                 and rect.right >= 700 and rect.bottom >= 400)):
            windows.append(hwnd)
        return True

    user32.EnumWindows(collect, 0)
    if not windows:
        raise WindowUnavailable("找不到炉石窗口。请先启动炉石客户端。")
    if len(windows) > 1:
        raise WindowUnavailable("检测到多个炉石窗口。请只保留一个客户端窗口。")
    hwnd = windows[0]
    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    for _ in range(8):
        if user32.GetForegroundWindow() == hwnd and not user32.IsIconic(hwnd):
            break
        time.sleep(.025)
    else:
        raise WindowUnavailable("Windows 未切换到炉石窗口。请关闭挡住游戏的弹窗后重试。")

    return hwnd


def find_hearthstone_window():
    """Locate one game window without activation, resize, restore or input."""
    if os.name != "nt":
        raise WindowUnavailable("实时教练需要 Windows。")
    windows = []
    @enum_callback
    def collect(hwnd, _):
        if user32.IsWindowVisible(hwnd) and is_hearthstone(hwnd):
            windows.append(hwnd)
        return True
    user32.EnumWindows(collect, 0)
    if len(windows) != 1:
        raise WindowUnavailable("请先打开一个炉石客户端；教练不会自动启动游戏。")
    return windows[0]


def show_live_log(window, game, width, height):
    hwnd = user32.GetAncestor(window, 2)
    style = user32.GetWindowLongW(hwnd, -20)
    # Layered+transparent sends clicks to the game instead of intercepting card drags.
    user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x80 | 0x00080000 | 0x20)
    user32.SetLayeredWindowAttributes(hwnd, 0, 235, 0x2)
    origin = wintypes.POINT()
    board = wintypes.RECT()
    if not user32.ClientToScreen(game, ctypes.byref(origin)) or not user32.GetClientRect(game, ctypes.byref(board)):
        raise WindowUnavailable("无法为实机日志定位。")
    # Keep the log over the game without taking input focus.
    left = origin.x + 8
    top = origin.y + board.bottom - height - 8
    if not user32.SetWindowPos(hwnd, wintypes.HWND(-1), left, top, width, height, 0x0010 | 0x0040):
        raise WindowUnavailable("无法显示实机日志。")
    return hwnd


def emergency_stop_pressed():
    return bool(user32.GetAsyncKeyState(0x77) & 0x8001)  # F8, independent of the click-through overlay


def maintain_live_log(window, game, width, height):
    """Follow the game without activating the panel; hide when the user switches apps."""
    if not is_hearthstone(game) or user32.IsIconic(game):
        user32.ShowWindowAsync(window, 0)
        return
    foreground = user32.GetForegroundWindow()
    if foreground not in (game, user32.GetAncestor(window, 2)):
        user32.ShowWindowAsync(window, 0)
        return
    show_live_log(window, game, width, height)


def cover_live_log(frame, box, bounds):
    if not bounds:
        return frame
    left, top, right, bottom = bounds
    overlap = (max(0, left - box[0]), max(0, top - box[1]),
               min(frame.width, right - box[0]), min(frame.height, bottom - box[1]))
    if overlap[2] > overlap[0] and overlap[3] > overlap[1]:
        frame.paste((30, 30, 30), overlap)
    return frame


def window_bounds(hwnd):
    if not hwnd or not user32.IsWindowVisible(hwnd):
        return None
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def confirm_hearthstone(hwnd):
    if user32.GetForegroundWindow() != hwnd or user32.IsIconic(hwnd):
        raise WindowUnavailable("前台切换未完成。请关闭挡住游戏的窗口后重试。")


def ensure_readable_game(hwnd):
    """The agent can enlarge a small game window before reading tiny card text."""
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return False
    if rect.right >= 1100 and rect.bottom >= 650:
        return False
    user32.ShowWindowAsync(hwnd, 3)
    time.sleep(.15)
    return True


def hearthstone_foreground():
    if os.name != "nt":
        raise WindowUnavailable("实机连接需要 Windows。")
    hwnd = user32.GetForegroundWindow()
    if not is_hearthstone(hwnd):
        path = executable_path(hwnd)
        label = path.name if path else "其他窗口"
        raise GameNotForeground(f"等待炉石客户端位于前台（当前前台：{label}）")
    rect = wintypes.RECT()
    origin = wintypes.POINT()
    if (not user32.GetClientRect(hwnd, ctypes.byref(rect))
            or not user32.ClientToScreen(hwnd, ctypes.byref(origin))):
        raise WindowUnavailable("无法定位炉石窗口。")
    box = (origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom)
    if rect.right < 700 or rect.bottom < 400:
        raise WindowUnavailable("请放大炉石窗口。")
    return hwnd, box


def photo(box):
    try:
        return ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")
    except OSError as exc:
        raise WindowUnavailable("截图暂时不可用，等待下一帧。") from exc


def significant_change(before, after):
    target = (144, 82)
    a = before.resize(target).convert("L")
    b = after.resize(target).convert("L")
    levels = ImageChops.difference(a, b).histogram()
    return sum(levels[23:]) / (target[0] * target[1]) > 0.045


def action_target_changed(before, after, x, y):
    radius = max(22, round(before.height * 0.04))
    box = (max(0, x - radius), max(0, y - radius),
           min(before.width, x + radius), min(before.height, y + radius))
    size = (24, 24)
    first = before.crop(box).convert("L").resize(size)
    second = after.crop(box).convert("L").resize(size)
    levels = ImageChops.difference(first, second).histogram()
    return sum(levels[36:]) > size[0] * size[1] * 0.20


class WindowsGame:
    def __init__(self, log_window=None, *, read_only=False):
        self.read_only = read_only
        self.log_panel = log_window
        self.last_rejection = ""
        if os.name == "nt":
            try:
                user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            except AttributeError:
                pass

    def capture(self):
        identity = hearthstone_foreground()
        frame = self.frame(identity)
        if hearthstone_foreground() != identity:
            raise WindowUnavailable("炉石窗口位置已变更，等待下一帧。")
        if frame.resize((10, 10)).convert("L").getextrema()[1] < 20:
            raise WindowUnavailable("炉石画面不可读取。")
        thumbnail = frame.copy()
        thumbnail.thumbnail((1360, 900), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        # Keep card art/positions legible while cutting image bytes sent to the
        # vision relay; high-quality desktop JPEG wastes bandwidth on the board.
        thumbnail.save(buffer, "JPEG", quality=78)
        return identity, frame, buffer.getvalue()

    def frame(self, identity):
        box = identity[1]
        if not self.log_panel or not window_bounds(self.log_panel):
            return photo(box)
        # Never reposition a Tk window from the capture worker: Win32 SetWindowPos
        # can synchronously wait for Tk while Tk is waiting for the capture lock.
        frame = photo(box)
        return cover_live_log(frame, box, window_bounds(self.log_panel))

    def play_bought_minion(self, identity, before, move):
        if self.read_only:
            self.last_rejection = "教练模式禁止输入"
            return False
        if not move.follow_up or hearthstone_foreground() != identity:
            return False
        source, destination = move.follow_up
        for _ in range(3):
            time.sleep(.10)
            if hearthstone_foreground() != identity:
                return False
            fresh = self.frame(identity)
            if purchase_visible(before, fresh, move.point, source, destination):
                follow_up = replace(move, point=source, destination=destination, follow_up=None, gameplay_kind="play")
                return self.act(identity, fresh, follow_up)
        return False

    def check_drag_transition(self, identity, before, move):
        """Return unchanged only after two stable target-zone samples; never click."""
        if move.action != "drag" or not move.destination or hearthstone_foreground() != identity:
            return "unavailable", None
        left, top, right, bottom = identity[1]
        def local(point):
            x = round(point[0] * (right - left) / 1000)
            y = round(point[1] * (bottom - top) / 1000)
            return x, y
        targets = (local(move.point), local(move.destination))
        previous = None
        fresh = None
        for _ in range(2):
            time.sleep(.16)
            if hearthstone_foreground() != identity:
                return "unavailable", None
            fresh = self.frame(identity)
            # Any phase transition/animation makes the old action ineligible for retry.
            if significant_change(before, fresh):
                return "changed", fresh
            if any(action_target_changed(before, fresh, *point) for point in targets):
                return "changed", fresh
            if previous is not None and (significant_change(previous, fresh) or
                    any(action_target_changed(previous, fresh, *point) for point in targets)):
                return "changed", fresh
            previous = fresh
        return "unchanged", fresh

    def act(self, identity, frame, move):
        self.last_rejection = ""
        if self.read_only:
            self.last_rejection = "教练模式禁止输入"
            return False
        from .live import BOB_SELL_TARGET, DRAG_KINDS, OWN_HAND_TARGET
        if getattr(move, "gameplay_kind", "") in DRAG_KINDS and move.action != "drag":
            self.last_rejection = "买卖或出牌必须为按住拖拽，拒绝点击替代"
            return False
        if move.action == "drag" and (move.destination is None or move.point == move.destination):
            self.last_rejection = "拖拽缺少有效起点/终点"
            return False
        if move.action == "targeted" and (getattr(move, "gameplay_kind", "") != "power" or
                                           move.destination is None or move.point == move.destination):
            self.last_rejection = "定向英雄技能缺少按钮或目标坐标"
            return False
        if getattr(move, "gameplay_kind", "") == "buy" and move.destination != OWN_HAND_TARGET:
            self.last_rejection = "购买随从必须拖入自己的手牌区"
            return False
        if getattr(move, "gameplay_kind", "") == "sell" and move.destination != BOB_SELL_TARGET:
            self.last_rejection = "出售随从必须拖到鲍勃头像"
            return False
        if hearthstone_foreground() != identity:
            self.last_rejection = "炉石焦点或窗口位置已改变"
            return False
        fresh = self.frame(identity)
        if move.phase not in ("choose", "recruit") and significant_change(frame, fresh):
            self.last_rejection = "截图阶段已变化"
            return False
        left, top, right, bottom = identity[1]

        def screen(point):
            return (left + round(point[0] * (right - left) / 1000),
                    top + round(point[1] * (bottom - top) / 1000))

        x, y = screen(move.point)
        if move.action == "hover":
            if hearthstone_foreground() != identity or user32.GetAncestor(
                    user32.WindowFromPoint(wintypes.POINT(x, y)), 2) != identity[0]:
                self.last_rejection = "悬停位置被其他窗口遮挡"
                return False
            user32.SetCursorPos(x, y)
            time.sleep(.45)
            return True
        destinations = [(x, y)]
        if move.destination:
            destinations.append(screen(move.destination))
        for px, py in destinations:
            sx, sy = px - left, py - top
            if action_target_changed(frame, fresh, sx, sy):
                self.last_rejection = "目标区域与模型读取时不同（动画、卡牌变化或遮挡）"
                return False
        if hearthstone_foreground() != identity or any(
            user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(*point)), 2) != identity[0]
            for point in destinations
        ):
            self.last_rejection = "输入位置被其他窗口遮挡或炉石失去前台焦点"
            return False
        if move.action == "targeted":
            # Revalidate both visible points before the first click, then select
            # the explicitly named target after the power enters targeting mode.
            move_mouse(x, y)
            time.sleep(.035)
            send_mouse(0x0002)
            try:
                time.sleep(.045)
            finally:
                send_mouse(0x0004)
            time.sleep(.075)
            if hearthstone_foreground() != identity:
                self.last_rejection = "英雄技能进入选目标后炉石失去焦点"
                return False
            tx, ty = screen(move.destination)
            if user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(tx, ty)), 2) != identity[0]:
                self.last_rejection = "技能目标位置被其他窗口遮挡"
                return False
            move_mouse(tx, ty)
            time.sleep(.035)
            send_mouse(0x0002)
            try:
                time.sleep(.045)
            finally:
                send_mouse(0x0004)
            return True
        if move.action == "drag":
            drag_mouse(identity[0], (x, y), screen(move.destination))
            return True
        if move.action != "click":
            self.last_rejection = "无效鼠标动作"
            return False
        move_mouse(x, y)
        time.sleep(.035)
        send_mouse(0x0002)
        try:
            time.sleep(.055)
        finally:
            send_mouse(0x0004)
        return True


def purchase_visible(before, fresh, shop, hand, target):
    if significant_change(before, fresh):
        return False

    def changed(point):
        x, y = before.width * point[0] // 1000, before.height * point[1] // 1000
        return action_target_changed(before, fresh, x, y)

    return changed(shop) and changed(hand) and not changed(target)
