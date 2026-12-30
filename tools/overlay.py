# tools/overlay.py - Native topmost GDI overlay for thermal warnings and security alert banners
# Implementation details:
# Uses Win32 layered/transparent popup windows via ctypes (user32/gdi32) with WS_EX_NOACTIVATE
# so warnings surface above fullscreen or desktop apps without stealing keyboard focus or clicks.
# Supports both legacy positional thermal warnings (<temp> <component>) and structured --alert
# cards (<title> <body> [severity] [duration_sec]) with WM_TIMER auto-dismissal.

import ctypes
from ctypes import wintypes
import sys


# Win32 window and GDI constants
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_POPUP = 0x80000000

LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002

WM_PAINT = 0x000F
WM_DESTROY = 0x0002
WM_TIMER = 0x0113

DT_LEFT = 0x00000000
DT_CENTER = 0x00000001
DT_WORDBREAK = 0x00000010
DT_SINGLELINE = 0x00000020
DT_END_ELLIPSIS = 0x00008000

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

# Explicit 64-bit Win32 signatures to avoid pointer/HANDLE truncation on x64 Python
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
user32.DrawTextW.restype = ctypes.c_int
user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
user32.FillRect.restype = ctypes.c_int
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wintypes.BOOL
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class WNDCLASS(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _run_window(class_name: str, win_title: str, ex_style: int, x: int, y: int, width: int, height: int, paint_cb, duration_sec: int = 0, colorkey: bool = False, alpha: int = 235) -> None:
    def wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            paint_cb(hdc, width, height)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_TIMER and wparam == 1:
            user32.KillTimer(hwnd, 1)
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    wndproc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    wndproc_c = wndproc_type(wndproc)

    h_inst = kernel32.GetModuleHandleW(None)
    bg_brush = gdi32.CreateSolidBrush(0x000000 if colorkey else 0x00221814)

    wndclass = WNDCLASS()
    wndclass.hInstance = h_inst
    wndclass.lpszClassName = class_name
    wndclass.lpfnWndProc = wndproc_c
    wndclass.hbrBackground = bg_brush
    user32.RegisterClassW(ctypes.byref(wndclass))

    hwnd = user32.CreateWindowExW(
        ex_style,
        class_name,
        win_title,
        WS_POPUP,
        x,
        y,
        width,
        height,
        None,
        None,
        h_inst,
        None,
    )

    if colorkey:
        user32.SetLayeredWindowAttributes(hwnd, 0, 0, LWA_COLORKEY)
    else:
        user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)

    if duration_sec > 0:
        user32.SetTimer(hwnd, 1, int(duration_sec * 1000), None)

    user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE avoids stealing focus from active apps
    user32.UpdateWindow(hwnd)

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    gdi32.DeleteObject(bg_brush)


def _show_thermal_overlay(temp: str, component: str) -> None:
    text = f"[ KIKO'S WARNING ] {component} THERMAL THRESHOLD EXCEEDED ({temp}°C)"
    width, height = 1000, 100
    screen_width = user32.GetSystemMetrics(0)

    def paint_thermal(hdc, w, h):
        hfont = gdi32.CreateFontW(36, 0, 0, 0, 400, 0, 0, 0, 0, 0, 0, 5, 0, "Consolas")
        old_font = gdi32.SelectObject(hdc, hfont)
        gdi32.SetTextColor(hdc, 0x00FFFF00)  # Pure cyan (BGR)
        gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
        rect = wintypes.RECT(0, 0, w, h)
        user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), DT_SINGLELINE | DT_CENTER)
        gdi32.SelectObject(hdc, old_font)
        gdi32.DeleteObject(hfont)

    ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    _run_window(
        "KikoThermalOverlayClass",
        "Kiko Overlay",
        ex_style,
        int((screen_width - width) / 2),
        100,
        width,
        height,
        paint_thermal,
        duration_sec=0,
        colorkey=True,
    )


