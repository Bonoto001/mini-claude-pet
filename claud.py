import sys
import os
import math
import random
import ctypes
from ctypes import wintypes
import signal
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QSystemTrayIcon,
    QMenu,
)
from PySide6.QtGui import (
    QAction,
    QPixmap,
    QPainter,
    QColor,
    QIcon,
    QPen,
    QLinearGradient,
    QRadialGradient,
)
from PySide6.QtCore import Qt, QTimer, QElapsedTimer, QRectF


HIGH_DROP_THRESHOLD = 110.0       # Ниже — анимация малой высоты, выше — большой
FLOOR_DROP_OFFSET_PX = 14.0       # Смещение вниз для панели задач / низа экрана
WINDOW_TOP_OFFSET_PX = 6.0        # Чтобы ножки стояли ровно на верхней грани окна
WINDOW_LAUNCH_UP_SPEED = -1350.0  # Скорость рывка окна вверх для катапульты
WINDOW_DROP_DOWN_SPEED = 1250.0   # Скорость рывка окна вниз для падения

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002
VK_LBUTTON = 0x01
GW_HWNDNEXT = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

_user32 = ctypes.windll.user32
_user32.GetAsyncKeyState.restype = ctypes.c_short
try:
    _dwmapi = ctypes.windll.dwmapi
except Exception:
    _dwmapi = None

DESKTOP_CLASSES = {
    "Progman",
    "WorkerW",
}

IGNORED_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow",
}

DARK_MENU_QSS = """
QMenu {
    background-color: #1f1f1f;
    color: #f3f3f3;
    border: 1px solid #353535;
    border-radius: 8px;
    padding: 4px 0px;
    font-family: "Segoe UI";
    font-size: 13px;
}
QMenu::item {
    padding: 6px 24px 6px 14px;
    background-color: transparent;
}
QMenu::item:selected {
    background-color: #323232;
}
QMenu::separator {
    height: 1px;
    background: #333333;
    margin: 4px 8px;
}
"""


def resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


def get_window_class_name(hwnd):
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    _user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def is_desktop_foreground():
    try:
        fg_hwnd = _user32.GetForegroundWindow()
        return get_window_class_name(fg_hwnd) in DESKTOP_CLASSES
    except Exception:
        return False


