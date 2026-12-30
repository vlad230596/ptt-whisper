"""The Win32 surface this program uses, declared once with proper argtypes.

Everything here is plain ctypes -- no pywin32, no comtypes. The reason for declaring
argtypes/restype on every function rather than relying on the defaults is 64-bit
correctness: ctypes defaults an unannotated return value to `int` (32-bit), which
silently truncates handles and LRESULTs.
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import POINTER, Structure, Union, WinDLL, WinError, sizeof
from ctypes import wintypes as w

user32 = WinDLL("user32", use_last_error=True)
kernel32 = WinDLL("kernel32", use_last_error=True)
gdi32 = WinDLL("gdi32", use_last_error=True)
shell32 = WinDLL("shell32", use_last_error=True)
ole32 = WinDLL("ole32", use_last_error=True)
# shcore is loaded on demand, unlike the five above: it holds exactly one function this
# program calls (GetDpiForMonitor) and is not present at all before Windows 8.1, so a
# failure to load it must degrade to `system_dpi()` rather than stop the import.
_shcore_dll: WinDLL | None = None


def _shcore() -> WinDLL:
    global _shcore_dll
    if _shcore_dll is None:
        _shcore_dll = WinDLL("shcore", use_last_error=True)
    return _shcore_dll

ULONG_PTR = ctypes.c_size_t
LONG_PTR = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

# Re-exported so callers need not import ctypes.wintypes themselves.
MSG = w.MSG
POINT = w.POINT
RECT = w.RECT

# ------------------------------- constants ----------------------------------
WH_KEYBOARD_LL = 13
LLKHF_INJECTED = 0x10

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_QUIT = 0x0012
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_HOTKEY = 0x0312
WM_APP = 0x8000

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_RBUTTONUP = 0x0205
WM_LBUTTONUP = 0x0202
WM_LBUTTONDOWN = 0x0201
WM_MOUSEACTIVATE = 0x0021
# Sent to a per-monitor-DPI-aware window when it lands on a monitor with a different
# scale. wparam's low word is the new dpi; lparam points at the rectangle Windows
# suggests for it. See osd.StatusWindow._on_dpi_changed.
WM_DPICHANGED = 0x02E0
MA_ACTIVATE = 1
MA_NOACTIVATE = 3

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
# The two arrow keys F2's select-back needs (paste.select_back/collapse_selection).
# Both are *extended* keys: MapVirtualKeyW(VK_LEFT, 0) answers the numpad's own scan
# code (0x4B), so an injected event without KEYEVENTF_EXTENDEDKEY carries a scan code
# that says "numpad 4" to anything that looks at it rather than at wVk.
VK_LEFT = 0x25
VK_RIGHT = 0x27

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOW = 5
SW_SHOWNOACTIVATE = 4
SW_RESTORE = 9

SWP_NOACTIVATE = 0x0010
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
HWND_TOPMOST = -1

LWA_ALPHA = 0x00000002

DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_CALCRECT = 0x0400
DT_WORDBREAK = 0x0010
DT_NOPREFIX = 0x0800
TRANSPARENT = 1

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_EXTENDEDKEY = 0x0001

MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0  # GetDpiForMonitor: the scale the user actually chose

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
IDI_APPLICATION = 32512
IDC_ARROW = 32512

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
MF_CHECKED = 0x0008
MF_UNCHECKED = 0x0000
MF_GRAYED = 0x0001
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
ERROR_CLASS_ALREADY_EXISTS = 1410

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


# ------------------------------- structures ---------------------------------
class KBDLLHOOKSTRUCT(Structure):
    _fields_ = [
        ("vkCode", w.DWORD),
        ("scanCode", w.DWORD),
        ("flags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class WNDCLASSEXW(Structure):
    _fields_ = [
        ("cbSize", w.UINT),
        ("style", w.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", w.HINSTANCE),
        ("hIcon", w.HICON),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", w.HBRUSH),
        ("lpszMenuName", w.LPCWSTR),
        ("lpszClassName", w.LPCWSTR),
        ("hIconSm", w.HICON),
    ]


class PAINTSTRUCT(Structure):
    _fields_ = [
        ("hdc", w.HDC),
        ("fErase", w.BOOL),
        ("rcPaint", w.RECT),
        ("fRestore", w.BOOL),
        ("fIncUpdate", w.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class MONITORINFO(Structure):
    _fields_ = [
        ("cbSize", w.DWORD),
        ("rcMonitor", w.RECT),
        ("rcWork", w.RECT),
        ("dwFlags", w.DWORD),
    ]


class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", w.LONG),
        ("dy", w.LONG),
        ("mouseData", w.DWORD),
        ("dwFlags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", w.WORD),
        ("wScan", w.WORD),
        ("dwFlags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(Structure):
    _fields_ = [("uMsg", w.DWORD), ("wParamL", w.WORD), ("wParamH", w.WORD)]


class _INPUTUNION(Union):
    # MOUSEINPUT is the largest member; it must be present or INPUT comes out too
    # small and SendInput rejects the cbSize.
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


class NOTIFYICONDATAW(Structure):
    _fields_ = [
        ("cbSize", w.DWORD),
        ("hWnd", w.HWND),
        ("uID", w.UINT),
        ("uFlags", w.UINT),
        ("uCallbackMessage", w.UINT),
        ("hIcon", w.HICON),
        ("szTip", w.WCHAR * 128),
        ("dwState", w.DWORD),
        ("dwStateMask", w.DWORD),
        ("szInfo", w.WCHAR * 256),
        ("uVersion", w.UINT),
        ("szInfoTitle", w.WCHAR * 64),
        ("dwInfoFlags", w.DWORD),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, w.WPARAM, w.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


def _decl(dll, name, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


# ------------------------------- hooks & messages ---------------------------
SetWindowsHookExW = _decl(user32, "SetWindowsHookExW", w.HHOOK,
                          ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD)
UnhookWindowsHookEx = _decl(user32, "UnhookWindowsHookEx", w.BOOL, w.HHOOK)
CallNextHookEx = _decl(user32, "CallNextHookEx", LRESULT,
                       w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM)

GetMessageW = _decl(user32, "GetMessageW", w.BOOL,
                    POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
PeekMessageW = _decl(user32, "PeekMessageW", w.BOOL,
                     POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
SendMessageW = _decl(user32, "SendMessageW", LRESULT,
                     w.HWND, w.UINT, w.WPARAM, w.LPARAM)
SetFocus = _decl(user32, "SetFocus", w.HWND, w.HWND)
PM_REMOVE = 0x0001
WM_GETTEXT = 0x000D
WM_SETTEXT = 0x000C
TranslateMessage = _decl(user32, "TranslateMessage", w.BOOL, POINTER(w.MSG))
DispatchMessageW = _decl(user32, "DispatchMessageW", LRESULT, POINTER(w.MSG))
PostMessageW = _decl(user32, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
PostQuitMessage = _decl(user32, "PostQuitMessage", None, ctypes.c_int)
# The canonical way to stop another thread's message loop -- used to quit from the
# worker thread, since the loop runs on the main one.
PostThreadMessageW = _decl(user32, "PostThreadMessageW", w.BOOL,
                           w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
MessageBoxW = _decl(user32, "MessageBoxW", ctypes.c_int,
                    w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT)
MB_ICONINFORMATION = 0x00000040
MB_ICONERROR = 0x00000010
MB_TOPMOST = 0x00040000
DefWindowProcW = _decl(user32, "DefWindowProcW", LRESULT,
                       w.HWND, w.UINT, w.WPARAM, w.LPARAM)

# ------------------------------- windows ------------------------------------
RegisterClassExW = _decl(user32, "RegisterClassExW", w.ATOM, POINTER(WNDCLASSEXW))
CreateWindowExW = _decl(user32, "CreateWindowExW", w.HWND,
                        w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
DestroyWindow = _decl(user32, "DestroyWindow", w.BOOL, w.HWND)
ShowWindow = _decl(user32, "ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
SetWindowPos = _decl(user32, "SetWindowPos", w.BOOL, w.HWND, w.HWND,
                     ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT)
SetLayeredWindowAttributes = _decl(user32, "SetLayeredWindowAttributes", w.BOOL,
                                   w.HWND, w.COLORREF, w.BYTE, w.DWORD)
InvalidateRect = _decl(user32, "InvalidateRect", w.BOOL,
                       w.HWND, POINTER(w.RECT), w.BOOL)
GetClientRect = _decl(user32, "GetClientRect", w.BOOL, w.HWND, POINTER(w.RECT))
BeginPaint = _decl(user32, "BeginPaint", w.HDC, w.HWND, POINTER(PAINTSTRUCT))
EndPaint = _decl(user32, "EndPaint", w.BOOL, w.HWND, POINTER(PAINTSTRUCT))
SetTimer = _decl(user32, "SetTimer", ULONG_PTR, w.HWND, ULONG_PTR, w.UINT, w.LPVOID)
KillTimer = _decl(user32, "KillTimer", w.BOOL, w.HWND, ULONG_PTR)
LoadCursorW = _decl(user32, "LoadCursorW", ctypes.c_void_p, w.HINSTANCE, w.LPCWSTR)
LoadIconW = _decl(user32, "LoadIconW", w.HICON, w.HINSTANCE, w.LPCWSTR)
LoadImageW = _decl(user32, "LoadImageW", w.HANDLE, w.HINSTANCE, w.LPCWSTR,
                   w.UINT, ctypes.c_int, ctypes.c_int, w.UINT)
DestroyIcon = _decl(user32, "DestroyIcon", w.BOOL, w.HICON)
FindWindowW = _decl(user32, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
# The enumerating form: with a NULL parent it walks top-level windows, resuming after
# `hwndChildAfter`. review.py needs it because FindWindowW returns whichever window with
# that title Windows finds first, and a stale review process from an older build has the
# same title as this one's -- see review.py's _find_own_window.
FindWindowExW = _decl(user32, "FindWindowExW", w.HWND,
                      w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR)
GetSystemMetrics = _decl(user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXSMICON = 49
SM_CYSMICON = 50

# ------------------------------- foreground / focus -------------------------
GetForegroundWindow = _decl(user32, "GetForegroundWindow", w.HWND)
SetForegroundWindow = _decl(user32, "SetForegroundWindow", w.BOOL, w.HWND)
ClientToScreen = _decl(user32, "ClientToScreen", w.BOOL, w.HWND, POINTER(w.POINT))
BringWindowToTop = _decl(user32, "BringWindowToTop", w.BOOL, w.HWND)
IsWindow = _decl(user32, "IsWindow", w.BOOL, w.HWND)
IsWindowVisible = _decl(user32, "IsWindowVisible", w.BOOL, w.HWND)
IsIconic = _decl(user32, "IsIconic", w.BOOL, w.HWND)

# Subclassing someone else's window: replace its WNDPROC, keep the old one, and chain to
# it for everything not handled. review.py uses exactly this and nothing else does -- Dear
# PyGui owns its viewport's window, and intercepting WM_CLOSE there is what turns the
# title bar's X into "hide" instead of "exit the process" without forking Dear PyGui or
# polling for a window that has already gone. `...Ptr` is the 64-bit form; the returned
# value is the previous WNDPROC and must be passed to CallWindowProc, never to
# DefWindowProc, or the real window procedure is skipped.
#
# **The A forms, not the W ones, and that is not a typo.** `SetWindowLongPtrW` on a window
# whose procedure is currently ANSI does not merely install a procedure: it *converts the
# window to Unicode*, and Windows then stops translating WM_CHAR for it the way its owner
# expects. Dear PyGui's viewport window is an ANSI window (`IsWindowUnicode` is false on a
# freshly created one, measured), so subclassing it with the W form silently broke every
# non-Latin character typed into it -- "Привет" arrived as "Ïðèâåò", the cp1251 bytes read
# back as Latin-1 codepoints. The A form leaves the window ANSI and the characters intact.
# Verified across all four setter/chain combinations plus comctl32's `SetWindowSubclass`
# (which uses the W form internally and is broken the same way): the *setter* is what
# decides, and only the two A-setter variants keep Cyrillic working.
GWLP_WNDPROC = -4
SetWindowLongPtrA = _decl(user32, "SetWindowLongPtrA", LONG_PTR,
                          w.HWND, ctypes.c_int, LONG_PTR)
CallWindowProcA = _decl(user32, "CallWindowProcA", LRESULT,
                        LONG_PTR, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
IsWindowUnicode = _decl(user32, "IsWindowUnicode", w.BOOL, w.HWND)
AttachThreadInput = _decl(user32, "AttachThreadInput", w.BOOL, w.DWORD, w.DWORD, w.BOOL)
GetWindowThreadProcessId = _decl(user32, "GetWindowThreadProcessId", w.DWORD,
                                 w.HWND, POINTER(w.DWORD))
GetClassNameW = _decl(user32, "GetClassNameW", ctypes.c_int,
                      w.HWND, w.LPWSTR, ctypes.c_int)
GetWindowTextW = _decl(user32, "GetWindowTextW", ctypes.c_int,
                       w.HWND, w.LPWSTR, ctypes.c_int)
GetCurrentThreadId = _decl(kernel32, "GetCurrentThreadId", w.DWORD)
GetModuleHandleW = _decl(kernel32, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
# 0 when this process has no console at all. Non-zero does not mean the window is
# visible -- CREATE_NO_WINDOW gives a process a console whose window never shows.
GetConsoleWindow = _decl(kernel32, "GetConsoleWindow", w.HWND)

# ------------------------------- input --------------------------------------
SendInput = _decl(user32, "SendInput", w.UINT, w.UINT, POINTER(INPUT), ctypes.c_int)
GetAsyncKeyState = _decl(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
MapVirtualKeyW = _decl(user32, "MapVirtualKeyW", w.UINT, w.UINT, w.UINT)
# The safety net under the keyboard hook -- see hotkeys.HookListener. Both must be called
# on the thread that owns the hotkey, which is the one that installed the hook.
RegisterHotKey = _decl(user32, "RegisterHotKey", w.BOOL,
                       w.HWND, ctypes.c_int, w.UINT, w.UINT)
UnregisterHotKey = _decl(user32, "UnregisterHotKey", w.BOOL, w.HWND, ctypes.c_int)

# ------------------------------- clipboard ----------------------------------
OpenClipboard = _decl(user32, "OpenClipboard", w.BOOL, w.HWND)
CloseClipboard = _decl(user32, "CloseClipboard", w.BOOL)
EmptyClipboard = _decl(user32, "EmptyClipboard", w.BOOL)
EnumClipboardFormats = _decl(user32, "EnumClipboardFormats", w.UINT, w.UINT)
GetClipboardData = _decl(user32, "GetClipboardData", w.HANDLE, w.UINT)
SetClipboardData = _decl(user32, "SetClipboardData", w.HANDLE, w.UINT, w.HANDLE)
GetClipboardFormatNameW = _decl(user32, "GetClipboardFormatNameW", ctypes.c_int,
                                w.UINT, w.LPWSTR, ctypes.c_int)
RegisterClipboardFormatW = _decl(user32, "RegisterClipboardFormatW", w.UINT, w.LPCWSTR)
# Bumped by Windows every time the clipboard's *content* changes (not on every open/close),
# which is what lets a synthetic-Ctrl+C selection peek tell a real copy apart from "nothing
# was selected, so Ctrl+C did nothing" -- the latter leaves this number exactly where it
# was. Unused since F2 stopped capturing selections (2026-08-28); kept with
# paste.send_ctrl_c/read_clipboard_text, which are tested primitives, not app policy.
GetClipboardSequenceNumber = _decl(user32, "GetClipboardSequenceNumber", w.DWORD)
GlobalAlloc = _decl(kernel32, "GlobalAlloc", w.HGLOBAL, w.UINT, ctypes.c_size_t)
GlobalFree = _decl(kernel32, "GlobalFree", w.HGLOBAL, w.HGLOBAL)
GlobalLock = _decl(kernel32, "GlobalLock", w.LPVOID, w.HGLOBAL)
GlobalUnlock = _decl(kernel32, "GlobalUnlock", w.BOOL, w.HGLOBAL)
GlobalSize = _decl(kernel32, "GlobalSize", ctypes.c_size_t, w.HGLOBAL)

# ------------------------------- gdi ----------------------------------------
CreateFontW = _decl(gdi32, "CreateFontW", w.HFONT,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
                    w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.LPCWSTR)
SelectObject = _decl(gdi32, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
DeleteObject = _decl(gdi32, "DeleteObject", w.BOOL, w.HGDIOBJ)
CreateSolidBrush = _decl(gdi32, "CreateSolidBrush", w.HBRUSH, w.COLORREF)
SetTextColor = _decl(gdi32, "SetTextColor", w.COLORREF, w.HDC, w.COLORREF)
SetBkMode = _decl(gdi32, "SetBkMode", ctypes.c_int, w.HDC, ctypes.c_int)
FillRect = _decl(user32, "FillRect", ctypes.c_int, w.HDC, POINTER(w.RECT), w.HBRUSH)
DrawTextW = _decl(user32, "DrawTextW", ctypes.c_int,
                  w.HDC, w.LPCWSTR, ctypes.c_int, POINTER(w.RECT), w.UINT)
GetDC = _decl(user32, "GetDC", w.HDC, w.HWND)
ReleaseDC = _decl(user32, "ReleaseDC", ctypes.c_int, w.HWND, w.HDC)
CreatePen = _decl(gdi32, "CreatePen", w.HPEN, ctypes.c_int, ctypes.c_int, w.COLORREF)
GetStockObject = _decl(gdi32, "GetStockObject", w.HGDIOBJ, ctypes.c_int)
RoundRect = _decl(gdi32, "RoundRect", w.BOOL, w.HDC, ctypes.c_int, ctypes.c_int,
                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
PS_SOLID = 0
NULL_BRUSH = 5
SaveDC = _decl(gdi32, "SaveDC", ctypes.c_int, w.HDC)
RestoreDC = _decl(gdi32, "RestoreDC", w.BOOL, w.HDC, ctypes.c_int)

# Regions -- GDI's vector clip primitive, used by osd.py to fill a microphone-shaped
# glyph from the bottom without a bitmap mask. A region is an ordinary GDI object: it
# must be DeleteObject'ed, and SelectClipRgn/ExtSelectClipRgn do *not* take ownership of
# the one they are given, so a cached region stays the caller's to free.
CreateRectRgn = _decl(gdi32, "CreateRectRgn", w.HRGN,
                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
CreateRoundRectRgn = _decl(gdi32, "CreateRoundRectRgn", w.HRGN,
                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int)
CreateEllipticRgn = _decl(gdi32, "CreateEllipticRgn", w.HRGN,
                          ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
CombineRgn = _decl(gdi32, "CombineRgn", ctypes.c_int,
                   w.HRGN, w.HRGN, w.HRGN, ctypes.c_int)
OffsetRgn = _decl(gdi32, "OffsetRgn", ctypes.c_int, w.HRGN, ctypes.c_int, ctypes.c_int)
# ExtSelectClipRgn rather than SelectClipRgn: a BeginPaint DC already carries the update
# region as its clip, and SelectClipRgn would replace it outright, so RGN_AND is what
# keeps a partial repaint partial.
ExtSelectClipRgn = _decl(gdi32, "ExtSelectClipRgn", ctypes.c_int,
                         w.HDC, w.HRGN, ctypes.c_int)

RGN_AND = 1
RGN_OR = 2
RGN_XOR = 3
RGN_DIFF = 4
RGN_COPY = 5
NULLREGION = 1

# ------------------------------- monitors & dpi -----------------------------
GetCursorPos = _decl(user32, "GetCursorPos", w.BOOL, POINTER(w.POINT))
MonitorFromPoint = _decl(user32, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
GetMonitorInfoW = _decl(user32, "GetMonitorInfoW", w.BOOL, w.HANDLE, POINTER(MONITORINFO))
# POINT is passed by value, matching the real Win32
# signature (BOOL PtInRect(const RECT*, POINT)).
PtInRect = _decl(user32, "PtInRect", w.BOOL, POINTER(w.RECT), w.POINT)

# ------------------------------- tray ---------------------------------------
Shell_NotifyIconW = _decl(shell32, "Shell_NotifyIconW", w.BOOL, w.DWORD,
                          POINTER(NOTIFYICONDATAW))
# Explorer broadcasts "TaskbarCreated" whenever its taskbar comes up -- at logon and
# after an Explorer restart -- and every tray icon has to be added again on it.
RegisterWindowMessageW = _decl(user32, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
# An elevated process does not receive that broadcast from a non-elevated Explorer
# (UIPI) unless the message is explicitly let through.
ChangeWindowMessageFilterEx = _decl(user32, "ChangeWindowMessageFilterEx", w.BOOL,
                                    w.HWND, w.UINT, w.DWORD, w.LPVOID)
MSGFLT_ALLOW = 1
CreatePopupMenu = _decl(user32, "CreatePopupMenu", w.HMENU)
DestroyMenu = _decl(user32, "DestroyMenu", w.BOOL, w.HMENU)
AppendMenuW = _decl(user32, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, ULONG_PTR, w.LPCWSTR)
TrackPopupMenu = _decl(user32, "TrackPopupMenu", w.BOOL, w.HMENU, w.UINT,
                       ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID)

# ------------------------------- process ------------------------------------
advapi32 = WinDLL("advapi32", use_last_error=True)

CreateMutexW = _decl(kernel32, "CreateMutexW", w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
OpenMutexW = _decl(kernel32, "OpenMutexW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
SYNCHRONIZE = 0x00100000
OpenProcess = _decl(kernel32, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
CloseHandle = _decl(kernel32, "CloseHandle", w.BOOL, w.HANDLE)
GetCurrentProcessId = _decl(kernel32, "GetCurrentProcessId", w.DWORD)
GetCurrentProcess = _decl(kernel32, "GetCurrentProcess", w.HANDLE)
GetCurrentThread = _decl(kernel32, "GetCurrentThread", w.HANDLE)
SetPriorityClass = _decl(kernel32, "SetPriorityClass", w.BOOL, w.HANDLE, w.DWORD)
SetThreadPriority = _decl(kernel32, "SetThreadPriority", w.BOOL, w.HANDLE, ctypes.c_int)
ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
THREAD_PRIORITY_TIME_CRITICAL = 15
OpenProcessToken = _decl(advapi32, "OpenProcessToken", w.BOOL,
                         w.HANDLE, w.DWORD, POINTER(w.HANDLE))
GetTokenInformation = _decl(advapi32, "GetTokenInformation", w.BOOL,
                            w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, POINTER(w.DWORD))
GetSidSubAuthorityCount = _decl(advapi32, "GetSidSubAuthorityCount",
                                POINTER(ctypes.c_ubyte), w.LPVOID)
GetSidSubAuthority = _decl(advapi32, "GetSidSubAuthority", POINTER(w.DWORD),
                           w.LPVOID, w.DWORD)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 1601-01-01 to 1970-01-01, in the 100 ns ticks FILETIME counts.
_EPOCH_DELTA_100NS = 116444736000000000


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", w.DWORD), ("dwHighDateTime", w.DWORD)]


GetProcessTimes = _decl(kernel32, "GetProcessTimes", w.BOOL, w.HANDLE,
                        POINTER(FILETIME), POINTER(FILETIME), POINTER(FILETIME),
                        POINTER(FILETIME))
TOKEN_QUERY = 0x0008
_TOKEN_INTEGRITY_LEVEL = 25
SECURITY_MANDATORY_MEDIUM_RID = 0x2000
SECURITY_MANDATORY_HIGH_RID = 0x3000


class _SID_AND_ATTRIBUTES(Structure):
    _fields_ = [("Sid", w.LPVOID), ("Attributes", w.DWORD)]


class TOKEN_MANDATORY_LABEL(Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


def claim_mutex(name: str) -> bool:
    """Claim the named mutex `name`, and say whether this process is the first to.

    The handle is **leaked deliberately**: the object has to outlive this call and live
    exactly as long as the process, which is the whole point -- Windows destroys it when
    the last handle closes, so a process that dies (cleanly, killed, or crashed) stops
    announcing itself with no cleanup code anywhere and nothing stale left behind. Same
    mechanism and same reasoning as `app.claim_single_instance`.
    """
    CreateMutexW(None, True, name)
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def mutex_exists(name: str) -> bool:
    """Whether some process is holding the named mutex `name`. Measured at **1.5 us**.

    The point of asking this way: on this machine a TCP connect to a *closed* loopback
    port does not fail fast -- the refusal arrives ~2.01 s later, whatever timeout is
    asked for (measured across four ports and two timeouts; almost certainly a security
    product on the Windows Filtering Platform). So "nothing is listening" -- the answer
    the review-window plumbing needs before it can spawn one -- cost two seconds of
    silence every time it was asked by connecting. A kernel object answers the same
    question a million times faster and cannot be intercepted by anything on the network
    path, because there is no network path.

    **The handle is closed, and that is load-bearing rather than tidiness.** A handle
    held here would keep the object alive after its owner exited, so this would keep
    answering True forever and a review window could never be started again.
    """
    handle = OpenMutexW(SYNCHRONIZE, False, name)
    if not handle:
        return False
    CloseHandle(handle)
    return True


def process_integrity_level(pid: int) -> int | None:
    """The process's mandatory integrity level RID, or None if it cannot be read.

    Used to predict whether messages can be posted to it at all: Windows blocks most
    window messages travelling from a lower integrity level to a higher one, so an
    instance started elevated cannot be driven from an ordinary prompt.
    """
    handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        token = w.HANDLE()
        if not OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            size = w.DWORD()
            GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0,
                                ctypes.byref(size))
            if not size.value:
                return None
            buffer = (ctypes.c_byte * size.value)()
            if not GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buffer,
                                       size.value, ctypes.byref(size)):
                return None
            label = ctypes.cast(buffer, POINTER(TOKEN_MANDATORY_LABEL)).contents
            count = GetSidSubAuthorityCount(label.Label.Sid)
            rid = GetSidSubAuthority(label.Label.Sid, count.contents.value - 1)
            return rid.contents.value
        finally:
            CloseHandle(token)
    finally:
        CloseHandle(handle)


def process_start_time(pid: int) -> float | None:
    """When that process was created, as a POSIX timestamp, or None.

    Asked of Windows rather than of anything the process publishes about itself, so it
    answers for an instance started by an older build too -- which is exactly the
    instance whose age you want to know.

    `GetProcessTimes` reports creation in UTC 100-nanosecond ticks since 1601-01-01;
    `_EPOCH_DELTA_100NS` is the offset to the Unix epoch.
    """
    handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel, user = (FILETIME() for _ in range(4))
        if not GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                               ctypes.byref(kernel), ctypes.byref(user)):
            return None
    finally:
        CloseHandle(handle)
    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
    if not ticks:
        return None
    return (ticks - _EPOCH_DELTA_100NS) / 1e7


def current_integrity_level() -> int | None:
    return process_integrity_level(GetCurrentProcessId())


CoInitializeEx = _decl(ole32, "CoInitializeEx", ctypes.c_long, w.LPVOID, w.DWORD)
COINIT_MULTITHREADED = 0x0
_S_FALSE = 1
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_com_ready = threading.local()


def ensure_com() -> None:
    """Initialise COM on the calling thread, once per thread.

    Needed because WASAPI is COM-based and PortAudio does not initialise it for you:
    starting a capture stream from a bare worker thread fails with a misleading
    "Unanticipated host error ... WdmSyncIoctl" (measured -- the same stream opens fine
    on the main thread, which already has COM up, and fine on a worker thread once this
    has been called).
    """
    if getattr(_com_ready, "done", False):
        return
    hr = CoInitializeEx(None, COINIT_MULTITHREADED)
    # S_OK, S_FALSE (already initialised on this thread) and RPC_E_CHANGED_MODE
    # (initialised in the other apartment model) all leave COM usable here.
    if hr < 0 and hr != _RPC_E_CHANGED_MODE:
        raise WinError(hr, "CoInitializeEx failed")
    _com_ready.done = True


def int_resource(value: int):
    """MAKEINTRESOURCE: pass an integer resource id where the API wants an LPCWSTR."""
    return ctypes.cast(ctypes.c_void_p(value), ctypes.c_wchar_p)


def rgb(color: tuple[int, int, int]) -> int:
    """(R, G, B) -> COLORREF, which is 0x00BBGGRR."""
    r, g, b = color
    return r | (g << 8) | (b << 16)


def set_dpi_aware() -> None:
    """Best-effort per-monitor DPI awareness, so the OSD is crisp on any monitor."""
    try:
        fn = _decl(user32, "SetProcessDpiAwarenessContext", w.BOOL, ctypes.c_void_p)
        fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except (AttributeError, OSError):
        pass


def system_dpi() -> int:
    """DPI of the primary monitor, for windows that do not exist yet.

    `dpi_for_window` needs an hwnd; the microphone chooser has to size its viewport and
    scale its font before Dear PyGui creates one.
    """
    try:
        fn = _decl(user32, "GetDpiForSystem", w.UINT)
        return fn() or 96
    except (AttributeError, OSError):
        return 96


def dpi_for_window(hwnd: int) -> int:
    try:
        fn = _decl(user32, "GetDpiForWindow", w.UINT, w.HWND)
        return fn(hwnd) or 96
    except (AttributeError, OSError):
        return 96


def dpi_for_monitor(monitor: int) -> int:
    """Effective DPI of `monitor`, for a window that is not on it yet.

    `dpi_for_window` answers for the monitor a window is on *now*, which is the wrong
    question whenever the size has to be decided before the move -- the OSD measures
    itself, then places itself under the pointer, which may be on a monitor at another
    scale (see `osd.StatusWindow._on_live_start`). Falls back to the primary monitor's
    DPI rather than to a bare 96: on a single-monitor 144-dpi machine that guess is right
    and 96 would be wrong.
    """
    try:
        fn = _decl(_shcore(), "GetDpiForMonitor", ctypes.c_long, w.HANDLE, ctypes.c_int,
                   POINTER(w.UINT), POINTER(w.UINT))
        x, y = w.UINT(), w.UINT()
        if fn(monitor, MDT_EFFECTIVE_DPI, ctypes.byref(x), ctypes.byref(y)) == 0:
            return x.value or system_dpi()
    except (AttributeError, OSError):
        pass
    return system_dpi()


def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def raise_input_priority() -> bool:
    """Put this process above ordinary CPU load, and the calling thread above that.

    Called on the thread that owns the keyboard hook. Both halves matter: the hook
    callback is Python, so it waits for whichever thread holds the GIL, and on a
    saturated machine an ordinary-priority holder can be descheduled *while holding it*.
    See config.py's RAISE_PRIORITY for the measurement.
    """
    process = SetPriorityClass(GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS)
    thread = SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL)
    return bool(process and thread)


def raise_last_error(what: str) -> None:
    err = ctypes.get_last_error()
    if err:
        raise WinError(err, f"{what} failed")
    raise OSError(f"{what} failed")


__all__ = [name for name in dir() if not name.startswith("_")]
