# ad-arta (Mac mini fork)

Put a **2020 Samsung The Frame** into **Art Mode** (instead of off) when the
**Apple TV** sleeps, and back to the Apple TV picture when it wakes.
Local fork of [tranquiloctopus/ad-arta](https://github.com/tranquiloctopus/ad-arta),
trimmed to this one job, running on a Mac mini.

```
Siri Remote power button -> Apple TV sleeps -> Frame: Art Mode          (~3.5 s)
Siri Remote any button   -> Apple TV wakes  -> Frame: Apple TV's HDMI   (~5 s to picture)
```

At wake the Frame returns to its last used input, and HDMI-CEC brings it to
the Apple TV's.

## Required settings

- Frame: **Power On with Mobile: On**. Keep **Anynet+ (HDMI-CEC) On** (eARC
  for the Sonos Arc needs it). DHCP reservation for its IP.
- Apple TV: **Settings > Remotes and Devices > Control TVs and Receivers: Off**,
  so the power button only sleeps the Apple TV.

## Install

```sh
cd ~/ad-arta
python3.12 -m venv .venv
.venv/bin/pip install -e '.[test]'     # editable: code edits only need a restart
cp config.example.toml config.toml     # set TV IP/MAC, Apple TV host
```

## Pair

```sh
.venv/bin/ad-arta pair-tv              # choose Allow on the TV -> tv-token.txt
.venv/bin/atvremote scan               # find the Apple TV identifier
.venv/bin/atvremote --id <identifier> --protocol companion pair
.venv/bin/atvremote --id <identifier> --protocol airplay pair
```

Credentials go to `~/.pyatv.conf`. `scan` and `-v` logs print credentials:
don't share them.

## Test

```sh
.venv/bin/ad-arta status
.venv/bin/ad-arta art-on
.venv/bin/ad-arta art-off
```

## Service (launchd)

Runs as a LaunchDaemon: starts at boot without anyone logging in, as
the user who installs it (ad-arta must be in `~/ad-arta`). Install once:

```sh
sudo sh deploy/install-daemon.sh
```

```sh
sudo launchctl kickstart -k system/com.user.ad-arta     # restart
sudo launchctl bootout system/com.user.ad-arta          # stop
sudo launchctl bootstrap system /Library/LaunchDaemons/com.user.ad-arta.plist   # start
sudo launchctl print system/com.user.ad-arta | grep -E "state|pid"   # status
```

Logs: `~/ad-arta/ad-arta.log` (rotated at 1 MB, one old file kept). A crash
at startup goes to `ad-arta.crash.log`.

## Config

| Key | Meaning |
|---|---|
| `tv.host` | TV IP address |
| `tv.mac` | TV MAC address, for Wake-on-LAN |
| `tv.token_file` | Pairing token file (relative to the config file) |
| `appletv.identifier` | Apple TV identifier from `atvremote scan` |
| `appletv.host` | Apple TV IP, skips discovery |

## How it works

| File | Job |
|---|---|
| `appletv.py` | Watch the Apple TV's power (pyatv), reconnect when lost |
| `bridge.py` | One worker applies the latest wanted state; TV actions never overlap |
| `tv.py` | Art Mode on/off: kept-open connection, fallbacks |
| `frame.py` | Fixes to samsungtvws's art channel for the 2020 Frame |
| `config.py`, `cli.py` | `config.toml` and the commands |

Choices, from measurements (Nov-Dec 2026):

- **Two Apple TV signals.** MRP (over the AirPlay pairing) reports a wake
  ~0.8 s after the press; Companion usually 4-15 s later (after a long sleep
  up to 111 s seen), but it is the trustworthy one and reports sleep at once.
  Wake acts on MRP. Sleep uses Companion, which can go silent; MRP "Off" for
  3 s is the backup (shorter dropouts happen while awake).
- **Kept-open connection.** Opening a TLS websocket to the Frame takes
  ~1.4 s, so one art connection stays open; an action takes ~0.1 s. It is
  closed while the Frame is off or in standby (in standby it still answers
  but never carries out a change), and reopens within 15 s of it being back
  on (its motion sensor often wakes it before the remote press). Any problem
  falls back to fresh connections. The rare power key press opens its own.
- **No fixed sleeps.** samsungtvws waits 1 s after every command by default;
  here every step waits for the TV's answer instead.
- **No input key.** The Frame returns to its last input by itself (an HDMI 4
  key, tried Dec 2026, made waking from black no faster). The few seconds of
  black (or a short "No signal") after Art Mode off are the Apple TV waking up.
  From fully black the Frame itself takes 13-26 s to start, always in Art Mode.
- **Fallbacks.** TV off or in standby: Wake-on-LAN at once on wake; on sleep
  it is left off. A failed action is retried once. Art service stopped (the
  Frame does this after a while on HDMI): a short power key press restarts it,
  usually within 10 s. If it isn't back in 12 s, the retry presses again at once.
  The press sometimes wakes the Apple TV again over HDMI-CEC. Delaying it
  30 s didn't help, and leaving it out (the Frame then stays on HDMI) didn't
  stop the Apple TV's slow or hung wakes (Dec 2026), so it stays.

## Troubleshooting

- **Nothing happens on sleep:** stop the service, run `.venv/bin/ad-arta -v run`,
  check for "Connected to ..." and "Apple TV turned off". If missing, pair
  both protocols again.
- **TV asks to Allow again:** on the TV, Device Connection Manager > Access
  Notification: First Time Only, delete the "Smart Device" entries, delete
  `tv-token.txt` and run `pair-tv` again.
- **"Art Mode service isn't running":** the Frame stops its art service after
  a while on HDMI; ad-arta wakes it with a short power key press.
- **Art Mode turns off after a few minutes at night:** the Frame's own Sleep
  After / motion sensor setting.
- **The Frame turns itself on at night:** check that it isn't added in the
  SmartThings app. Removing it there stopped this (Dec 2026).

## Development

```sh
.venv/bin/pytest
```

Built on [pyatv](https://pyatv.dev) and
[samsungtvws](https://github.com/xchwarze/samsung-tv-ws-api). GPL-3.0.
