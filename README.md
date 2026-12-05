<p align="center">
  <img src="logo.png" width="160" alt="EchoJarvis logo">
</p>

<h1 align="center">EchoJarvis</h1>

<p align="center">Control your Windows PC with an Amazon Echo: media, exact volume, clips, lock, shutdown.<br>
Fully local. No cloud account, no Alexa skill, nothing to install except Python.</p>

---

EchoJarvis makes your PC show up as a set of **smart plugs** on your Echo. Turning a "plug" on or off makes the PC do something: play/pause, set the volume to exactly 40%, save a gameplay clip, and so on.

It sits in the system tray using about 20 MB of memory and no CPU while idle, so it won't touch your FPS.

## What you need

- Windows 11 (Windows 10 works too)
- **Python 3.11 or newer** from <https://www.python.org/downloads/>. Tick **"Add python.exe to PATH"** during install.
- An Amazon Echo on the **same network** as the PC

## Quick Start

1. **Double-click `Setup.bat`** and click **Yes** at the Windows prompt. It allows EchoJarvis through the firewall on **Private** networks only (UDP 1900, TCP 12340–12399), checks the ports are free, shows your network type and starts EchoJarvis. The icon appears in the system tray (you may need to click **^** next to the clock).
2. **Make sure your network is Private.** Settings → Network & internet → Wi-Fi (or Ethernet) → your network → **Private network**. On a Public network the Echo can't see the PC.
3. **Say "Alexa, discover devices".** See [Alexa setup](#alexa-setup) below.
4. **After that:** double-click `Start_EchoJarvis.bat` (no admin needed), or right-click the tray icon and tick **Start with Windows**.

> **Upgrading from an older version?** Run `Setup.bat` again, then in the Alexa app **delete all the old EchoJarvis devices** before discovering again. The switch list changed, so the old entries now point at the wrong ports.

## The 14 switches

| Switch | Port | Say "Alexa, …" | What it does |
|---|---|---|---|
| **Media** | 12340 | "turn on Media" / "turn off Media" | Play / pause whatever is playing (YouTube, Spotify, VLC…) |
| **Mute** | 12341 | "turn on Mute" / "turn off Mute" | Mute / unmute the PC |
| **Lock PC** | 12342 | "turn on Lock PC" | Locks Windows |
| **Audio 20** | 12343 | "turn on Audio 20" | Sets the PC volume to exactly 20% |
| **Audio 30** | 12344 | "turn on Audio 30" | …30% |
| **Audio 40** | 12345 | "turn on Audio 40" | …40% |
| **Audio 50** | 12346 | "turn on Audio 50" | …50% |
| **Audio 60** | 12347 | "turn on Audio 60" | …60% |
| **Audio 70** | 12348 | "turn on Audio 70" | …70% |
| **Audio 80** | 12349 | "turn on Audio 80" | …80% |
| **Audio 90** | 12350 | "turn on Audio 90" | …90% |
| **Audio 100** | 12351 | "turn on Audio 100" | …100% |
| **Clip** | 12352 | "turn on Clip" | Presses **Alt+Q**, your recorder's "save clip" hotkey (changeable) |
| **Shutdown** | 12353 | "turn on Shutdown" / "turn off Shutdown" | Shuts down in 60 seconds / cancels it |

The Audio switches use Windows' own audio API, so "Audio 40" really is 40%. Picking a volume also unmutes the PC, just like dragging the volume slider.

"Turn on" always runs the on action and "turn off" always runs the off action, so you can cancel a shutdown straight after starting it. The only thing ignored is the exact same command repeated within a second, which is the Echo retrying.

## Alexa setup

### 1. Discover the switches

1. Say **"Alexa, discover devices"**, or in the Alexa app go to **Devices** → **+** → **Add Device** → **Other** → **Discover devices**.
2. Open **Devices → All Devices** and check all 14 switches are there.
3. Some missing? Run discovery again. EchoJarvis replies in a different order each time, so a second scan picks up what the first missed.

### 2. Turn on Brief Mode

Brief Mode swaps Alexa's "OK" for a short chime, which is a lot less annoying mid-game.

Alexa app → **More** → **Settings** → **Voice Responses** → turn on **Brief Mode**.

### 3. Make Voice Routines

Routines let you say anything you like instead of "turn on …":

1. Alexa app → **More** → **Routines** → **+**.
2. **When this happens** → **Voice** → type a phrase, e.g. `pause media`.
3. **Add action** → **Smart Home** → **Control device** → pick a switch, e.g. **Media** → **Power: On**.
4. Optional: **Add action** → **Alexa Says** → *Customized* → `OK`. Skip it for a silent routine.
5. **Save**. One routine per phrase.

Some ideas:

| Say "Alexa, …" | Routine action |
|---|---|
| "pause media" / "play media" | Media → On |
| "be right back" | Media → On, then Lock PC → On |
| "clip that" | Clip → On |
| "PC volume 50" | Audio 50 → On (one routine per level you use) |
| "shut down PC" | Shutdown → On |
| "cancel shutdown" | Shutdown → **Off** |

Make the "cancel shutdown" routine before you need it. If Alexa doesn't hear you or picks a different device, the shutdown goes ahead.

### Why "Audio" and not "Volume"?

Alexa treats any command with "volume" in it as a change to **her own** speaker volume. "Turn on Volume 50" would change the Echo, not the PC. If a routine phrase with "volume" gets hijacked too, put "PC" or "computer" in front of it.

## Customizing devices.json

Right-click the tray icon → **Open devices.json**. Each switch has a `name`, a `port` and an action for "turn on" and/or "turn off":

```json
{ "name": "Media", "port": 12340, "on_action": "MEDIA_PLAY_PAUSE", "off_action": "MEDIA_PLAY_PAUSE" }
```

When you're done, save and pick **Reload Config** from the tray menu. No restart needed. If you added a switch, run "Alexa, discover devices" again. A typo shows a notification and keeps your previous settings; details are in `echo_jarvis.log`.

Ports:
- Each switch needs its own port between **12340 and 12399** (the range `Setup.bat` opens). Leave `"port"` out and EchoJarvis picks the next free one.
- Add new switches at the **end** of the list.
- Don't change a port Alexa already knows. If you do, delete the switch in the Alexa app and rediscover.

### Hotkeys

`HOTKEY` takes zero or more modifiers (`ctrl`, `alt`, `shift`, `win`) and one key (`a`–`z`, `0`–`9`, `f1`–`f12`), joined with `+`. Set Clip to whatever your recorder uses:

```json
{ "name": "Clip", "port": 12352, "on_action": "HOTKEY", "on_target": "alt+q" }
```

```json
{ "name": "Clip", "port": 12352, "on_action": "HOTKEY", "on_target": "alt+f10" }
```

```json
{ "name": "Clip", "port": 12352, "on_action": "HOTKEY", "on_target": "win+alt+g" }
```

`alt+f10` is NVIDIA's default "save replay"; `win+alt+g` is Xbox Game Bar's "record that".

### App launchers

Open an app on "turn on" and close it on "turn off":

```json
{
  "name": "Discord",
  "port": 12354,
  "on_action": "OPEN",
  "on_target": "C:\\Users\\You\\AppData\\Local\\Discord\\Update.exe",
  "off_action": "KILL",
  "off_target": "Discord.exe"
}
```

Websites and app links work too:

```json
{ "name": "YouTube", "port": 12355, "on_action": "OPEN", "on_target": "https://www.youtube.com" }
```

```json
{ "name": "Spotify", "port": 12356, "on_action": "OPEN", "on_target": "spotify:", "off_action": "KILL", "off_target": "Spotify.exe" }
```

### All actions

| Action | What it does | Target |
|---|---|---|
| `MEDIA_PLAY_PAUSE` | Play/Pause media key | — |
| `MEDIA_NEXT` / `MEDIA_PREV` | Next / previous track key | — |
| `VOLUME_MUTE` | Mute key (toggles) | — |
| `SET_VOLUME` | Sets the exact volume | a number `0`–`100` |
| `LOCK` | Locks the PC | — |
| `HOTKEY` | Presses a key combo | e.g. `"alt+q"` |
| `OPEN` | Opens a website, app link or program | `https://…`, `spotify:`, or a full `.exe` path (use `\\`) |
| `KILL` | Force-closes a program | process name, e.g. `Spotify.exe` (Task Manager → Details) |
| `SHUTDOWN_TIMED` | Shuts down in 60 seconds | — |
| `SHUTDOWN_ABORT` | Cancels a pending shutdown | — |
| `SLEEP` | Puts the PC to sleep | — |

Targets go in `on_target` / `off_target`. `SAVE_CLIP` still works as an old name for `HOTKEY` (defaults to `alt+q`).

## Troubleshooting

| Problem | Fix |
|---|---|
| Only some switches found | Run discovery again. |
| Nothing found | Network must be **Private**, the PC and Echo on the same network (not a guest network), and router "AP/client isolation" off. Re-run `Setup.bat` if you reinstalled Python. |
| Wrong switch fires after upgrading | Delete the old EchoJarvis devices in the Alexa app and rediscover. |
| Keys or hotkeys do nothing | Windows blocks fake key presses into apps running as Administrator, and some anti-cheat games ignore them. Start EchoJarvis with `Setup.bat` (it runs elevated). The log shows "SendInput delivered 0/…" when this happens. |
| "Ports already in use" | Another program or a second EchoJarvis has the port. Close it or pick other ports in 12340–12399. |
| "Device is not responding" | The PC is asleep or off, or EchoJarvis isn't running. |
| Anything else | Check `echo_jarvis.log` next to the program. |

## Safety

- Only devices with private (local network) addresses can talk to EchoJarvis; everything else gets 403 Forbidden.
- It never runs commands from the network. The Echo can only flip the switches you defined.
- The firewall rules only apply on Private networks.

## Files

| File | What it is |
|---|---|
| `echo_jarvis.pyw` | The program (Python standard library only) |
| `echo_jarvis.ico`, `logo.png` | Icon and logo, drawn by the program (`python echo_jarvis.pyw --make-icon` rebuilds them) |
| `devices.example.json` | The 14 default switches, copied to `devices.json` on first run |
| `devices.json` | Your switches |
| `Setup.bat` | One-time setup: firewall rules and first launch |
| `Start_EchoJarvis.bat` | Everyday launcher |
| `echo_jarvis.log` | Activity log |

**Uninstall:** untick **Start with Windows**, **Quit**, delete the folder, and optionally remove the four "EchoJarvis" rules under *Windows Defender Firewall → Advanced settings → Inbound Rules*.

## License

Copyright (c) 2026 Rishabh Verma (9headache). Free for personal, non-commercial use and sharing, as long as you credit the author and link back to <https://github.com/9headache/EchoJarvis>. Selling it or putting it behind a paywall needs written permission. Provided as is, with no warranty. See [LICENSE](LICENSE) for the full terms.
