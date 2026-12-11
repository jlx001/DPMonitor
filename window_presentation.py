"""Windows presentation helpers for DeepSeekInfo's managed window."""

import ctypes


BACKGROUND_FLAG = "--background"
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000


def is_background_launch(argv) -> bool:
    return BACKGROUND_FLAG in list(argv)[1:]


def taskbar_hidden_ex_style(style: int) -> int:
    return (int(style) | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW


def hide_taskbar_button(hwnd, user32=None) -> bool:
    if not hwnd:
        return False
    if user32 is None:
        user32 = ctypes.windll.user32
    try:
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        hidden_style = taskbar_hidden_ex_style(style)
        if hidden_style == style:
            return True
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, hidden_style)
        updated = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        return bool(updated & WS_EX_TOOLWINDOW)
    except (AttributeError, OSError):
        return False