def _show_security_alert(title: str, body: str, severity: str, duration_sec: int) -> None:
    width, height = 560, 146
    screen_width = user32.GetSystemMetrics(0)
    x = max(16, screen_width - width - 24)
    y = 28

    accent_color = 0x004F4DFF if severity.upper() == "HIGH" else 0x0020B0FF  # Red vs Amber (BGR)
    bg_color = 0x00221814       # Deep slate (#141822)
    border_color = 0x00524238   # Muted border (#384252)
    text_color = 0x00F8F4F2     # Light crisp text
    hint_color = 0x00B2A49A     # Muted hint text

    def paint_alert(hdc, w, h):
        bg_brush = gdi32.CreateSolidBrush(bg_color)
        border_brush = gdi32.CreateSolidBrush(border_color)
        accent_brush = gdi32.CreateSolidBrush(accent_color)

        full_rc = wintypes.RECT(0, 0, w, h)
        user32.FillRect(hdc, ctypes.byref(full_rc), border_brush)
        inner_rc = wintypes.RECT(1, 1, w - 1, h - 1)
        user32.FillRect(hdc, ctypes.byref(inner_rc), bg_brush)
        stripe_rc = wintypes.RECT(1, 1, 8, h - 1)
        user32.FillRect(hdc, ctypes.byref(stripe_rc), accent_brush)

        gdi32.SetBkMode(hdc, 1)  # TRANSPARENT

        title_font = gdi32.CreateFontW(19, 0, 0, 0, 700, 0, 0, 0, 0, 0, 0, 5, 0, "Consolas")
        body_font = gdi32.CreateFontW(15, 0, 0, 0, 400, 0, 0, 0, 0, 0, 0, 5, 0, "Consolas")
        hint_font = gdi32.CreateFontW(14, 0, 0, 0, 400, 0, 0, 0, 0, 0, 0, 5, 0, "Consolas")

        old_font = gdi32.SelectObject(hdc, title_font)
        gdi32.SetTextColor(hdc, accent_color)
        title_rc = wintypes.RECT(20, 12, w - 16, 40)
        user32.DrawTextW(hdc, title, -1, ctypes.byref(title_rc), DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

        gdi32.SelectObject(hdc, body_font)
        gdi32.SetTextColor(hdc, text_color)
        body_rc = wintypes.RECT(20, 42, w - 16, h - 34)
        user32.DrawTextW(hdc, body, -1, ctypes.byref(body_rc), DT_LEFT | DT_WORDBREAK | DT_END_ELLIPSIS)

        gdi32.SelectObject(hdc, hint_font)
        gdi32.SetTextColor(hdc, hint_color)
        hint_rc = wintypes.RECT(20, h - 28, w - 16, h - 8)
        user32.DrawTextW(
            hdc,
            "Action needed in Kiko terminal -> inspect / kill / allow",
            -1,
            ctypes.byref(hint_rc),
            DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS,
        )

        gdi32.SelectObject(hdc, old_font)
        gdi32.DeleteObject(title_font)
        gdi32.DeleteObject(body_font)
        gdi32.DeleteObject(hint_font)
        gdi32.DeleteObject(bg_brush)
        gdi32.DeleteObject(border_brush)
        gdi32.DeleteObject(accent_brush)

    ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    _run_window(
        "KikoSecurityAlertClass",
        "Kiko Security Alert",
        ex_style,
        x,
        y,
        width,
        height,
        paint_alert,
        duration_sec=duration_sec,
        colorkey=False,
        alpha=235,
    )


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--alert":
        title = sys.argv[2] if len(sys.argv) >= 3 else "[KIKO SECURITY] Suspicious Activity Detected"
        body = sys.argv[3] if len(sys.argv) >= 4 else "Inspect details in Kiko terminal."
        severity = sys.argv[4] if len(sys.argv) >= 5 else "MEDIUM"
        try:
            duration_sec = int(sys.argv[5]) if len(sys.argv) >= 6 else 12
        except ValueError:
            duration_sec = 12
        _show_security_alert(title, body, severity, duration_sec)
        return

    temp = sys.argv[1] if len(sys.argv) >= 2 else "XX.X"
    component = sys.argv[2] if len(sys.argv) >= 3 else "CPU"
    _show_thermal_overlay(temp, component)


if __name__ == "__main__":
    main()
