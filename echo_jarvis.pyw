"""
EchoJarvis: control a Windows PC from an Amazon Echo, entirely on the local network.

The PC pretends to be a set of Belkin WeMo plugs. Each plug gets its own TCP port
because the Echo always POSTs to /upnp/control/basicevent1 and ignores the path in
setup.xml, so the port is the only way to tell plugs apart.

Standard library only; run it with pythonw.exe.
`python echo_jarvis.pyw --make-icon` rebuilds echo_jarvis.ico and logo.png.
"""

import asyncio
import ctypes
import ipaddress
import json
import math
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import winreg
import zlib
from ctypes import wintypes


APP_NAME = "EchoJarvis"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT_PATH = os.path.abspath(__file__)
CONFIG_PATH = os.path.join(BASE_DIR, "devices.json")
EXAMPLE_PATH = os.path.join(BASE_DIR, "devices.example.json")
LOG_PATH = os.path.join(BASE_DIR, "echo_jarvis.log")
ICON_PATH = os.path.join(BASE_DIR, "echo_jarvis.ico")
LOGO_PATH = os.path.join(BASE_DIR, "logo.png")

BASE_PORT = 12340
FIREWALL_PORT_MAX = 12399  # keep in sync with Setup.bat
SSDP_GROUP = "239.255.255.250"
SSDP_PORT = 1900

MAX_HEADER_BYTES = 16 * 1024
MAX_BODY_BYTES = 64 * 1024
HTTP_TIMEOUT = 10.0
DEBOUNCE_SECONDS = 1.0
STATE_ECHO_SECONDS = 5.0
SSDP_REPLY_GAP = 0.04      # the Echo drops replies sent back-to-back
SSDP_DEDUPE_SECONDS = 3.0
SLEEP_DELAY_SECONDS = 1.5

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = APP_NAME

ACTIONS = ("MEDIA_PLAY_PAUSE", "MEDIA_NEXT", "MEDIA_PREV", "VOLUME_MUTE", "SET_VOLUME",
           "LOCK", "HOTKEY", "OPEN", "KILL", "SHUTDOWN_TIMED", "SHUTDOWN_ABORT", "SLEEP")
ACTION_ALIASES = {"SAVE_CLIP": "HOTKEY"}  # old name, defaults to DEFAULT_CLIP_HOTKEY
ACTIONS_NEEDING_TARGET = ("OPEN", "KILL", "SET_VOLUME", "HOTKEY")
DEFAULT_CLIP_HOTKEY = "alt+q"
HOTKEY_STEP_DELAY = 0.03
SHUTDOWN_DELAY_SECONDS = 60
# Volume-key fallback for when Core Audio fails. One key press is 2% on Windows 11.
FALLBACK_VOLUME_DOWN_PRESSES = 100
VOLUME_KEY_STEP_PERCENT = 2