def is_left_mouse_down():
    try:
        win_down = bool(_user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
    except Exception:
        win_down = True
    qt_down = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
    return win_down and qt_down


def setup_overlay_window(hwnd):
    """Делает окно поверх всех и запрещает ему перехватывать фокус при клике."""
    try:
        hwnd_int = int(hwnd)
        ex_style = _user32.GetWindowLongW(hwnd_int, GWL_EXSTYLE)
        _user32.SetWindowLongW(
            hwnd_int,
            GWL_EXSTYLE,
            ex_style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
        )
        _user32.SetWindowPos(hwnd_int, -1, 0, 0, 0, 0, 2 | 1 | 16)
    except Exception as e:
        print("Не удалось настроить окно:", e)


def get_window_rect_logical(hwnd, dpr):
    rect = wintypes.RECT()
    got = False
    if _dwmapi is not None:
        try:
            res = _dwmapi.DwmGetWindowAttribute(
                hwnd,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if res == 0:
                got = True
        except Exception:
            pass
    if not got:
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    return (
        rect.left / dpr,
        rect.top / dpr,
        rect.right / dpr,
        rect.bottom / dpr,
    )


def is_window_valid_platform(hwnd, own_hwnd):
    if not hwnd or hwnd == own_hwnd:
        return False
    if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
        return False
    ex_style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if ex_style & (WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT):
        return False
    if ex_style & WS_EX_LAYERED:
        alpha = ctypes.c_ubyte(255)
        flags = wintypes.DWORD(0)
        if _user32.GetLayeredWindowAttributes(hwnd, None, ctypes.byref(alpha), ctypes.byref(flags)):
            if (flags.value & LWA_ALPHA) and alpha.value < 20:
                return False
    if _dwmapi is not None:
        try:
            cloaked = ctypes.c_int(0)
            if _dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            ) == 0 and cloaked.value != 0:
                return False
        except Exception:
            pass
    if get_window_class_name(hwnd) in IGNORED_CLASSES:
        return False
    return True


def get_visible_windows_zorder(own_hwnd, dpr, max_count=24):
    if is_desktop_foreground():
        return []
    result = []
    try:
        hwnd = _user32.GetTopWindow(None)
        while hwnd and len(result) < max_count:
            if is_window_valid_platform(hwnd, own_hwnd):
                r = get_window_rect_logical(hwnd, dpr)
                if r is not None:
                    l, t, ri, b = r
                    if (ri - l) >= 130.0 and (b - t) >= 60.0:
                        result.append((hwnd, l, t, ri, b))
            hwnd = _user32.GetWindow(hwnd, GW_HWNDNEXT)
    except Exception:
        pass
    return result


def is_taskbar_visible_on_screen(screen):
    geom = screen.geometry()
    avail = screen.availableGeometry()
    if avail.bottom() < geom.bottom() - 2:
        try:
            tray_hwnd = _user32.FindWindowW("Shell_TrayWnd", None)
            if tray_hwnd and not _user32.IsWindowVisible(tray_hwnd):
                return False
            fg_hwnd = _user32.GetForegroundWindow()
            if fg_hwnd and fg_hwnd != tray_hwnd:
                if get_window_class_name(fg_hwnd) in IGNORED_CLASSES:
                    return True
                dpr = max(1.0, float(screen.devicePixelRatio()))
                r = get_window_rect_logical(fg_hwnd, dpr)
                if r is not None:
                    fg_l, fg_t, fg_r, fg_b = r
                    if (
                        fg_l <= geom.left() + 2
                        and fg_t <= geom.top() + 2
                        and fg_r >= geom.right() - 2
                        and fg_b >= geom.bottom() - 2
                    ):
                        return False
        except Exception:
            pass
        return True
    return False


def smoothstep(edge0, edge1, x):
    if edge1 <= edge0:
        return 1.0
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def draw_claude_art(
    painter,
    bx,
    by,
    state="idle",
    walk_cycle=0.0,
    fall_time=0.0,
    is_blinking=False,
):
    """Детализированная отрисовка Клода с мягким объёмом, тенями и бликами."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    if state in ("walk", "idle", "dash", "land"):
        shadow = QRadialGradient(bx + 50, by + 94, 34)
        shadow.setColorAt(0.0, QColor(0, 0, 0, 75))
        shadow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow)
        painter.drawEllipse(QRectF(bx + 14, by + 90, 72, 9))

    body_grad = QLinearGradient(bx + 50, by + 20, bx + 50, by + 80)
    body_grad.setColorAt(0.0, QColor(238, 140, 106))
    body_grad.setColorAt(0.6, QColor(218, 118, 86))
    body_grad.setColorAt(1.0, QColor(194, 96, 66))
    back_leg_col = QColor(156, 72, 48)
    front_leg_col = QColor(184, 88, 60)
    eye_col = QColor(20, 20, 24)

    if state == "walk":
        step = math.sin(walk_cycle) * 6.5
        leg_l_y = int(max(-6.0, step))
        leg_r_y = int(max(-6.0, -step))
        arm_l_y = int(math.sin(walk_cycle) * 5.5)
        arm_r_y = -arm_l_y
    elif state == "dash":
        step = math.sin(walk_cycle) * 7.0
        leg_l_y = int(max(-6.0, step))
        leg_r_y = int(max(-6.0, -step))
        arm_l_y = -6
        arm_r_y = -6
    elif state == "fall":
        flail = math.sin(fall_time * 32.0)
        leg_l_y = int(flail * 5.0)
        leg_r_y = int(-flail * 5.0)
        arm_l_y = int(-14.0 + flail * 6.0)
        arm_r_y = int(-14.0 - flail * 6.0)
    elif state in ("flip", "thrown", "drag"):
        leg_l_y = -3
        leg_r_y = -3
        arm_l_y = -5
        arm_r_y = -5
    else:
        leg_l_y = 0
        leg_r_y = 0
        arm_l_y = 0
        arm_r_y = 0

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(back_leg_col)
    painter.drawRoundedRect(bx + 35, by + 76 + leg_r_y, 11, max(8, 18 - leg_r_y), 3, 3)
    painter.drawRoundedRect(bx + 69, by + 76 + leg_r_y, 11, max(8, 18 - leg_r_y), 3, 3)
    painter.setBrush(front_leg_col)
    painter.drawRoundedRect(bx + 20, by + 76 + leg_l_y, 11, max(8, 18 - leg_l_y), 3, 3)
    painter.drawRoundedRect(bx + 54, by + 76 + leg_l_y, 11, max(8, 18 - leg_l_y), 3, 3)

    painter.setBrush(body_grad)
    painter.setPen(QPen(QColor(140, 64, 42, 140), 1.4))
    painter.drawRoundedRect(bx + 4, by + 44 + arm_l_y, 12, 16, 4, 4)
    painter.drawRoundedRect(bx + 84, by + 44 + arm_r_y, 12, 16, 4, 4)
    painter.drawRoundedRect(bx + 14, by + 22, 72, 56, 9, 9)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 224, 206, 95))
    painter.drawRoundedRect(bx + 19, by + 25, 62, 6, 3, 3)
    painter.setBrush(QColor(255, 110, 95, 75))
    painter.drawEllipse(QRectF(bx + 22, by + 53, 10, 5))
    painter.drawEllipse(QRectF(bx + 68, by + 53, 10, 5))

    painter.setBrush(eye_col)
    if state == "fall":
        painter.drawRoundedRect(bx + 30, by + 36, 12, 17, 3, 3)
        painter.drawRoundedRect(bx + 58, by + 36, 12, 17, 3, 3)
        painter.setBrush(QColor(255, 255, 255, 230))
        painter.drawEllipse(QRectF(bx + 33, by + 39, 4, 4))
        painter.drawEllipse(QRectF(bx + 61, by + 39, 4, 4))
    elif is_blinking:
        painter.drawRoundedRect(bx + 31, by + 44, 11, 3, 1, 1)
        painter.drawRoundedRect(bx + 58, by + 44, 11, 3, 1, 1)
    else:
        painter.drawRoundedRect(bx + 32, by + 38, 9, 14, 3, 3)
        painter.drawRoundedRect(bx + 59, by + 38, 9, 14, 3, 3)
        painter.setBrush(QColor(255, 255, 255, 210))
        painter.drawEllipse(QRectF(bx + 34, by + 40, 3, 3.5))
        painter.drawEllipse(QRectF(bx + 61, by + 40, 3, 3.5))

    painter.restore()


def make_claude_icon(raw_pixmap=None, size=64):
    """Создаёт иконку Клода для приложения и трея (из claude.png или процедурно)."""
    if raw_pixmap is not None and not raw_pixmap.isNull():
        pm = raw_pixmap.scaled(
            size,
            size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        return QIcon(pm)

    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = size / 100.0
    p.scale(scale, scale)
    draw_claude_art(p, 0, 0, state="idle")
    p.end()
    return QIcon(pm)


class ClaudePet(QWidget):
    def __init__(self, app_icon):
        super().__init__()
        self.app_icon = app_icon
        self.setWindowIcon(self.app_icon)

        self.win_w = 240
        self.win_h = 220
        self.resize(self.win_w, self.win_h)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self.claude_size = 100
        self.claude_x = (self.win_w - self.claude_size) / 2.0
        self.claude_y = float(self.win_h - self.claude_size)
        self.sprite_bottom_in_win = self.claude_y + self.claude_size

        img_path = resource_path("claude.png")
        raw_pixmap = QPixmap(img_path)
        if raw_pixmap.isNull():
            self.sprite = None
        else:
            self.sprite = raw_pixmap.scaled(
                self.claude_size,
                self.claude_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )

        self.bound_left = 0
        self.bound_right = 800
        self.bound_top = 0
        self.screen_top_y = 0.0
        self.floor_win_y = 500.0
        self.dpr = 1.0
        self.update_screen_bounds()

        self.x = float(random.randint(self.bound_left, max(self.bound_left, self.bound_right)))
        self.y = float(self.floor_win_y)
        self.move(int(round(self.x)), int(round(self.y)))

        # Состояния: "walk", "idle", "dash", "flip", "thrown", "fall", "drag", "land"
        self.state = "walk"
        self.state_timer = 0.0
        self.direction = random.choice([-1, 1])
        self.base_speed = 148.0

        # Физика полёта и падения
        self.vx = 0.0
        self.vy = 0.0
        self.gravity = 2400.0
        self.bounce_damping = 0.42
        self.min_y_seen = self.y
        self.fall_time = 0.0

        # Желейный рывок
        self.dash_time = 0.0
        self.dash_duration = 0.56

        # Плавное сальто
        self.flip_time = 0.0
        self.flip_duration = 0.65
        self.flip_dir = 1
        self.flip_height = 72.0

        # Анимации приземления ("low" / "high")
        self.land_mode = None
        self.land_time = 0.0
        self.land_duration = 0.35

        # Привязка к окну
        self.attached_hwnd = None
        self.attached_rect = None
        self.attached_win_vx = 0.0
        self.attached_win_vy = 0.0
        self.cached_windows = []
        self.prev_window_tops = {}
        self.ignore_hwnd = None
        self.ignore_hwnd_timer = 0.0

        # Параметры отрисовки
        self.walk_cycle = 0.0
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.angle = 0.0
        self.offset_y = 0.0
        self.blink_timer = random.uniform(2.0, 4.5)
        self.is_blinking = False
        self.stuck_timer = 0.0
        self.last_check_x = self.x

        # Перетаскивание мышкой
        self.drag_clock = QElapsedTimer()
        self.drag_clock.start()
        self.drag_start_pos = None
        self.window_start_pos = None
        self.last_drag_pos = None
        self.last_drag_time = 0
        self.throw_vx = 0.0
        self.throw_vy = 0.0
        self.is_dragging = False

        self._init_menu_and_tray()

        self.bounds_timer = QTimer(self)
        self.bounds_timer.timeout.connect(self._check_floor_and_windows)
        self.bounds_timer.start(80)

        self.clock = QElapsedTimer()
        self.clock.start()
        self.game_timer = QTimer(self)
        self.game_timer.timeout.connect(self.game_loop)
        self.game_timer.start(8)

    def _init_menu_and_tray(self):
        self.menu = QMenu()
        self.menu.setStyleSheet(DARK_MENU_QSS)

        self.toggle_action = QAction("Скрыть", self.menu)
        self.toggle_action.triggered.connect(self.toggle_visibility)
        self.menu.addAction(self.toggle_action)

        flip_action = QAction("Сделать сальто", self.menu)
        flip_action.triggered.connect(self.start_backflip)
        self.menu.addAction(flip_action)

        dash_action = QAction("Сделать рывок", self.menu)
        dash_action.triggered.connect(self.start_dash)
        self.menu.addAction(dash_action)

        reset_pos_action = QAction("Вернуть на пол", self.menu)
        reset_pos_action.triggered.connect(self.reset_to_floor)
        self.menu.addAction(reset_pos_action)

        self.menu.addSeparator()

        quit_action = QAction("Выход", self.menu)
        quit_action.triggered.connect(self.quit_app)
        self.menu.addAction(quit_action)

        self.tray = QSystemTrayIcon(self)
        self.tray.setIcon(self.app_icon)
        self.tray.setToolTip("Claude Pet")
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.toggle_visibility()

    def toggle_visibility(self):
        if self.isVisible():
            self.hide()
            self.toggle_action.setText("Показать")
        else:
            self.update_screen_bounds()
            self.show()
            setup_overlay_window(self.winId())
            self.toggle_action.setText("Скрыть")

    def reset_to_floor(self):
        self.update_screen_bounds()
        if not self.isVisible():
            self.show()
            self.toggle_action.setText("Скрыть")
        self.attached_hwnd = None
        self.attached_rect = None
        self.x = max(float(self.bound_left), min(self.x, float(self.bound_right)))
        self.y = float(self.floor_win_y)
        self.vx = 0.0
        self.vy = 0.0
        self.land_mode = None
        self.is_dragging = False
        self.drag_start_pos = None
        self._reset_pose()
        self.state = "walk"
        self.move(int(round(self.x)), int(round(self.y)))
        setup_overlay_window(self.winId())

    def quit_app(self):
        self.bounds_timer.stop()
        self.game_timer.stop()
        self.tray.hide()
        QApplication.quit()

    def update_screen_bounds(self):
        screen = self.screen() or QApplication.primaryScreen()
        self.dpr = max(1.0, float(screen.devicePixelRatio()))
        geom = screen.geometry()
        avail = screen.availableGeometry()

        self.screen_top_y = float(geom.top())
        self.bound_left = geom.left() - int(self.claude_x)
        self.bound_right = geom.left() + geom.width() - int(self.claude_x + self.claude_size)
        self.bound_top = geom.top() - int(self.claude_y)

        if is_taskbar_visible_on_screen(screen):
            floor_y = float(avail.bottom() + 1) - self.sprite_bottom_in_win + FLOOR_DROP_OFFSET_PX
        else:
            floor_y = float(geom.bottom() + 1) - self.sprite_bottom_in_win + FLOOR_DROP_OFFSET_PX

        self.floor_win_y = floor_y

    def _has_room_above_window(self, win_top):
        return (win_top - self.screen_top_y) >= float(self.claude_size)

    def _get_surface_y_for_window(self, win_top):
        return float(win_top) - self.sprite_bottom_in_win + WINDOW_TOP_OFFSET_PX

    def _get_current_floor_y(self):
        if self.attached_hwnd is not None and self.attached_rect is not None:
            return self._get_surface_y_for_window(self.attached_rect[1])
        return self.floor_win_y

    def _get_current_walk_bounds(self):
        if self.attached_hwnd is not None and self.attached_rect is not None:
            wl, _, wr, _ = self.attached_rect
            left_b = wl - self.claude_x - 10.0
            right_b = wr - (self.claude_x + self.claude_size) + 10.0
            if right_b < left_b:
                mid = (left_b + right_b) * 0.5
                return mid, mid
            return left_b, right_b
        return float(self.bound_left), float(self.bound_right)

    def _is_point_occluded(self, px, py, target_hwnd, windows_list=None):
        """Возвращает True, если точка (px, py) на окне target_hwnd закрыта другим окном выше в Z-порядке."""
        wlist = self.cached_windows if windows_list is None else windows_list
        for hwnd, wl, wt, wr, wb in wlist:
            if hwnd == target_hwnd:
                return False
            if wl <= px <= wr and wt <= py <= wb:
                return True
        return False

    def _find_window_surface(self, feet_y, prev_feet_y=None, tol_up=26.0, tol_down=22.0):
        cx = self.x + self.claude_x + self.claude_size * 0.5
        for hwnd, wl, wt, wr, wb in self.cached_windows:
            if hwnd == self.ignore_hwnd and self.ignore_hwnd_timer > 0.0:
                continue
            if cx < wl + 12.0 or cx > wr - 12.0:
                continue
            if not self._has_room_above_window(wt):
                continue
            if self._is_point_occluded(cx, wt + 2.0, hwnd):
                continue
            if prev_feet_y is not None:
                if prev_feet_y <= wt + 10.0 and feet_y >= wt - 6.0:
                    return hwnd, (wl, wt, wr, wb)
            else:
                if (wt - tol_up) <= feet_y <= (wt + tol_down):
                    return hwnd, (wl, wt, wr, wb)
        return None, None

    def _check_floor_and_windows(self):
        if not self.isVisible():
            return
        prev_floor = self.floor_win_y
        self.update_screen_bounds()

        own_hwnd = int(self.winId())
        new_windows = get_visible_windows_zorder(own_hwnd, self.dpr)

        if (
            self.attached_hwnd is None
            and self.state in ("walk", "idle", "dash", "land")
        ):
            cx = self.x + self.claude_x + self.claude_size * 0.5
            feet_y = self.y + self.sprite_bottom_in_win - FLOOR_DROP_OFFSET_PX
            for hwnd, wl, wt, wr, wb in new_windows:
                prev_wt = self.prev_window_tops.get(hwnd)
                if prev_wt is None:
                    continue
                moving_up = (prev_wt - wt) > 2.5
                if (
                    moving_up
                    and (wl + 10.0 <= cx <= wr - 10.0)
                    and self._has_room_above_window(wt)
                    and not self._is_point_occluded(cx, wt + 2.0, hwnd, windows_list=new_windows)
                    and (prev_wt >= feet_y - 25.0)
                    and (wt <= feet_y + 18.0)
                ):
                    self.attached_hwnd = hwnd
                    self.attached_rect = (wl, wt, wr, wb)
                    self.attached_win_vx = 0.0
                    self.attached_win_vy = 0.0
                    self.y = self._get_surface_y_for_window(wt)
                    self.move(int(round(self.x)), int(round(self.y)))
                    break

        self.prev_window_tops = {hwnd: wt for hwnd, _, wt, _, _ in new_windows}
        self.cached_windows = new_windows

        if (
            self.attached_hwnd is None
            and abs(self.floor_win_y - prev_floor) > 1.0
            and self.state in ("walk", "idle", "dash", "land")
        ):
            if self.y < self.floor_win_y - 2.0:
                self._start_fall(vx=self.direction * self.base_speed * 0.4, vy=20.0)
            else:
                self.y = float(self.floor_win_y)
                self.move(int(round(self.x)), int(round(self.y)))

    def _update_attached_window(self, dt):
        if self.attached_hwnd is None:
            return True

        if is_desktop_foreground():
            self._detach_and_fall(0.0, 40.0)
            return False

        own_hwnd = int(self.winId())
        if not is_window_valid_platform(self.attached_hwnd, own_hwnd):
            self._detach_and_fall(0.0, 40.0)
            return False

        new_rect = get_window_rect_logical(self.attached_hwnd, self.dpr)
        if new_rect is None:
            self._detach_and_fall(0.0, 40.0)
            return False

        wl, wt, wr, wb = new_rect

        if not self._has_room_above_window(wt):
            self.ignore_hwnd = self.attached_hwnd
            self.ignore_hwnd_timer = 0.45
            self._detach_and_fall(self.direction * 90.0, 60.0)
            return False

        cx = self.x + self.claude_x + self.claude_size * 0.5
        if self._is_point_occluded(cx, wt + 2.0, self.attached_hwnd):
            self.ignore_hwnd = self.attached_hwnd
            self.ignore_hwnd_timer = 0.35
            self._detach_and_fall(0.0, 40.0)
            return False

        if self.attached_rect is not None:
            old_l, old_t, _, _ = self.attached_rect
            dx = wl - old_l
            dy = wt - old_t
            inst_vx = dx / dt
            inst_vy = dy / dt

            alpha = 1.0 - math.exp(-12.0 * dt)
            self.attached_win_vx += (inst_vx - self.attached_win_vx) * alpha
            self.attached_win_vy += (inst_vy - self.attached_win_vy) * alpha

            if self.attached_win_vy < WINDOW_LAUNCH_UP_SPEED:
                launch_vx = max(-1400.0, min(1400.0, self.attached_win_vx * 0.85))
                launch_vy = max(-1750.0, min(-650.0, self.attached_win_vy * 1.05))
                self.ignore_hwnd = self.attached_hwnd
                self.ignore_hwnd_timer = 0.28
                self.attached_hwnd = None
                self.attached_rect = None
                self.min_y_seen = self.y
                self.state = "thrown"
                self.vx = launch_vx
                self.vy = launch_vy
                if abs(self.vx) > 60.0:
                    self.direction = 1 if self.vx > 0 else -1
                return False

            if self.attached_win_vy > WINDOW_DROP_DOWN_SPEED:
                self.ignore_hwnd = self.attached_hwnd
                self.ignore_hwnd_timer = 0.30
                self._detach_and_fall(self.attached_win_vx * 0.3, 120.0)
                return False

            self.x += dx
            self.x = max(float(self.bound_left), min(self.x, float(self.bound_right)))

        cx = self.x + self.claude_x + self.claude_size * 0.5
        if cx < wl - 18.0 or cx > wr + 18.0:
            self._detach_and_fall(0.0, 40.0)
            return False

        self.attached_rect = new_rect
        self.y = self._get_surface_y_for_window(wt)
        return True

    def _detach_and_fall(self, vx=0.0, vy=40.0):
        self.attached_hwnd = None
        self.attached_rect = None
        self._start_fall(vx, vy)

    def _start_fall(self, vx=0.0, vy=40.0):
        self.min_y_seen = self.y
        self.vx = vx
        self.vy = vy
        self.fall_time = 0.0
        self.land_mode = None
        self.state = "fall"

    def _reset_pose(self):
        self.angle = 0.0
        self.offset_y = 0.0
        self.scale_x = 1.0
        self.scale_y = 1.0

    def _enter_landing(self, drop_height):
        self.vx = 0.0
        self.vy = 0.0
        self.y = float(self._get_current_floor_y())
        self.min_y_seen = self.y
        self._reset_pose()

        if drop_height < 14.0:
            self.land_mode = None
            self.state = "walk"
            return

        self.state = "land"
        self.land_time = 0.0
        if drop_height < HIGH_DROP_THRESHOLD:
            self.land_mode = "low"
            self.land_duration = 0.28
        else:
            self.land_mode = "high"
            self.land_duration = 0.45

    def _finish_drag(self):
        self.update_screen_bounds()
        was_dragging = self.is_dragging

        self.drag_start_pos = None
        self.window_start_pos = None
        self.last_drag_pos = None
        self.is_dragging = False

        if not was_dragging:
            if self.state in ("flip", "thrown", "fall", "land", "drag"):
                self.y = float(self._get_current_floor_y())
                self._reset_pose()
                self.state = "walk"
            self.start_backflip()
        else:
            speed_mag = math.hypot(self.throw_vx, self.throw_vy)
            if speed_mag <= 180.0:
                feet_y = self.y + self.sprite_bottom_in_win - WINDOW_TOP_OFFSET_PX
                hwnd, rect = self._find_window_surface(feet_y, prev_feet_y=None)
                if hwnd is not None:
                    self.attached_hwnd = hwnd
                    self.attached_rect = rect
                    self.attached_win_vx = 0.0
                    self.attached_win_vy = 0.0
                    self.y = self._get_surface_y_for_window(rect[1])
                    self._enter_landing(24.0)
                    self.move(int(round(self.x)), int(round(self.y)))
                    return

            self.attached_hwnd = None
            self.attached_rect = None
            drop_height = max(0.0, float(self.floor_win_y) - self.min_y_seen)
            if speed_mag > 150.0:
                self.state = "thrown"
                self.vx = max(-1800.0, min(1800.0, self.throw_vx))
                self.vy = max(-1800.0, min(1800.0, self.throw_vy))
                if self.y < self.min_y_seen:
                    self.min_y_seen = self.y
                if abs(self.vx) > 60.0:
                    self.direction = 1 if self.vx > 0 else -1
            elif self.y < self.floor_win_y - 2.0:
                self._start_fall(vx=self.throw_vx * 0.3, vy=30.0)
            else:
                self._enter_landing(drop_height)
                self.move(int(round(self.x)), int(round(self.y)))

    def start_backflip(self):
        if not self.isVisible():
            self.toggle_visibility()
        if self.state in ("flip", "thrown", "fall", "drag"):
            return
        self.land_mode = None
        self._reset_pose()
        self.state = "flip"
        self.flip_time = 0.0
        self.flip_dir = self.direction if self.direction != 0 else 1

    def start_dash(self):
        if not self.isVisible():
            self.toggle_visibility()
        if self.state in ("flip", "thrown", "fall", "drag"):
            return
        self.land_mode = None
        self._reset_pose()
        self.state = "dash"
        self.dash_time = 0.0

    def showEvent(self, event):
        super().showEvent(event)
        setup_overlay_window(self.winId())

    def mousePressEvent(self, event):
        pos = event.position()
        on_pet = (
            self.claude_x <= pos.x() <= self.claude_x + self.claude_size
            and self.claude_y <= pos.y() <= self.claude_y + self.claude_size
        )
        if not on_pet:
            return

        if event.button() == Qt.MouseButton.RightButton:
            self.menu.popup(event.globalPosition().toPoint())
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            global_pt = event.globalPosition().toPoint()
            self.drag_start_pos = global_pt
            self.window_start_pos = self.pos()
            self.last_drag_pos = global_pt
            self.last_drag_time = self.drag_clock.elapsed()
            self.throw_vx = 0.0
            self.throw_vy = 0.0
            self.is_dragging = False
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag_start_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            global_pt = event.globalPosition().toPoint()
            delta = global_pt - self.drag_start_pos

            if abs(delta.x()) > 3 or abs(delta.y()) > 3:
                if not self.is_dragging:
                    self.min_y_seen = self.y
                    self.attached_hwnd = None
                    self.attached_rect = None
                self.is_dragging = True
                self.land_mode = None
                self.state = "drag"
                self.offset_y = 0.0
                self.vx = 0.0
                self.vy = 0.0

            if self.is_dragging:
                now = self.drag_clock.elapsed()
                dt_ms = max(4, now - self.last_drag_time)
                if self.last_drag_pos is not None:
                    inst_vx = ((global_pt.x() - self.last_drag_pos.x()) / dt_ms) * 1000.0
                    inst_vy = ((global_pt.y() - self.last_drag_pos.y()) / dt_ms) * 1000.0
                    self.throw_vx = self.throw_vx * 0.6 + inst_vx * 0.4
                    self.throw_vy = self.throw_vy * 0.6 + inst_vy * 0.4
                self.last_drag_pos = global_pt
                self.last_drag_time = now

                new_pos = self.window_start_pos + delta
                self.x = max(float(self.bound_left), min(float(new_pos.x()), float(self.bound_right)))
                self.y = max(float(self.bound_top), float(new_pos.y()))
                if self.y < self.min_y_seen:
                    self.min_y_seen = self.y
                self.move(int(round(self.x)), int(round(self.y)))
                event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.drag_start_pos is not None:
            self._finish_drag()
            event.accept()

    def _update_blink(self, dt):
        self.blink_timer -= dt
        if self.blink_timer <= 0.0:
            if not self.is_blinking:
                self.is_blinking = True
                self.blink_timer = 0.11
            else:
                self.is_blinking = False
                self.blink_timer = random.uniform(2.0, 4.8)

    def _handle_airborne_collisions(self, prev_y):
        if self.vy > 0.0:
            prev_feet = prev_y + self.sprite_bottom_in_win - WINDOW_TOP_OFFSET_PX
            curr_feet = self.y + self.sprite_bottom_in_win - WINDOW_TOP_OFFSET_PX
            hwnd, rect = self._find_window_surface(curr_feet, prev_feet_y=prev_feet)
            if hwnd is not None:
                drop_height = max(0.0, self._get_surface_y_for_window(rect[1]) - self.min_y_seen)
                self.attached_hwnd = hwnd
                self.attached_rect = rect
                self.attached_win_vx = 0.0
                self.attached_win_vy = 0.0
                self.y = self._get_surface_y_for_window(rect[1])
                self._enter_landing(drop_height)
                return True

        if self.y >= self.floor_win_y:
            drop_height = max(0.0, float(self.floor_win_y) - self.min_y_seen)
            self.y = float(self.floor_win_y)
            self.attached_hwnd = None
            self.attached_rect = None
            if self.state == "thrown" and abs(self.vy) > 420.0:
                self.vy = -self.vy * self.bounce_damping
                self.vx *= 0.78
            else:
                self._enter_landing(drop_height)
            return True
        return False

    def game_loop(self):
        dt = self.clock.restart() / 1000.0
        dt = max(0.001, min(dt, 0.05))

        if not self.isVisible():
            return

        if self.ignore_hwnd_timer > 0.0:
            self.ignore_hwnd_timer = max(0.0, self.ignore_hwnd_timer - dt)
            if self.ignore_hwnd_timer == 0.0:
                self.ignore_hwnd = None

        self._update_blink(dt)
        lerp_fast = 1.0 - math.exp(-18.0 * dt)

        # 1. Перетаскивание мышкой
        if self.is_dragging or self.state == "drag":
            if not is_left_mouse_down():
                self._finish_drag()
                return
            self.scale_x += (1.0 - self.scale_x) * lerp_fast
            self.scale_y += (1.0 - self.scale_y) * lerp_fast
            target_tilt = max(-16.0, min(16.0, -self.throw_vx * 0.012))
            self.angle += (target_tilt - self.angle) * lerp_fast
            self.throw_vx *= math.exp(-8.0 * dt)
            self.throw_vy *= math.exp(-8.0 * dt)
            self.update()
            return

        # 2. Полёт после броска / катапульты
        if self.state == "thrown":
            prev_y = self.y
            self.x += self.vx * dt
            self.y += self.vy * dt
            if self.y < self.min_y_seen:
                self.min_y_seen = self.y

            self.vy += self.gravity * dt
            self.vx *= math.exp(-0.5 * dt)

            speed_mag = math.hypot(self.vx, self.vy)
            if speed_mag > 220.0:
                spin_sign = 1.0 if self.vx >= 0 else -1.0
                self.angle = (self.angle + (abs(self.vx) * 0.35 + 240.0) * spin_sign * dt) % 360.0
            else:
                if self.angle > 180.0:
                    self.angle -= 360.0
                self.angle += (0.0 - self.angle) * lerp_fast

            self.scale_x = 1.0
            self.scale_y = 1.0

            if self.x < self.bound_left:
                self.x = float(self.bound_left)
                if self.vx < 0.0:
                    self.vx = -self.vx * self.bounce_damping
                self.direction = 1
            elif self.x > self.bound_right:
                self.x = float(self.bound_right)
                if self.vx > 0.0:
                    self.vx = -self.vx * self.bounce_damping
                self.direction = -1

            if self.y < self.bound_top:
                self.y = float(self.bound_top)
                if self.vy < 0.0:
                    self.vy = -self.vy * self.bounce_damping
                if self.y < self.min_y_seen:
                    self.min_y_seen = self.y

            self._handle_airborne_collisions(prev_y)
            self.move(int(round(self.x)), int(round(self.y)))
            self.update()
            return

        # 3. Анимация падения
        if self.state == "fall":
            prev_y = self.y
            self.fall_time += dt
            self.x += self.vx * dt
            self.y += self.vy * dt
            self.vy += self.gravity * dt
            self.vx *= math.exp(-1.2 * dt)

            self.scale_x += (0.89 - self.scale_x) * lerp_fast
            self.scale_y += (1.13 - self.scale_y) * lerp_fast
            self.angle = math.sin(self.fall_time * 18.0) * 11.0
            self.offset_y = 0.0

            if self.x < self.bound_left:
                self.x = float(self.bound_left)
                self.vx = abs(self.vx) * 0.4
            elif self.x > self.bound_right:
                self.x = float(self.bound_right)
                self.vx = -abs(self.vx) * 0.4

            self._handle_airborne_collisions(prev_y)
            self.move(int(round(self.x)), int(round(self.y)))
            self.update()
            return

        # Обновляем позицию привязанного окна
        if self.attached_hwnd is not None:
            if not self._update_attached_window(dt):
                self.move(int(round(self.x)), int(round(self.y)))
                self.update()
                return

        cur_floor = self._get_current_floor_y()
        left_b, right_b = self._get_current_walk_bounds()

        if self.y < cur_floor - 3.0 and self.state not in ("flip", "thrown", "fall", "drag"):
            self._start_fall(0.0, 30.0)
            return

        # 4. Анимация приземления
        if self.state == "land":
            self.land_time += dt
            p = min(1.0, self.land_time / self.land_duration)
            bell = math.sin(p * math.pi)
            if self.land_mode == "low":
                self.scale_x = 1.0 + bell * 0.10
                self.scale_y = 1.0 - bell * 0.09
            else:
                self.scale_x = 1.0 + bell * 0.22
                self.scale_y = 1.0 - bell * 0.20
            self.offset_y = 0.0
            self.angle = 0.0

            if p >= 1.0:
                self.land_mode = None
                self._reset_pose()
                self.state = "walk"

            self.y = float(cur_floor)
            self.move(int(round(self.x)), int(round(self.y)))
            self.update()
            return

        # 5. Плавное сальто
        if self.state == "flip":
            self.flip_time += dt
            p = min(1.0, self.flip_time / self.flip_duration)
            if p >= 1.0:
                self._enter_landing(self.flip_height)
            else:
                t = smoothstep(0.0, 1.0, p)
                self.offset_y = -math.sin(p * math.pi) * self.flip_height
                self.angle = -360.0 * t * self.flip_dir
                self.scale_x = 1.0
                self.scale_y = 1.0
                self.x += 85.0 * self.flip_dir * dt
                self.x = max(left_b, min(self.x, right_b))

            self.y = float(cur_floor)
            self.move(int(round(self.x)), int(round(self.y)))
            self.update()
            return

        # 6. Желейный рывок (dash)
        if self.state == "dash":
            self.dash_time += dt
            p = min(1.0, self.dash_time / self.dash_duration)

            if p < 0.18:
                t = smoothstep(0.0, 0.18, p)
                target_sx = 1.0 + 0.20 * t
                target_sy = 1.0 - 0.18 * t
                target_ang = -7.0 * t * self.direction
                speed_now = 0.0
            elif p < 0.76:
                t = (p - 0.18) / 0.58
                wobble = math.sin(t * math.pi * 3.0) * 0.07
                target_sx = 1.28 + wobble
                target_sy = 0.77 - wobble * 0.8
                target_ang = 10.0 * self.direction
                speed_now = self.base_speed * (2.6 * math.sin(t * math.pi) + 0.6)
                self.walk_cycle += 28.0 * dt
            else:
                t = (p - 0.76) / 0.24
                decay = (1.0 - t) ** 1.5
                wobble = math.sin(t * math.pi * 2.5) * 0.16 * decay
                target_sx = 1.0 - wobble
                target_sy = 1.0 + wobble * 0.9
                target_ang = -5.0 * decay * self.direction
                speed_now = self.base_speed * 0.4 * (1.0 - t)

            self.scale_x += (target_sx - self.scale_x) * lerp_fast
            self.scale_y += (target_sy - self.scale_y) * lerp_fast
            self.angle += (target_ang - self.angle) * lerp_fast
            self.offset_y = -abs(math.sin(self.walk_cycle)) * 2.5 if 0.18 <= p < 0.76 else 0.0
            self.x += speed_now * self.direction * dt

            if self.x <= left_b:
                self.x = left_b
                if self.attached_hwnd is not None and random.random() < 0.18:
                    self.ignore_hwnd = self.attached_hwnd
                    self.ignore_hwnd_timer = 0.35
                    self._detach_and_fall(-110.0, 20.0)
                    return
                self.direction = 1
                self.dash_time = self.dash_duration * 0.76
            elif self.x >= right_b:
                self.x = right_b
                if self.attached_hwnd is not None and random.random() < 0.18:
                    self.ignore_hwnd = self.attached_hwnd
                    self.ignore_hwnd_timer = 0.35
                    self._detach_and_fall(110.0, 20.0)
                    return
                self.direction = -1
                self.dash_time = self.dash_duration * 0.76

            if p >= 1.0:
                self._reset_pose()
                self.state = "walk"

            self.y = float(cur_floor)
            self.move(int(round(self.x)), int(round(self.y)))
            self.update()
            return

        # 7. Выразительная ходьба
        if self.state == "walk":
            self.walk_cycle += 13.5 * dt
            self.x += self.base_speed * self.direction * dt

            step_sin = math.sin(self.walk_cycle)
            step_abs = abs(step_sin)
            self.offset_y = -step_abs * 4.5
            self.angle = step_sin * 4.5
            self.scale_x = 1.0 + math.cos(self.walk_cycle * 2.0) * 0.04
            self.scale_y = 1.0 - math.cos(self.walk_cycle * 2.0) * 0.04

            if self.x <= left_b:
                if self.attached_hwnd is not None and random.random() < 0.08:
                    self.ignore_hwnd = self.attached_hwnd
                    self.ignore_hwnd_timer = 0.35
                    self._detach_and_fall(-75.0, 20.0)
                    return
                self.x = left_b
                self.direction = 1
            elif self.x >= right_b:
                if self.attached_hwnd is not None and random.random() < 0.08:
                    self.ignore_hwnd = self.attached_hwnd
                    self.ignore_hwnd_timer = 0.35
                    self._detach_and_fall(75.0, 20.0)
                    return
                self.x = right_b
                self.direction = -1

            if abs(self.x - self.last_check_x) < 0.1:
                self.stuck_timer += dt
                if self.stuck_timer > 0.8:
                    self.direction *= -1
                    self.x += self.direction * 6.0
                    self.stuck_timer = 0.0
            else:
                self.stuck_timer = 0.0
            self.last_check_x = self.x

            r = random.random()
            if r < 0.25 * dt:
                self.state = "idle"
                self.state_timer = random.uniform(1.0, 2.4)
                self._reset_pose()
            elif r < 0.38 * dt:
                self.start_dash()
            elif r < 0.44 * dt:
                self.start_backflip()

        # 8. Отдых на месте (idle)
        elif self.state == "idle":
            self.state_timer -= dt
            self.offset_y = 0.0
            self.angle = 0.0
            self.scale_x = 1.0
            self.scale_y = 1.0

            if self.state_timer <= 0.0:
                if random.random() < 0.5:
                    self.direction *= -1
                self.state = "walk"

        self.y = float(cur_floor)
        self.min_y_seen = self.y
        self.move(int(round(self.x)), int(round(self.y)))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.save()
        pivot_x = self.claude_x + self.claude_size / 2.0
        bottom_y = self.claude_y + self.claude_size
        center_y = self.claude_y + self.claude_size / 2.0

        if self.state in ("flip", "thrown", "fall"):
            painter.translate(pivot_x, center_y + self.offset_y)
            painter.rotate(self.angle)
            painter.scale(self.scale_x, self.scale_y)
            if self.direction == -1 and self.state == "flip":
                painter.scale(-1, 1)
            painter.translate(-pivot_x, -center_y)
        else:
            painter.translate(pivot_x, bottom_y + self.offset_y)
            painter.rotate(self.angle)
            painter.scale(self.scale_x, self.scale_y)
            if self.direction == -1 and self.state != "drag":
                painter.scale(-1, 1)
            painter.translate(-pivot_x, -bottom_y)

        if self.sprite is not None:
            # Тёмная подложка внутри корпуса, чтобы прозрачные глаза не просвечивали на белом фоне
            sw = self.sprite.width()
            sh = self.sprite.height()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(22, 22, 26))
            painter.drawRect(
                QRectF(
                    self.claude_x + sw * 0.22,
                    self.claude_y + sh * 0.25,
                    sw * 0.56,
                    sh * 0.40,
                )
            )
            painter.drawPixmap(int(self.claude_x), int(self.claude_y), self.sprite)
        else:
            draw_claude_art(
                painter,
                int(self.claude_x),
                int(self.claude_y),
                state=self.state,
                walk_cycle=self.walk_cycle,
                fall_time=self.fall_time,
                is_blinking=self.is_blinking,
            )

        painter.restore()

    def closeEvent(self, event):
        self.quit_app()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    raw_icon_pm = QPixmap(resource_path("claude.png"))
    claude_icon = make_claude_icon(raw_icon_pm if not raw_icon_pm.isNull() else None, 64)
    app.setWindowIcon(claude_icon)

    pet = ClaudePet(claude_icon)
    pet.show()

    signal.signal(signal.SIGINT, lambda *args: pet.quit_app())
    sig_timer = QTimer()
    sig_timer.timeout.connect(lambda: None)
    sig_timer.start(200)

    sys.exit(app.exec())