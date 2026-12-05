# CLAUDE.md — EchoJarvis

## Ground rules
- Work only inside this folder (`EchoJarvis`). Don't run `git init`, and don't read or touch sibling or parent folders.
- Target: Windows 11, Python 3.11+.
- Idle cost must stay at 0% CPU and roughly 15–20 MB RAM so games aren't affected. (Measured: 0% CPU, ~19–20 MB private memory, mostly the Python runtime.)

## Architecture

### 1. Standard library only
- Allowed: `asyncio`, `socket`, `json`, `ctypes`, `subprocess`, `threading`, `winreg`, `os`, `sys`, `shutil`, `ipaddress`, `time`, `random`, `math`, `struct`, `zlib`.
- No `pip` packages (`fauxmo`, `Flask`, `pystray`, `pycaw`, `comtypes`, `Pillow`, ...). COM goes through raw `ctypes` vtables.

### 2. WeMo emulation (`echo_jarvis.pyw`)
- The `asyncio` network loop runs on a daemon thread; the main thread runs the Win32 tray message pump.
- **One TCP port per device.** The 3rd Gen Echo ignores `controlURL` and always POSTs to `/upnp/control/basicevent1`, so devices can't share a port behind path prefixes (seen in the log as "Unroutable POST"). The port identifies the device. Never use port 80.
- **Ports:** each device in `devices.json` has an optional integer `"port"`. Missing ones get the lowest free port from `12340` up; invalid or duplicate ones are reassigned with a logged warning. Ports outside `12340-12399` (the firewall range) log a warning.
- **SSDP:** listen on `239.255.255.250:1900` (`SO_REUSEADDR`). For `M-SEARCH` with `ssdp:all`, `upnp:rootdevice` or `urn:Belkin:device:**`, send one unicast `HTTP/1.1 200 OK` per device, with `LOCATION http://<lan_ip>:<port>/setup.xml` and `USN uuid:Socket-1_0-echojarvis-<index>::urn:Belkin:device:controllee:1`.
  - Replies go out from an `asyncio` task, `0.04` s apart, in a fresh **shuffled** order each burst (each device keeps its index in its USN), so the Echo doesn't always drop the same devices.
  - Answer each source IP once: ignore its M-SEARCHes while its burst is running and for `3` s after.
- **HTTP:** one `asyncio` listener per device port, serving `/setup.xml` (Belkin `controllee:1`, `<friendlyName>`, `controlURL` `/upnp/control/basicevent1`) and SOAP `SetBinaryState` / `GetBinaryState` on `/upnp/control/basicevent1`.
- **SetBinaryState:**
  - `1` always runs `on_action`, `0` always runs `off_action`, regardless of cached state, so `Shutdown` can always be cancelled.
  - The only exception: a repeat of the last state set on that port within `1` s is an Echo retry and is ignored (logged). Running it twice would undo toggles like play/pause and mute.
  - The response echoes the exact `BinaryState` Alexa sent, with `Content-Type: text/xml; charset="utf-8"` and a correct `Content-Length`. Anything else makes Alexa say the device "seems to be malfunctioning".