DEFAULT_CONFIG = {
    "devices": [
        {"name": "Media", "port": 12340, "on_action": "MEDIA_PLAY_PAUSE", "off_action": "MEDIA_PLAY_PAUSE"},
        {"name": "Mute", "port": 12341, "on_action": "VOLUME_MUTE", "off_action": "VOLUME_MUTE"},
        {"name": "Lock PC", "port": 12342, "on_action": "LOCK"},
    ]
    # Named "Audio" because Alexa takes anything with "volume" as a command for its own speaker.
    + [{"name": f"Audio {pct}", "port": 12341 + pct // 10, "on_action": "SET_VOLUME", "on_target": pct}
       for pct in range(20, 101, 10)]
    + [
        {"name": "Clip", "port": 12352, "on_action": "HOTKEY", "on_target": "alt+q"},
        {"name": "Shutdown", "port": 12353, "on_action": "SHUTDOWN_TIMED", "off_action": "SHUTDOWN_ABORT"},
    ]
}


user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
powrprof = ctypes.WinDLL("powrprof", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HICON = wintypes.HANDLE
HCURSOR = wintypes.HANDLE
HBRUSH = wintypes.HANDLE
HMENU = wintypes.HANDLE
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", HICON),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),  # union with uTimeout
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    # MOUSEINPUT is the largest member; it must be present so sizeof(INPUT) matches Win32.
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]


class TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", LUID_AND_ATTRIBUTES * 1)]


def _sig(func, restype, *argtypes):
    func.restype = restype
    func.argtypes = list(argtypes)


_sig(user32.RegisterClassExW, wintypes.ATOM, ctypes.POINTER(WNDCLASSEXW))
_sig(user32.CreateWindowExW, wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
     wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
     wintypes.HWND, HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
_sig(user32.DefWindowProcW, LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.DestroyWindow, wintypes.BOOL, wintypes.HWND)
_sig(user32.GetMessageW, wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
_sig(user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG))
_sig(user32.PostQuitMessage, None, ctypes.c_int)
_sig(user32.PostMessageW, wintypes.BOOL, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.LoadIconW, HICON, wintypes.HINSTANCE, wintypes.LPVOID)
_sig(user32.CreatePopupMenu, HMENU)
_sig(user32.AppendMenuW, wintypes.BOOL, HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
_sig(user32.TrackPopupMenu, wintypes.BOOL, HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, wintypes.HWND, wintypes.LPVOID)
_sig(user32.DestroyMenu, wintypes.BOOL, HMENU)
_sig(user32.GetCursorPos, wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
_sig(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
_sig(user32.RegisterWindowMessageW, wintypes.UINT, wintypes.LPCWSTR)
_sig(user32.MessageBoxW, ctypes.c_int, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
_sig(user32.SendInput, wintypes.UINT, wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_sig(user32.MapVirtualKeyW, wintypes.UINT, wintypes.UINT, wintypes.UINT)
_sig(user32.LockWorkStation, wintypes.BOOL)
_sig(shell32.Shell_NotifyIconW, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_sig(kernel32.GetModuleHandleW, wintypes.HMODULE, wintypes.LPCWSTR)
_sig(kernel32.CreateMutexW, wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_sig(kernel32.GetCurrentProcess, wintypes.HANDLE)
_sig(kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
_sig(advapi32.OpenProcessToken, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
_sig(advapi32.LookupPrivilegeValueW, wintypes.BOOL, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(LUID))
_sig(advapi32.AdjustTokenPrivileges, wintypes.BOOL, wintypes.HANDLE, wintypes.BOOL,
     ctypes.POINTER(TOKEN_PRIVILEGES), wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
_sig(powrprof.SetSuspendState, wintypes.BOOLEAN, wintypes.BOOLEAN, wintypes.BOOLEAN, wintypes.BOOLEAN)
_sig(user32.LoadImageW, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
     ctypes.c_int, ctypes.c_int, wintypes.UINT)
_sig(user32.DestroyIcon, wintypes.BOOL, HICON)
_sig(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_sig(user32.SetProcessDPIAware, wintypes.BOOL)

ole32 = ctypes.WinDLL("ole32", use_last_error=True)
_sig(ole32.CoInitialize, ctypes.c_long, wintypes.LPVOID)
_sig(ole32.CoUninitialize, None)
_sig(ole32.CoCreateInstance, ctypes.c_long, ctypes.POINTER(GUID), wintypes.LPVOID, wintypes.DWORD,
     ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
_sig(ole32.CLSIDFromString, ctypes.c_long, wintypes.LPCWSTR, ctypes.POINTER(GUID))

# Win32 constants
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_ICON_READY = WM_APP + 2  # posted by the icon-generator thread when echo_jarvis.ico exists

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_WARNING, NIIF_ERROR = 0x1, 0x2, 0x3

MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR = 0x0, 0x1, 0x8, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100

MB_OK, MB_ICONERROR, MB_ICONWARNING, MB_SETFOREGROUND, MB_TOPMOST = 0x0, 0x10, 0x30, 0x10000, 0x40000

IDI_APPLICATION = 32512
ERROR_ALREADY_EXISTS = 183
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
SM_CXSMICON, SM_CYSMICON = 49, 50

# Windows Core Audio (MMDeviceAPI / EndpointVolume)
CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
IID_IAudioEndpointVolume = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
CLSCTX_ALL = 0x17
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106: COM already initialised differently; still usable
eRender, eConsole = 0, 0

VK_MEDIA_PLAY_PAUSE = 0xB3
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
# Standard (E0-prefixed) scan codes, used if MapVirtualKeyW returns 0 for a key on some layouts.
MEDIA_SCAN_CODES = {VK_MEDIA_PLAY_PAUSE: 0x22, VK_MEDIA_NEXT_TRACK: 0x19, VK_MEDIA_PREV_TRACK: 0x10,
                    VK_VOLUME_MUTE: 0x20, VK_VOLUME_DOWN: 0x2E, VK_VOLUME_UP: 0x30}
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
INPUT_KEYBOARD = 1
MAPVK_VK_TO_VSC = 0

# HOTKEY combo parts. Modifiers are pressed in the order written and released in reverse.
HOTKEY_MODIFIERS = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}  # VK_CONTROL/MENU/SHIFT/LWIN
HOTKEY_EXTENDED = {0x5B}  # the Windows key is an extended key; ctrl/alt/shift (left) and a-z/0-9/F-keys are not
HOTKEY_KEYS = {**{chr(c): ord(chr(c).upper()) for c in range(ord("a"), ord("z") + 1)},
               **{str(d): ord(str(d)) for d in range(10)},
               **{f"f{n}": 0x6F + n for n in range(1, 13)}}  # VK_F1 = 0x70

TOKEN_ADJUST_PRIVILEGES, TOKEN_QUERY, SE_PRIVILEGE_ENABLED = 0x20, 0x8, 0x2

ID_STATUS, ID_OPEN, ID_RELOAD, ID_STARTUP, ID_QUIT = 1000, 1001, 1002, 1003, 1004


_log_lock = threading.Lock()


def _rotate_log():
    try:
        if os.path.getsize(LOG_PATH) > 512 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
    except OSError:
        pass


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n"
    with _log_lock:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass


def message_box(text, title=APP_NAME, flags=MB_ICONERROR):
    user32.MessageBoxW(None, text, title, flags | MB_OK | MB_SETFOREGROUND | MB_TOPMOST)


def ensure_config_file():
    """First run: copy devices.example.json -> devices.json."""
    if os.path.exists(CONFIG_PATH):
        return
    if not os.path.exists(EXAMPLE_PATH):
        with open(EXAMPLE_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
            f.write("\n")
    shutil.copyfile(EXAMPLE_PATH, CONFIG_PATH)
    log("Created devices.json from devices.example.json")


def _clean_action(raw, target, where, warnings):
    """Return (ACTION, target) or (None, None) for a single on/off slot."""
    if raw in (None, ""):
        return None, None
    name = raw.strip().upper() if isinstance(raw, str) else None
    if name in ACTION_ALIASES:
        if name == "SAVE_CLIP" and target in (None, ""):
            target = DEFAULT_CLIP_HOTKEY
        name = ACTION_ALIASES[name]
    if name not in ACTIONS:
        warnings.append(f"{where}: unknown action {raw!r} (allowed: {', '.join(ACTIONS)})")
        return None, None
    action = name
    if action not in ACTIONS_NEEDING_TARGET:
        return action, None
    if action == "SET_VOLUME":
        # Accept 40 or "40"; bools are ints in Python, so reject them explicitly.
        if isinstance(target, str) and target.strip().isdigit():
            target = int(target.strip())
        if isinstance(target, bool) or not isinstance(target, int) or not 0 <= target <= 100:
            warnings.append(f"{where}: SET_VOLUME target must be a whole number from 0 to 100")
            return None, None
        return action, target
    if action == "HOTKEY":
        try:
            parse_hotkey(target)
        except ValueError as e:
            warnings.append(f"{where}: {e}")
            return None, None
        return action, target.strip().lower()
    if not isinstance(target, str) or not target.strip():
        warnings.append(f"{where}: {action} needs a target")
        return None, None
    target = target.strip()
    if action == "KILL":
        bad = any(c in target for c in '\\/:"*?<>|') or not target.lower().endswith(".exe")
        if bad:
            warnings.append(f"{where}: KILL target must be a plain process name like 'Spotify.exe'")
            return None, None
    return action, target


def load_config():
    """Parse devices.json. Returns (devices, warnings). Raises on unreadable JSON."""
    with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    items = data.get("devices") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError('devices.json must contain a "devices" list')

    devices, warnings, seen, used_ports = [], [], set(), set()
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            warnings.append(f"device #{i + 1}: not an object, skipped")
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            warnings.append(f"device #{i + 1}: missing \"name\", skipped")
            continue
        name = name.strip()
        if name.lower() in seen:
            warnings.append(f"'{name}': duplicate name - Alexa may confuse them")
        seen.add(name.lower())

        port = item.get("port")
        if port is not None:
            if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
                warnings.append(f"'{name}': port {port!r} is not a number from 1024 to 65535 - auto-assigning")
                port = None
            elif port in used_ports:
                warnings.append(f"'{name}': port {port} is already used by another device - auto-assigning")
                port = None
            else:
                used_ports.add(port)

        on_a, on_t = _clean_action(item.get("on_action"), item.get("on_target"), f"'{name}' on", warnings)
        off_a, off_t = _clean_action(item.get("off_action"), item.get("off_target"), f"'{name}' off", warnings)
        devices.append({"name": name, "port": port, "on_action": on_a, "on_target": on_t,
                        "off_action": off_a, "off_target": off_t})

    # Devices without a (valid) port get the next free one counting up from BASE_PORT.
    next_port = BASE_PORT
    for d in devices:
        if d["port"] is None:
            while next_port in used_ports:
                next_port += 1
            d["port"] = next_port
            used_ports.add(next_port)
        if not BASE_PORT <= d["port"] <= FIREWALL_PORT_MAX:
            warnings.append(f"'{d['name']}': port {d['port']} is outside {BASE_PORT}-{FIREWALL_PORT_MAX}, "
                            "which Setup.bat opens in the firewall - the Echo may not reach it")
    return devices, warnings


_input_lock = threading.RLock()  # keep key sequences from two commands from interleaving


def _send_events(events, all_extended=False):
    """Inject [(vk, is_key_up), ...] in one atomic SendInput call.

    Every event carries the key's real scan code (MapVirtualKeyW) next to wVk, which makes
    injected keys look like a physical keyboard's; some players and games need that.
    """
    if not events:
        return
    inputs = (INPUT * len(events))()
    for inp, (vk, up) in zip(inputs, events):
        scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) or MEDIA_SCAN_CODES.get(vk, 0)
        flags = KEYEVENTF_EXTENDEDKEY if (all_extended or vk in HOTKEY_EXTENDED) else 0
        if up:
            flags |= KEYEVENTF_KEYUP
        inp.type = INPUT_KEYBOARD
        inp.u.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    with _input_lock:
        sent = user32.SendInput(len(events), inputs, ctypes.sizeof(INPUT))
    if sent != len(events):
        # Usually UIPI: the window in front runs as administrator and EchoJarvis does not.
        raise OSError(f"SendInput delivered {sent}/{len(events)} events (error {ctypes.get_last_error()}) "
                      "- is an Administrator window in focus?")


def _press_key(vk, count=1):
    """Press (down + up) an extended media/volume key `count` times in one SendInput call."""
    _send_events([(vk, up) for _ in range(max(count, 0)) for up in (False, True)], all_extended=True)


def parse_hotkey(combo):
    """'win+alt+g' -> ([VK_LWIN, VK_MENU], ord('G')). Raises ValueError with a readable message."""
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError('HOTKEY needs a target such as "alt+q"')
    parts = [p.strip() for p in combo.strip().lower().split("+")]
    if not all(parts):
        raise ValueError(f'HOTKEY {combo!r} has an empty part - write it like "ctrl+shift+m"')
    *mods, key = parts
    mod_vks = []
    for m in mods:
        if m not in HOTKEY_MODIFIERS:
            raise ValueError(f"HOTKEY {combo!r}: unknown modifier {m!r} (use ctrl, alt, shift, win)")
        if HOTKEY_MODIFIERS[m] in mod_vks:
            raise ValueError(f"HOTKEY {combo!r}: modifier {m!r} is repeated")
        mod_vks.append(HOTKEY_MODIFIERS[m])
    if key not in HOTKEY_KEYS:
        raise ValueError(f"HOTKEY {combo!r}: unknown key {key!r} (the last part must be a-z, 0-9 or f1-f12)")
    return mod_vks, HOTKEY_KEYS[key]


def _press_hotkey(combo):
    # Low-level keyboard hooks (NVIDIA Instant Replay, game overlays) can miss a combo sent as
    # one burst, so hold the modifiers briefly around the main key.
    mods, key = parse_hotkey(combo)
    with _input_lock:
        _send_events([(m, False) for m in mods])
        try:
            if mods:
                time.sleep(HOTKEY_STEP_DELAY)
            _send_events([(key, False), (key, True)])
            if mods:
                time.sleep(HOTKEY_STEP_DELAY)
        finally:
            _send_events([(m, True) for m in reversed(mods)])  # never leave Alt etc. stuck down


def _hr(hr, what):
    if hr < 0:
        raise OSError(f"{what} failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})")


def _guid(text):
    g = GUID()
    _hr(ole32.CLSIDFromString(text, ctypes.byref(g)), "CLSIDFromString")
    return g


def _com_call(obj, index, restype, argtypes, *args):
    """Call vtable slot `index` on a COM interface pointer."""
    addr = obj.value if isinstance(obj, ctypes.c_void_p) else obj
    vtbl = ctypes.cast(ctypes.c_void_p(addr), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])(addr, *args)


class EndpointVolume:
    """Master volume of the default playback device, as a context manager."""

    # IAudioEndpointVolume vtable slots
    _SET_SCALAR, _GET_SCALAR, _SET_MUTE, _GET_MUTE = 7, 9, 14, 15

    def __enter__(self):
        # COM is per thread and actions run on short-lived worker threads.
        self._refs = []
        hr = ole32.CoInitialize(None)
        self._uninit = hr >= 0  # S_OK and S_FALSE both need a matching CoUninitialize
        if hr < 0 and hr != RPC_E_CHANGED_MODE:
            _hr(hr, "CoInitialize")
        try:
            enum = ctypes.c_void_p()
            _hr(ole32.CoCreateInstance(ctypes.byref(_guid(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                                       ctypes.byref(_guid(IID_IMMDeviceEnumerator)), ctypes.byref(enum)),
                "CoCreateInstance(MMDeviceEnumerator)")
            self._refs.append(enum)
            device = ctypes.c_void_p()  # IMMDeviceEnumerator::GetDefaultAudioEndpoint = slot 4
            _hr(_com_call(enum, 4, ctypes.c_long, (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
                          eRender, eConsole, ctypes.byref(device)), "GetDefaultAudioEndpoint")
            self._refs.append(device)
            volume = ctypes.c_void_p()  # IMMDevice::Activate = slot 3
            _hr(_com_call(device, 3, ctypes.c_long,
                          (ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                          ctypes.byref(_guid(IID_IAudioEndpointVolume)), CLSCTX_ALL, None, ctypes.byref(volume)),
                "IMMDevice::Activate(IAudioEndpointVolume)")
            self._refs.append(volume)
            self.ptr = volume
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *exc):
        for ref in reversed(self._refs):
            if ref.value:
                _com_call(ref, 2, ctypes.c_ulong, ())  # IUnknown::Release
        self._refs = []
        if self._uninit:
            ole32.CoUninitialize()
            self._uninit = False
        return False

    def set_scalar(self, level):
        _hr(_com_call(self.ptr, self._SET_SCALAR, ctypes.c_long, (ctypes.c_float, ctypes.c_void_p),
                      max(0.0, min(1.0, level)), None), "SetMasterVolumeLevelScalar")

    def get_scalar(self):
        level = ctypes.c_float()
        _hr(_com_call(self.ptr, self._GET_SCALAR, ctypes.c_long, (ctypes.POINTER(ctypes.c_float),),
                      ctypes.byref(level)), "GetMasterVolumeLevelScalar")
        return level.value

    def set_mute(self, mute):
        _hr(_com_call(self.ptr, self._SET_MUTE, ctypes.c_long, (wintypes.BOOL, ctypes.c_void_p),
                      bool(mute), None), "SetMute")

    def get_mute(self):
        muted = wintypes.BOOL()
        _hr(_com_call(self.ptr, self._GET_MUTE, ctypes.c_long, (ctypes.POINTER(wintypes.BOOL),),
                      ctypes.byref(muted)), "GetMute")
        return bool(muted.value)


def _set_volume(percent):
    """Set the master volume via Core Audio, or volume keys if COM fails."""
    try:
        with EndpointVolume() as ep:
            ep.set_scalar(percent / 100.0)
            if percent > 0 and ep.get_mute():
                ep.set_mute(False)  # like dragging the Windows slider: picking a volume unmutes
        return "Core Audio"
    except Exception as e:  # noqa: BLE001
        log(f"Core Audio error: {e!r} - falling back to volume keys")
    with _input_lock:  # re-entrant: the down + up sequence runs as one uninterrupted unit
        _press_key(VK_VOLUME_DOWN, FALLBACK_VOLUME_DOWN_PRESSES)
        _press_key(VK_VOLUME_UP, round(percent / VOLUME_KEY_STEP_PERCENT))
    return "volume keys"


def _enable_shutdown_privilege():
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(),
                                     TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(token)):
        return
    try:
        tp = TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        if advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(tp.Privileges[0].Luid)):
            tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
            advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None)
    finally:
        kernel32.CloseHandle(token)


def _suspend():
    try:
        _enable_shutdown_privilege()
        if not powrprof.SetSuspendState(0, 0, 0):
            log(f"SetSuspendState failed (error {ctypes.get_last_error()})")
    except Exception as e:  # noqa: BLE001
        log(f"Sleep failed: {e!r}")


def run_action(device_name, action, target):
    try:
        if action == "MEDIA_PLAY_PAUSE":
            _press_key(VK_MEDIA_PLAY_PAUSE)
        elif action == "MEDIA_NEXT":
            _press_key(VK_MEDIA_NEXT_TRACK)
        elif action == "MEDIA_PREV":
            _press_key(VK_MEDIA_PREV_TRACK)
        elif action == "VOLUME_MUTE":
            _press_key(VK_VOLUME_MUTE)
        elif action == "SET_VOLUME":
            method = _set_volume(target)
            log(f"'{device_name}': ran SET_VOLUME -> {target}% via {method}")
            return
        elif action == "LOCK":
            user32.LockWorkStation()
        elif action == "HOTKEY":
            _press_hotkey(target)
        elif action == "SHUTDOWN_TIMED":
            subprocess.Popen(["shutdown", "/s", "/t", str(SHUTDOWN_DELAY_SECONDS)],
                             creationflags=subprocess.CREATE_NO_WINDOW,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif action == "SHUTDOWN_ABORT":
            subprocess.Popen(["shutdown", "/a"],
                             creationflags=subprocess.CREATE_NO_WINDOW,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif action == "OPEN":
            os.startfile(target)
        elif action == "KILL":
            subprocess.Popen(["taskkill", "/IM", target, "/F"],
                             creationflags=subprocess.CREATE_NO_WINDOW,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif action == "SLEEP":
            # The HTTP 200 has already gone out; give it time to reach the Echo.
            t = threading.Timer(SLEEP_DELAY_SECONDS, _suspend)
            t.daemon = True
            t.start()
        else:
            return
        log(f"'{device_name}': ran {action}" + (f" -> {target}" if target is not None else ""))
    except Exception as e:  # noqa: BLE001
        log(f"'{device_name}': {action} failed: {e!r}")


def is_local_client(host):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback


def local_ip_for(peer_ip):
    """Local IP that routes to peer_ip (UDP connect, nothing is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer_ip, SSDP_PORT))
        return s.getsockname()[0]
    except OSError:
        return primary_lan_ip()
    finally:
        s.close()


def primary_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((SSDP_GROUP, SSDP_PORT))  # routing lookup only
        ip = s.getsockname()[0]
        return ip if ip != "0.0.0.0" else "127.0.0.1"
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def local_ipv4_addresses():
    ips = {primary_lan_ip()}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return [ip for ip in ips if is_local_client(ip) and not ip.startswith("127.")]


def xml_escape(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;").replace("'", "&apos;"))


def udn(index):
    return f"uuid:Socket-1_0-echojarvis-{index}"


def setup_xml(index, name):
    return f"""<?xml version="1.0"?>
<root xmlns="urn:Belkin:device-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <device>
    <deviceType>urn:Belkin:device:controllee:1</deviceType>
    <friendlyName>{xml_escape(name)}</friendlyName>
    <manufacturer>Belkin International Inc.</manufacturer>
    <modelName>Socket</modelName>
    <modelNumber>3.1415</modelNumber>
    <modelDescription>Belkin Plugin Socket 1.0</modelDescription>
    <UDN>{udn(index)}</UDN>
    <serialNumber>ECHOJARVIS{index:04d}</serialNumber>
    <binaryState>0</binaryState>
    <serviceList>
      <service>
        <serviceType>urn:Belkin:service:basicevent:1</serviceType>
        <serviceId>urn:Belkin:serviceId:basicevent1</serviceId>
        <controlURL>/upnp/control/basicevent1</controlURL>
        <eventSubURL>/upnp/event/basicevent1</eventSubURL>
        <SCPDURL>/eventservice.xml</SCPDURL>
      </service>
    </serviceList>
  </device>
</root>
"""


EVENTSERVICE_XML = """<?xml version="1.0"?>
<scpd xmlns="urn:Belkin:service-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <actionList>
    <action>
      <name>SetBinaryState</name>
      <argumentList><argument><retval/><name>BinaryState</name>
        <relatedStateVariable>BinaryState</relatedStateVariable><direction>in</direction></argument></argumentList>
    </action>
    <action>
      <name>GetBinaryState</name>
      <argumentList><argument><retval/><name>BinaryState</name>
        <relatedStateVariable>BinaryState</relatedStateVariable><direction>out</direction></argument></argumentList>
    </action>
  </actionList>
  <serviceStateTable>
    <stateVariable sendEvents="yes"><name>BinaryState</name><dataType>Boolean</dataType><defaultValue>0</defaultValue></stateVariable>
  </serviceStateTable>
</scpd>
"""


def soap_response(action, state):
    """SOAP reply in the same shape a real WeMo sends (no XML prolog)."""
    return (
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>\r\n'
        f'<u:{action}Response xmlns:u="urn:Belkin:service:basicevent:1">\r\n'
        f"<BinaryState>{state}</BinaryState>\r\n"
        f"</u:{action}Response>\r\n"
        "</s:Body> </s:Envelope>\r\n"
    )


def http_date():
    return time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())


REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 413: "Payload Too Large"}


def http_response(status, body=b"", content_type="text/plain; charset=utf-8"):
    if isinstance(body, str):
        body = body.encode("utf-8")
    head = (
        f"HTTP/1.1 {status} {REASONS.get(status, 'OK')}\r\n"
        f"CONTENT-TYPE: {content_type}\r\n"
        f"CONTENT-LENGTH: {len(body)}\r\n"
        f"DATE: {http_date()}\r\n"
        "EXT:\r\n"
        "SERVER: Unspecified, UPnP/1.0, Unspecified\r\n"
        "X-User-Agent: redsonic\r\n"
        "CONNECTION: close\r\n\r\n"
    )
    return head.encode("ascii") + body


def extract_tag(text, tag):
    start = text.find(f"<{tag}>")
    if start < 0:
        return None
    start += len(tag) + 2
    end = text.find("<", start)
    return text[start:end].strip() if end >= 0 else None


class EchoJarvis:
    def __init__(self):
        self.devices = []  # replaced atomically on reload; readers take a snapshot
        self.loop = None
        self.servers = {}  # port -> asyncio.Server (touched only on the network loop)
        self._last_cmd = {}  # port -> (last BinaryState run, monotonic time)
        self._state = {}  # port -> (last requested BinaryState, monotonic expiry)
        self._ssdp_inflight = set()  # IPs with a reply burst in progress
        self._ssdp_last_burst = {}   # IP -> monotonic time its last burst finished
        self._ssdp_tasks = set()
        self._seen_searchers = {}

    def reload(self):
        devices, warnings = load_config()
        self.devices = devices
        log(f"Loaded {len(devices)} device(s): " + ", ".join(d["name"] for d in devices))
        for w in warnings:
            log("config warning: " + w)
        return devices, warnings

    def current_state(self, port):
        """Last state Alexa set on this plug if within STATE_ECHO_SECONDS, else 0."""
        state, expires = self._state.get(port, (0, 0.0))
        if time.monotonic() >= expires:
            self._state.pop(port, None)
            return 0
        return state

    def handle_msearch(self, data, addr, transport):
        host = addr[0]
        if not is_local_client(host):
            return
        try:
            text = data.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return
        if not text.upper().startswith("M-SEARCH"):
            return
        headers = {}
        for line in text.split("\r\n")[1:]:
            key, sep, value = line.partition(":")
            if sep:
                headers[key.strip().upper()] = value.strip()
        if "ssdp:discover" not in headers.get("MAN", "").lower():
            return
        st = headers.get("ST", "").strip().strip('"')
        st_l = st.lower()
        if not (st_l in ("ssdp:all", "upnp:rootdevice") or st_l.startswith("urn:belkin:device:")):
            return

        devices = self.devices
        if not devices:
            return
        # The Echo sends several M-SEARCHes per scan from different source ports,
        # so answer each IP once per burst plus SSDP_DEDUPE_SECONDS.
        if host in self._ssdp_inflight:
            return
        if time.monotonic() - self._ssdp_last_burst.get(host, -1e9) < SSDP_DEDUPE_SECONDS:
            return
        self._ssdp_inflight.add(host)
        reply_st = "urn:Belkin:device:**" if st_l == "ssdp:all" else st
        task = asyncio.get_running_loop().create_task(
            self._send_ssdp_replies(devices, addr, transport, reply_st, st))
        self._ssdp_tasks.add(task)  # keep a strong reference until it finishes
        task.add_done_callback(self._ssdp_tasks.discard)

    async def _send_ssdp_replies(self, devices, addr, transport, reply_st, st):
        # Shuffled so any reply the Echo drops is a different device each scan.
        host = addr[0]
        lan_ip = local_ip_for(host)
        order = list(enumerate(devices))  # keep each device's index: it is part of its USN/UDN
        random.shuffle(order)
        try:
            for n, (index, device) in enumerate(order):
                if n:
                    await asyncio.sleep(SSDP_REPLY_GAP)
                packet = (
                    "HTTP/1.1 200 OK\r\n"
                    "CACHE-CONTROL: max-age=86400\r\n"
                    f"DATE: {http_date()}\r\n"
                    "EXT:\r\n"
                    f"LOCATION: http://{lan_ip}:{device['port']}/setup.xml\r\n"
                    'OPT: "http://schemas.upnp.org/upnp/1/0/"; ns=01\r\n'
                    f"01-NLS: echojarvis-{index}\r\n"
                    "SERVER: Unspecified, UPnP/1.0, Unspecified\r\n"
                    f"ST: {reply_st}\r\n"
                    f"USN: {udn(index)}::urn:Belkin:device:controllee:1\r\n"
                    "X-User-Agent: redsonic\r\n\r\n"
                )
                if transport.is_closing():
                    return
                try:
                    transport.sendto(packet.encode("ascii"), addr)
                except OSError as e:
                    log(f"SSDP reply to {host} failed: {e!r}")
                    return
        finally:
            self._ssdp_last_burst[host] = time.monotonic()
            self._ssdp_inflight.discard(host)

        now = time.monotonic()
        if now - self._seen_searchers.get(host, -1e9) > 300:
            log(f"Discovery request from {host} (ST={st}); answered with {len(devices)} device(s) at {lan_ip}")
        self._seen_searchers[host] = now

    async def handle_http(self, reader, writer, port):
        peer = writer.get_extra_info("peername") or ("", 0)
        host = peer[0]
        try:
            if not is_local_client(host):
                log(f"Rejected non-local HTTP client {host}")
                writer.write(http_response(403, "Forbidden"))
                await writer.drain()
                return

            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HTTP_TIMEOUT)
            lines = head.decode("iso-8859-1").split("\r\n")
            parts = lines[0].split()
            if len(parts) < 2:
                writer.write(http_response(400, "Bad Request"))
                await writer.drain()
                return
            method, target = parts[0].upper(), parts[1]
            headers = {}
            for line in lines[1:]:
                key, sep, value = line.partition(":")
                if sep:
                    headers[key.strip().upper()] = value.strip()

            body = b""
            try:
                length = int(headers.get("CONTENT-LENGTH", "0") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY_BYTES:
                writer.write(http_response(413, "Payload Too Large"))
                await writer.drain()
                return
            if length:
                body = await asyncio.wait_for(reader.readexactly(length), HTTP_TIMEOUT)

            response, after = self.route(port, method, target, headers, body.decode("utf-8", "replace"), host)
            writer.write(response)
            await writer.drain()
            if after:  # run the action only after the Echo has its 200 OK
                threading.Thread(target=run_action, args=after, daemon=True).start()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, OSError):
            pass
        except Exception as e:  # noqa: BLE001
            log(f"HTTP handler error from {host}: {e!r}")
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    def route(self, port, method, target, headers, body, host):
        """Return (response_bytes, action_args_or_None). The listening port picks the device."""
        index, device = next(((i, d) for i, d in enumerate(self.devices) if d["port"] == port), (None, None))
        if device is None:  # device removed by a reload that is still closing this listener
            return http_response(404, "Not Found"), None
        rest = "/".join(s for s in target.split("?", 1)[0].split("/") if s)

        if rest == "setup.xml":
            if method != "GET":
                return http_response(405, "Method Not Allowed"), None
            return http_response(200, setup_xml(index, device["name"]), 'text/xml; charset="utf-8"'), None

        if rest == "eventservice.xml":
            return http_response(200, EVENTSERVICE_XML, 'text/xml; charset="utf-8"'), None

        if rest == "upnp/control/basicevent1":
            if method != "POST":
                return http_response(405, "Method Not Allowed"), None
            soap_action = headers.get("SOAPACTION", "")
            xml = 'text/xml; charset="utf-8"'
            # Prefer the SOAPACTION header; fall back to the body.
            if "SetBinaryState" in soap_action:
                op = "Set"
            elif "GetBinaryState" in soap_action:
                op = "Get"
            elif "SetBinaryState" in body:
                op = "Set"
            elif "GetBinaryState" in body:
                op = "Get"
            else:
                return http_response(400, "Bad Request"), None

            if op == "Get":
                # Matches Alexa's verification poll, then drops back to "off" so the
                # next "turn on" or Routine still fires.
                return http_response(200, soap_response("GetBinaryState", self.current_state(port)), xml), None

            raw = extract_tag(body, "BinaryState")
            if raw not in ("0", "1"):
                return http_response(400, "Bad Request"), None
            state = int(raw)
            # 1 runs on_action and 0 runs off_action, whatever the cached state says.
            # The cache only answers GetBinaryState, so Shutdown can always be cancelled.
            self._state[port] = (state, time.monotonic() + STATE_ECHO_SECONDS)
            resp = http_response(200, soap_response("SetBinaryState", raw), xml)

            # Except Echo retries (the same state again right away): running a toggle like
            # play/pause twice would undo it.
            now = time.monotonic()
            last_state, last_time = self._last_cmd.get(port, (None, -1e9))
            if state == last_state and now - last_time < DEBOUNCE_SECONDS:
                log(f"{host} -> '{device['name']}' repeated within {DEBOUNCE_SECONDS:g}s, ignored")
                return resp, None
            self._last_cmd[port] = (state, now)

            action = device["on_action"] if state else device["off_action"]
            target_ = device["on_target"] if state else device["off_target"]
            log(f"{host} -> '{device['name']}' (port {port}) {'ON' if state else 'OFF'}"
                + ("" if action else " (no action configured)"))
            return resp, ((device["name"], action, target_) if action else None)

        return http_response(404, "Not Found"), None

    async def _serve(self, port, sock=None):
        async def handler(reader, writer):
            await self.handle_http(reader, writer, port)

        if sock is None:
            sock = open_http_socket(port)
        self.servers[port] = await asyncio.start_server(handler, sock=sock, limit=MAX_HEADER_BYTES)

    async def sync_listeners(self, devices):
        """Open listeners for new device ports, close ones no longer used. Returns [(port, error)]."""
        wanted = {d["port"] for d in devices}
        for port in [p for p in self.servers if p not in wanted]:
            self.servers.pop(port).close()
            log(f"Closed listener on tcp/{port}")
        failures = []
        for port in sorted(wanted - set(self.servers)):
            try:
                await self._serve(port)
                log(f"Opened listener on tcp/{port}")
            except OSError as e:
                failures.append((port, e))
                log(f"Cannot open tcp/{port}: {e!r}")
        return failures

    def sync_listeners_blocking(self, devices, timeout=5):
        if self.loop is None or self.loop.is_closed():
            return [(d["port"], "network thread not running") for d in devices]
        future = asyncio.run_coroutine_threadsafe(self.sync_listeners(devices), self.loop)
        return future.result(timeout)

    def start_network(self, http_socks, ssdp_sock):
        """http_socks maps port -> listening socket, already bound by main()."""
        ready = threading.Event()

        def runner():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop
            app = self

            class SSDP(asyncio.DatagramProtocol):
                def connection_made(self, transport):
                    self.transport = transport

                def datagram_received(self, data, addr):
                    app.handle_msearch(data, addr, self.transport)

                def error_received(self, exc):
                    pass  # e.g. ICMP port unreachable on Windows; harmless

            handles = {}

            async def setup():
                handles["udp"], _ = await loop.create_datagram_endpoint(SSDP, sock=ssdp_sock)
                for port, sock in http_socks.items():
                    await self._serve(port, sock)

            async def teardown():
                for server in self.servers.values():
                    server.close()
                self.servers.clear()
                if "udp" in handles:
                    handles["udp"].close()
                tasks = [t for t in asyncio.all_tasks(loop) if t is not asyncio.current_task()]
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            try:
                loop.run_until_complete(setup())
                ready.set()
                loop.run_forever()
                loop.run_until_complete(teardown())
            except Exception as e:  # noqa: BLE001
                log(f"Network thread error: {e!r}")
            finally:
                ready.set()
                try:
                    loop.close()
                except Exception:  # noqa: BLE001
                    pass

        self._net_thread = threading.Thread(target=runner, name="echojarvis-net", daemon=True)
        self._net_thread.start()
        ready.wait(10)

    def stop_network(self):
        if self.loop is not None and not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except RuntimeError:
                pass
        thread = getattr(self, "_net_thread", None)
        if thread is not None and thread is not threading.current_thread():
            thread.join(3)


def open_http_socket(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("0.0.0.0", port))
        s.listen(64)
        s.setblocking(False)
        return s
    except OSError:
        s.close()
        raise


def open_ssdp_socket():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", SSDP_PORT))
        group = socket.inet_aton(SSDP_GROUP)
        joined = 0
        for ip in local_ipv4_addresses():  # join on every LAN adapter (Wi-Fi + Ethernet)
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group + socket.inet_aton(ip))
                joined += 1
            except OSError:
                pass
        if not joined:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group + socket.inet_aton("0.0.0.0"))
        s.setblocking(False)
        return s
    except OSError:
        s.close()
        raise


ICON_SIZES = (16, 32, 48, 64, 256)
_CYAN = (0.10, 0.88, 1.00)
_VIOLET = (0.62, 0.32, 1.00)


def _smoothstep(e0, e1, x):
    t = (x - e0) / (e1 - e0)
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    return t * t * (3.0 - 2.0 * t)


def _chrome(nx, ny, nz):
    """Mirror shading for a surface normal (y down): bright sky, dark violet floor, key light."""
    rx, ry, rz = 2 * nz * nx, 2 * nz * ny, 2 * nz * nz - 1
    up = -ry
    if up > 0.0:  # sky: bright, slightly cool, brightest straight up
        k = 0.78 + 0.22 * min(1.0, up * 1.6)
        col = [k * 0.93, k * 0.97, k * 1.0]
    else:  # floor: dark with a violet bounce that fades in away from the horizon
        k = 0.10 + 0.16 * math.exp(up * 6.0)
        col = [k * 0.95, k * 0.85, k * 1.25]
    horizon = math.exp(-(up * 18.0) ** 2)  # thin bright band at the horizon line
    col = [c + 0.35 * horizon for c in col]
    lx, ly, lz = -0.45, -0.55, 0.70  # key light, upper left
    spec = max(0.0, rx * lx + ry * ly + rz * lz) ** 48
    return [c + 0.9 * spec for c in col]


def _icon_sample(x, y, size):
    """Premultiplied RGBA of one sample; x, y in [-1, 1] with y pointing down."""
    r = math.hypot(x, y)
    if r >= 1.0:
        return 0.0, 0.0, 0.0, 0.0
    th = math.atan2(y, x)
    small = size < 32
    px = 2.0 / size  # one output pixel in badge units

    # Obsidian base: near-black glass, a little lighter towards the top.
    k = 0.030 + 0.045 * (1.0 - r) + 0.025 * max(0.0, -y)
    col = [k * 0.80, k * 0.92, k * 1.30]

    # Swirling liquid-chrome strands (three spiral arms clipped to a ring band).
    if not small:
        phase = 3.0 * th + 9.0 * r
        d = (phase + math.pi) % (2 * math.pi) - math.pi  # signed distance to the strand centre
        window = _smoothstep(0.50, 0.58, r) * (1.0 - _smoothstep(0.78, 0.86, r))
        # Liquid taper: strands swell in the middle of the band and thin out at both ends.
        mid = math.sin(math.pi * min(1.0, max(0.0, (r - 0.50) / 0.36)))
        hw = 0.30 + 0.75 * mid
        if window > 0.0 and hw < d < hw + 0.9:  # soft contact shadow trailing each strand
            sh = 0.55 * window * (1.0 - (d - hw) / 0.9)
            col = [c * (1.0 - sh) for c in col]
        if abs(d) < hw:
            if window > 0.0:
                s = d / hw
                rr = max(r, 1e-6)  # direction across the strand = normalised gradient of phase
                gx = -3.0 * math.sin(th) / rr + 9.0 * math.cos(th)
                gy = 3.0 * math.cos(th) / rr + 9.0 * math.sin(th)
                gl = math.hypot(gx, gy) or 1.0
                nz = math.sqrt(max(0.0, 1.0 - s * s))
                metal = _chrome(gx / gl * s, gy / gl * s, nz)
                cover = window * (1.0 - _smoothstep(0.80, 1.0, abs(s)))
                col = [c * (1 - cover) + m * cover for c, m in zip(col, metal)]

    # Core ring: cyan sweeping into violet, with a soft halo and a hot white centre line.
    r0 = 0.42 if small else 0.36
    rhw = max(0.11 if small else 0.045, 1.2 * px)
    t = 0.5 + 0.5 * math.sin(th + 0.6)
    ring_col = [c0 * (1 - t) + c1 * t for c0, c1 in zip(_CYAN, _VIOLET)]
    dist = abs(r - r0)
    band = 1.0 - _smoothstep(rhw * 0.75, rhw, dist)
    halo = math.exp(-(dist / (0.30 if small else 0.13)) ** 2) * (0.30 if small else 0.55)
    hot = math.exp(-(dist / (rhw * 0.45)) ** 2) * 0.45
    col = [c * (1 - band) + rc * band + rc * halo + hot * band for c, rc in zip(col, ring_col)]
    if r < r0:  # faint reactor glow in the centre
        g = math.exp(-(r / 0.20) ** 2) * (0.18 if small else 0.22)
        col = [c + g * cc for c, cc in zip(col, _CYAN)]

    # Chrome rim: a bevelled torus around the badge.
    rim_in, rim_out = (0.76, 0.97) if small else (0.86, 0.975)
    if r > rim_in:
        tt = (r - rim_in) / (rim_out - rim_in)
        if tt <= 1.0:
            s = (tt - 0.5) * 1.8
            nz = math.sqrt(max(0.0, 1.0 - s * s))
            metal = _chrome(math.cos(th) * s, math.sin(th) * s, nz)
            edge = _smoothstep(0.0, 0.12, tt) * (1.0 - _smoothstep(0.88, 1.0, tt))
            col = [c * (1 - edge) + m * edge for c, m in zip(col, metal)]
        else:  # dark outer lip so the badge separates from light and dark taskbars
            col = [0.02, 0.02, 0.03]

    # Gloss: a soft reflection over the upper half.
    gloss = (x / 0.78) ** 2 + ((y + 0.48) / 0.42) ** 2
    if gloss < 1.0:
        col = [c + 0.07 * (1.0 - gloss) for c in col]

    alpha = 1.0 - _smoothstep(1.0 - px * 0.5, 1.0, r)  # anti-aliased outer edge
    return col[0] * alpha, col[1] * alpha, col[2] * alpha, alpha


def render_icon_rgba(size):
    """Render one icon size as raw RGBA bytes, supersampled (4x4, or 3x3 at 256 for speed)."""
    ss = 3 if size >= 128 else 4
    offs = [(i + 0.5) / ss for i in range(ss)]
    n = ss * ss
    out = bytearray(size * size * 4)
    for py in range(size):
        for px_ in range(size):
            ar = ag = ab = aa = 0.0
            for oy in offs:
                y = ((py + oy) / size) * 2.0 - 1.0
                for ox in offs:
                    sr, sg, sb, sa = _icon_sample(((px_ + ox) / size) * 2.0 - 1.0, y, size)
                    ar += sr; ag += sg; ab += sb; aa += sa  # noqa: E702
            i = (py * size + px_) * 4
            if aa > 0.0:
                out[i] = min(255, int(ar / aa * 255 + 0.5))
                out[i + 1] = min(255, int(ag / aa * 255 + 0.5))
                out[i + 2] = min(255, int(ab / aa * 255 + 0.5))
                out[i + 3] = min(255, int(aa / n * 255 + 0.5))
    return bytes(out)


def png_bytes(width, height, rgba):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    stride = width * 4
    raw = b"".join(b"\x00" + rgba[y * stride:(y + 1) * stride] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def ico_bytes(images):
    """images: [(size, png_bytes), ...] -> a PNG-in-ICO file (Windows Vista and later)."""
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for size, png in images:
        dim = 0 if size >= 256 else size  # 0 means 256 in an ICONDIRENTRY
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    return head + entries + data


def _write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def generate_icon_files():
    """Write echo_jarvis.ico (16/32/48/64/256) and logo.png (256) next to the script."""
    images = [(s, png_bytes(s, s, render_icon_rgba(s))) for s in ICON_SIZES]
    _write_atomic(LOGO_PATH, images[-1][1])
    _write_atomic(ICON_PATH, ico_bytes(images))
    log("Generated echo_jarvis.ico and logo.png")


def pythonw_path():
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(candidate):
            return candidate
    return exe


def startup_command():
    return f'"{pythonw_path()}" "{SCRIPT_PATH}"'


def startup_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
            return bool(value)
    except OSError:
        return False


def set_startup(enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass


class Tray:
    def __init__(self, app):
        self.app = app
        self.hwnd = None
        self.icon_added = False
        self._wndproc = WNDPROC(self._window_proc)  # keep a reference alive
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._owned_icon = None  # HICON from LoadImageW that we must DestroyIcon
        self._hicon = self._load_icon()

    def create(self):
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = "EchoJarvisTrayWindow"
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.hwnd = user32.CreateWindowExW(0, wc.lpszClassName, APP_NAME, 0, 0, 0, 0, 0,
                                           None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._add_icon()
        if not os.path.exists(ICON_PATH):
            # No .ico yet: use the stock icon and swap ours in once it's built.
            threading.Thread(target=self._generate_icon, name="echojarvis-icon", daemon=True).start()

    def _load_icon(self):
        """echo_jarvis.ico at the tray's size via LoadImageW; the stock icon if that fails."""
        if os.path.exists(ICON_PATH):
            cx = user32.GetSystemMetrics(SM_CXSMICON) or 16
            cy = user32.GetSystemMetrics(SM_CYSMICON) or 16
            hicon = user32.LoadImageW(None, ICON_PATH, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
            if hicon:
                self._owned_icon = hicon
                return hicon
            log(f"LoadImageW({ICON_PATH}) failed (error {ctypes.get_last_error()}) - using the stock icon")
        return user32.LoadIconW(None, IDI_APPLICATION)

    def _generate_icon(self):
        try:
            generate_icon_files()
            user32.PostMessageW(self.hwnd, WM_ICON_READY, 0, 0)
        except Exception as e:  # noqa: BLE001
            log(f"Icon generation failed: {e!r}")

    def _swap_in_icon(self):
        old = self._owned_icon
        self._hicon = self._load_icon()
        nid = self._nid()
        nid.uFlags = NIF_ICON
        nid.hIcon = self._hicon
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        if old and old != self._owned_icon:
            user32.DestroyIcon(old)

    def destroy_icon_handle(self):
        if self._owned_icon:
            user32.DestroyIcon(self._owned_icon)
            self._owned_icon = None

    def _nid(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def tooltip(self):
        n = len(self.app.devices)
        return f"{APP_NAME} - {n} device{'s' if n != 1 else ''} on {primary_lan_ip()}"[:127]

    def _add_icon(self):
        nid = self._nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = self.tooltip()
        self.icon_added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

    def refresh_tooltip(self):
        nid = self._nid()
        nid.uFlags = NIF_TIP
        nid.szTip = self.tooltip()
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def balloon(self, title, text, flags=NIIF_INFO):
        nid = self._nid()
        nid.uFlags = NIF_INFO
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        nid.dwInfoFlags = flags
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def remove_icon(self):
        if self.icon_added:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
            self.icon_added = False

    def show_menu(self):
        menu = user32.CreatePopupMenu()
        try:
            user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, ID_STATUS, self.tooltip())
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_OPEN, "Open devices.json")
            user32.AppendMenuW(menu, MF_STRING, ID_RELOAD, "Reload Config")
            user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if startup_enabled() else 0),
                               ID_STARTUP, "Start with Windows")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self.hwnd)  # so the menu closes when clicking elsewhere
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                        pt.x, pt.y, 0, self.hwnd, None)
            user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)
        if cmd:
            self.on_command(cmd)

    def on_command(self, cmd):
        try:
            if cmd == ID_OPEN:
                self.open_config()
            elif cmd == ID_RELOAD:
                self.reload()
            elif cmd == ID_STARTUP:
                new = not startup_enabled()
                set_startup(new)
                log(f"Start with Windows: {'on' if new else 'off'}")
                self.balloon(APP_NAME, "Will start with Windows." if new else "Will not start with Windows.")
            elif cmd == ID_QUIT:
                self.quit()
        except Exception as e:  # noqa: BLE001
            log(f"Menu command {cmd} failed: {e!r}")
            message_box(f"Something went wrong:\n\n{e}", flags=MB_ICONWARNING)

    def open_config(self):
        ensure_config_file()
        for verb in ("edit", "open"):
            try:
                os.startfile(CONFIG_PATH, verb)
                return
            except OSError:
                continue
        subprocess.Popen(["notepad.exe", CONFIG_PATH])

    def reload(self):
        try:
            devices, warnings = self.app.reload()
        except Exception as e:  # noqa: BLE001
            log(f"Reload failed: {e!r}")
            self.balloon("devices.json has a mistake",
                         f"{e}\nYour previous settings are still active.", NIIF_ERROR)
            return
        try:
            failures = self.app.sync_listeners_blocking(devices)
        except Exception as e:  # noqa: BLE001
            failures = [(d["port"], e) for d in devices]
            log(f"Listener sync failed: {e!r}")
        self.refresh_tooltip()
        if failures:
            ports = ", ".join(str(p) for p, _ in failures)
            self.balloon("Some ports are busy",
                         f"Could not listen on port(s) {ports}. Another program is using them - "
                         "pick different \"port\" numbers in devices.json and Reload.", NIIF_ERROR)
            return
        text = f"{len(devices)} device(s) loaded."
        if warnings:
            text += f" {len(warnings)} warning(s) - see echo_jarvis.log."
        text += " New devices? Say \"Alexa, discover devices\"."
        self.balloon("Config reloaded", text, NIIF_WARNING if warnings else NIIF_INFO)

    def quit(self):
        log("Quit from tray menu")
        self.remove_icon()
        self.app.stop_network()
        user32.DestroyWindow(self.hwnd)

    def _window_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                if lparam in (WM_RBUTTONUP, WM_LBUTTONUP, WM_CONTEXTMENU):
                    self.show_menu()
                return 0
            if msg == self._taskbar_created and msg:
                self._add_icon()  # Explorer restarted
                return 0
            if msg == WM_ICON_READY:
                self._swap_in_icon()
                return 0
            if msg == WM_CLOSE:
                self.quit()
                return 0
            if msg == WM_DESTROY:
                self.remove_icon()
                user32.PostQuitMessage(0)
                return 0
        except Exception as e:  # noqa: BLE001
            log(f"Window proc error: {e!r}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self):
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def main():
    _rotate_log()
    log(f"--- {APP_NAME} starting (Python {sys.version.split()[0]}) ---")
    try:
        user32.SetProcessDPIAware()  # crisp tray icon and dialogs on scaled (125%/150%) displays
    except Exception:  # noqa: BLE001
        pass

    mutex = kernel32.CreateMutexW(None, False, "Local\\EchoJarvisSingleInstance")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        message_box(f"{APP_NAME} is already running.\n\nLook for its icon in the system tray "
                    "(you may need to click the ^ arrow next to the clock).", flags=MB_ICONWARNING)
        return 0

    app = EchoJarvis()
    config_error = None
    try:
        ensure_config_file()
        _, warnings = app.reload()
        if warnings:
            config_error = ("Some devices in devices.json need attention",
                            f"{len(warnings)} warning(s) - see echo_jarvis.log.")
    except Exception as e:  # noqa: BLE001
        log(f"Config error: {e!r}")
        config_error = ("devices.json has a mistake",
                        f"{e}\nRight-click this icon > Open devices.json, fix it, then Reload Config.")

    # Bind every device port up front so a conflict is reported before anything starts.
    http_socks, busy = {}, []
    for device in app.devices:
        try:
            http_socks[device["port"]] = open_http_socket(device["port"])
        except OSError as e:
            busy.append((device, e))
            log(f"Cannot open TCP port {device['port']} for '{device['name']}': {e!r}")
    if busy:
        for s in http_socks.values():
            s.close()
        lines = "\n".join(f"    port {d['port']}  ({d['name']})" for d, _ in busy)
        message_box(
            f"{APP_NAME} cannot start: these TCP ports are already in use:\n\n{lines}\n\n"
            f"Another program is using them, or another copy of {APP_NAME} is still running "
            "(check the system tray).\n\nClose that program, or give these devices different "
            "\"port\" numbers in devices.json, then start "
            f"{APP_NAME} again.\n\nTechnical detail: {busy[0][1]}")
        return 1

    try:
        ssdp_sock = open_ssdp_socket()
    except OSError as e:
        for s in http_socks.values():
            s.close()
        log(f"Cannot open UDP port {SSDP_PORT}: {e!r}")
        message_box(f"{APP_NAME} cannot start: UDP port {SSDP_PORT} (device discovery) "
                    f"could not be opened.\n\nTechnical detail: {e}")
        return 1

    app.start_network(http_socks, ssdp_sock)
    ports = ", ".join(str(p) for p in sorted(http_socks)) or "none"
    log(f"Listening: SSDP udp/{SSDP_PORT}, HTTP tcp/{ports} on {', '.join(local_ipv4_addresses()) or '?'}")

    tray = Tray(app)
    tray.create()
    if config_error:
        tray.balloon(config_error[0], config_error[1], NIIF_ERROR)
    tray.run()

    tray.destroy_icon_handle()
    app.stop_network()
    kernel32.CloseHandle(mutex)
    log(f"--- {APP_NAME} stopped ---")
    return 0


if __name__ == "__main__":
    if "--make-icon" in sys.argv[1:]:
        generate_icon_files()
        print(f"Wrote {ICON_PATH} and {LOGO_PATH}")
        sys.exit(0)
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        log(f"Fatal error: {exc!r}")
        message_box(f"{APP_NAME} stopped because of an unexpected error:\n\n{exc}\n\n"
                    f"Details are in {LOG_PATH}")
        sys.exit(1)