- **GetBinaryState:** reports the last state set on that device for `5` s (so the Echo's verification poll matches), then `0`, so later ON commands and Routines still fire. This cache is used for nothing else.
- `Reload Config` reconciles listeners live: opens new ports, closes removed ones, and shows a tray notification naming any port that couldn't be opened.
- All device ports are bound before the network loop starts. If any are taken, show a `MessageBoxW` naming each port and its device, then exit.

### 3. Security
- Check every HTTP client with `ipaddress.ip_address()`; anything not `is_private` or `is_loopback` gets `403 Forbidden`.
- Never execute strings from HTTP payloads. Only the action types configured in `devices.json` can run.

### 4. Actions (`devices.json`)
- On first run, copy `devices.example.json` to `devices.json` if it doesn't exist.
- **Key injection (all key actions):** one Win32 `SendInput` call per step. Each `KEYBDINPUT` sets `wVk` and `wScan = MapVirtualKeyW(vk, 0)` (standard scan code if that returns 0). Media/volume keys set `KEYEVENTF_EXTENDEDKEY` (`0x0001`); key up adds `KEYEVENTF_KEYUP`. The `INPUT` union includes `MOUSEINPUT` so `sizeof(INPUT)` is 40 on x64. A re-entrant lock stops two commands' key sequences from interleaving.
- **`MEDIA_PLAY_PAUSE`:** `VK_MEDIA_PLAY_PAUSE` (`0xB3`).
- **`MEDIA_NEXT` / `MEDIA_PREV`:** `0xB0` / `0xB1`.
- **`VOLUME_MUTE`:** `0xAD`.
- **`SET_VOLUME`** (target `0-100`): Core Audio via raw `ctypes` COM, on the worker thread that runs the action:
  - `ole32.CoInitialize(None)` first, `CoUninitialize()` in the cleanup path (COM is per thread).
  - `CoCreateInstance` `MMDeviceEnumerator` (CLSID `{BCDE0395-E52F-467C-8E3D-C4579291692E}`, IID `{A95664D2-9614-4F35-A746-DE8DB63617E6}`), `GetDefaultAudioEndpoint(eRender=0, eConsole=0)`, `Activate` `IAudioEndpointVolume` (IID `{5CDF2C82-841E-4546-9722-0CF74078229A}`), `SetMasterVolumeLevelScalar(target / 100.0, NULL)`; unmute if `target > 0` and muted. Release every interface.
  - Log any Core Audio error explicitly. **Only then** fall back to `100` `VK_VOLUME_DOWN` (`0xAE`) presses followed by `target / 2` `VK_VOLUME_UP` (`0xAF`) presses. One press is 2% on Windows 11, so `target` presses would double the volume.
- **`LOCK`:** `user32.LockWorkStation()`.
- **`HOTKEY`** (string target): combos like `"alt+q"`, `"alt+f10"`, `"win+alt+g"`, `"ctrl+shift+m"`: zero or more modifiers (`ctrl`, `alt`, `shift`, `win`) then one key (`a-z`, `0-9`, `f1-f12`). Validated when the config loads.
  - Sequence: modifiers down in the order written, sleep `0.03` s, main key down + up, sleep `0.03` s, modifiers up in reverse order. Low-level hooks like NVIDIA's overlay miss combos sent as a single burst.
  - Modifiers are released in a `finally` so they can never stay stuck down.
  - `MapVirtualKeyW` scan codes; `KEYEVENTF_EXTENDEDKEY` only for the Windows key.
  - `"SAVE_CLIP"` is an old alias for `HOTKEY`, defaulting to `"alt+q"` without a target.
- **`OPEN`:** `os.startfile()` on a URL, URI scheme (`spotify:`) or `.exe` path.
- **`KILL`:** `subprocess.Popen(["taskkill", "/IM", target, "/F"], creationflags=subprocess.CREATE_NO_WINDOW)`.
- **`SHUTDOWN_TIMED`:** `subprocess.Popen(["shutdown", "/s", "/t", "60"], creationflags=subprocess.CREATE_NO_WINDOW)`.
- **`SHUTDOWN_ABORT`:** `subprocess.Popen(["shutdown", "/a"], creationflags=subprocess.CREATE_NO_WINDOW)`.
- **`SLEEP`:** reply `200 OK` first, then `powrprof.SetSuspendState(0, 0, 0)` on a `1.5` s `threading.Timer`, so Alexa doesn't report "not responding" and Wake-on-LAN stays armed.

### 5. Tray (`echo_jarvis.pyw`)
- Runs under `pythonw.exe` with no console. Calls `SetProcessDPIAware()`.
- Hidden window via `CreateWindowExW`, tray icon via `Shell_NotifyIconW`. Load `echo_jarvis.ico` with `LoadImageW(..., IMAGE_ICON, SM_CXSMICON, SM_CYSMICON, LR_LOADFROMFILE)`. If the file is missing, show the stock `LoadIconW(0, 32512)` icon, build the `.ico` on a background thread and swap it in with `NIM_MODIFY`. If `LoadImageW` fails, keep the stock icon. `DestroyIcon` on exit.
- Menu:
  - `Open devices.json` (default text editor)
  - `Reload Config` (live reload)
  - `Start with Windows` (checkbox; `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, no shortcut)
  - `Quit` (removes the tray icon and exits)

### 6. Icon and logo
- Pure-Python supersampled renderer (`math`, `struct`, `zlib`): dark obsidian badge, swirling tapered liquid-chrome arcs (environment-mapped mirror shading plus a key-light highlight), a bevelled chrome rim and a glowing cyan-to-violet core ring. Below 32 px the arcs are dropped and the ring and rim get thicker.
- Writes `logo.png` (256x256) and a PNG-in-ICO `echo_jarvis.ico` (16, 32, 48, 64, 256). `python echo_jarvis.pyw --make-icon` rebuilds both.

## Files
1. `echo_jarvis.pyw`: the whole app, icon generator included.
2. `devices.example.json`: 14 devices on ports `12340`-`12353`. The fallback list in `echo_jarvis.pyw` must match it exactly:
   - `"Media"` (`12340`, `MEDIA_PLAY_PAUSE` / `MEDIA_PLAY_PAUSE`)
   - `"Mute"` (`12341`, `VOLUME_MUTE` / `VOLUME_MUTE`)
   - `"Lock PC"` (`12342`, `LOCK`)
   - `"Audio 20"` to `"Audio 100"` in steps of 10 (`12343`-`12351`, i.e. `12341 + target // 10`, `SET_VOLUME` with `on_target` `20` ... `100`)
   - `"Clip"` (`12352`, `HOTKEY`, `on_target` `"alt+q"`)
   - `"Shutdown"` (`12353`, `SHUTDOWN_TIMED` / `SHUTDOWN_ABORT`)
   - Never put "volume" in a device name. Alexa takes it as a command for her own speaker and it never reaches EchoJarvis.
3. `echo_jarvis.ico`, `logo.png`: generated (section 6).
4. `Setup.bat`: self-elevates, adds firewall inbound rules for `pythonw.exe` and `python.exe` (UDP `1900`, TCP `12340-12399`, `profile=private`, replacing older rules of the same name), checks the device ports are free, launches with `pythonw.exe`.
5. `Start_EchoJarvis.bat`: non-admin launcher (`start "" pythonw.exe "%~dp0echo_jarvis.pyw"`).
6. `README.md`: plain-English guide with `logo.png` centered at the top. Covers Quick Start, the 14 switches, Alexa setup (discovery, Brief Mode, Voice Routines, why "Audio"), customizing `devices.json` (hotkeys, app launchers, Reload Config), the action list, troubleshooting, and a License section at the end.
7. `LICENSE`: non-commercial, attribution-required license (Rishabh Verma / 9headache).
8. `.gitignore`: ignores `devices.json`, logs, `__pycache__/`, `*.pyc`, `.claude/`, `smoke*.py`; keeps `devices.example.json`, `logo.png` and `echo_jarvis.ico` tracked.

## Comment style
Keep comments short and practical. No ASCII banner dividers, no comments that repeat what the code says.

## Verification
After changes, run `python -m py_compile echo_jarvis.pyw` and `python -m json.tool devices.example.json`.
