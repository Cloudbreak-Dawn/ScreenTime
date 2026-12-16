[English](README.en.md) | [简体中文](README.md)

# ScreenTime · Windows foreground screen time tracker

ScreenTime is a lightweight local screen time tool for Windows: it counts foreground windows only, showing app and title time by day, week, month and year — background, idle and locked time never count. Built on the Python standard library with no Electron, it idles at about 19 MiB of RAM and ≈0% CPU. It is local and privacy-first: data goes only to a local SQLite file, with no network, no upload and no account; titles can be turned off. For Windows users who care about privacy.

> **Extremely lightweight (measured with Argus)**: the collector ran for 69 minutes in the background and used 0.5 s of CPU (about **0.0%**), with a working set of **about 19 MiB** and **0** disk/network/GPU usage; pure Python standard library, no third-party dependencies, no Electron, no background service — the data is just one local SQLite file.

![Dashboard preview](docs/screenshot.png)

> The screenshot uses the built-in sample data (`Settings → Sample data`) and contains no real records.

---

## Full guide

### Features

#### Dashboard

| View | Contents |
|---|---|
| **Today** | 24-hour stacked/highlighted timeline, app ranking, title breakdown (chats / project names), `‹ ›` to move to the previous/next day plus a "Today" button |
| **This week** | One bar per day; **click a bar to jump to that day's details** |
| **This month** | Three panels: app ranking / calendar heatmap / daily usage bars; click a date or bar to open that day |
| **This year** | 12 month bars; click a bar to open that month |

- The dashboard server only runs while the dashboard is open and exits after 15 minutes without requests
- **Language**: the dashboard UI supports **简体中文 / English**, switched in `Settings → Interface → Language`. On first open it follows the browser language and falls back to Chinese; the change applies immediately, and clicking Save keeps it for next time. The CLI and logs stay in Chinese

#### Statistics

- Low-overhead resident collector (checks the foreground window every 2 seconds), writes on app switch and every 30 seconds
- Idle beyond the threshold (2 minutes by default), locked screen and apps outside the whitelist are never counted
- Fullscreen games/videos can be exempt from idle pausing (`fullscreen_exempt`)
- **Idle exemption**: right-click an app in the "Added" / "Presets" pages to toggle "Idle exemption" — while it is in the foreground it keeps counting even without input (watching videos / listening to music). The limit is set in `Settings → Idle exemption limit` in hours (2 hours by default; decimals like 0.1 / 0.5 / 1 are allowed). When exceeded it pauses as usual. In the example config PotPlayer / NetEase Cloud Music / Bilibili are enabled by default; enable others as needed. The locked screen is never counted
- Details older than the retention period are compressed automatically to "day + app + hour + title" (see "Compression schemes" below)

#### Privacy

- Data is only written to the local `data/usage.db` (SQLite); no network, no upload, no account
- Window titles can be turned off with one click (`record_title: false`); sensitive apps can also drop `detail`
- The dashboard only listens on `127.0.0.1`; write APIs validate `Origin`/`Referer`; see "Data & privacy" below

#### Whitelist

- **Whitelist management**: Settings → Whitelist has four tabs — **Added** (right-click to rename / remove; renaming also renames history, so the same app is never split in two), **Presets** (fixed list, unaffected by custom additions), All, and Uncounted. The whitelist footer has "Cancel / Save"; click Save after changes
- Right-click also toggles an app's "Idle exemption" (see "Statistics")

#### Groups

- **Groups and group stats**: drag apps into custom groups (the "Uncategorized" row at the bottom); groups can be created / renamed / deleted. The dashboard shows "Group stats · Today / This week / This month / This year" duration and share on the left

#### Diagnostics

- **Missed-time diagnostics**: foreground programs not in the whitelist are recorded separately (only exe + duration, not added to official stats) and can be added with one click on the "Uncounted" page. On add, previously accumulated time is migrated into official stats (visible on the dashboard). Unchecking removes the app from stats and returns it with its history to "Uncounted" (no group memory), and the dashboard stops showing it; adding it again puts it in "Uncategorized"
- **Sample data** can be toggled with one click and is isolated from real data via `exe='__sample__'`; the compressor skips sample rows

### Compared with alternatives

> Differences only, no ranking of better/worse; based on each project's public documentation as of 2026-12. Version/date snapshot: TODO.

| Project | Form | Differences (differences only) |
|---|---|---|
| ActivityWatch | Open-source, cross-platform (Windows / macOS / Linux), many watchers (window / browser / editor) + plugins and a browser extension | Broader platform support and watcher ecosystem; ScreenTime is Windows-only and focuses on foreground windows + window-title details + whitelist / groups / missed-time diagnostics, runs as a single process and needs no browser extension |
| daydial | Native Windows (Rust + Direct2D), single ~2 MiB file, ~2.3 MB tray daemon, with focus timer | Native executable, smaller footprint, focus timer; ScreenTime is Python standard library with a browser dashboard (day/week/month/year, charts, title details, group stats, missed-time diagnostics) |
| **ScreenTime (this project)** | Windows local, pure Python standard library, collector ~19 MiB / ≈0% CPU, browser dashboard | All-in-one dashboard + whitelist + groups + missed-time diagnostics; no Electron, no network, local SQLite |

### Quick start

Requires Windows + Python 3.10+ (3.12/3.13/3.14 recommended).

```powershell
# 1) Optional dependency: group Chinese app names by pinyin initial (without it Chinese names go to the # group)
pip install -r requirements.txt

# 2) Start recording (first run creates config.json from config.example.json automatically)
python collector.py

# 3) Open the dashboard (or double-click 打开看板.vbs to launch silently)
python server.py --open
```

Autostart / desktop shortcut:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -Action install    # install
powershell -ExecutionPolicy Bypass -File install.ps1 -Action status     # status
powershell -ExecutionPolicy Bypass -File install.ps1 -Action uninstall  # uninstall (keeps data)
```

> `-Action install` registers autostart, **creates the "使用看板" desktop shortcut** and starts the collector; `-Action uninstall` removes autostart, deletes that shortcut and stops the processes (data is kept).  
> The default address is `http://127.0.0.1:12138`; **no administrator rights are required**.  
> To use a short hostname, set `host_alias` in `config.json` to e.g. `screentime.local` and run `install` again — the script will prompt for elevation to write hosts.

### Configuration (`config.json`)

| Key | Description | Default |
|---|---|---|
| `port` | Dashboard port, listens on 127.0.0.1 only | `12138` |
| `host_alias` | Hostname for the browser; `127.0.0.1` means no hosts entry needed | `127.0.0.1` |
| `poll_seconds` | Sampling interval (seconds) | `2` |
| `idle_seconds` | Pause timing after this many seconds without keyboard/mouse input | `120` |
| `checkpoint_seconds` | Write interval for long sessions | `30` |
| `record_title` | Whether to record window titles (off = no title text is stored) | `true` |
| `detail_retain_days` | Days to keep details before automatic compression | `7` |
| `compression` | Compression scheme A/B/C/D | `D` |
| `fullscreen_exempt` | Exempt fullscreen apps from idle pausing | `true` |
| `idle_exempt_hours` | Idle limit for apps with "Idle exemption" (hours, decimals allowed) | `2` |
| `ui_language` | Dashboard language: `zh` Chinese / `en` English; empty = follow browser language, fall back to Chinese | empty |
| `groups` | Custom group names array | — |
| `apps[]` | Whitelist: `name`, `cat`, `match` (substring of the full exe path), `enabled`, `detail`, `idle_exempt` | — |
| `exclude_exe` / `exclude_paths` | Exclusion lists | system windows |

**Adding an app**: put a fragment of its exe path (e.g. `hades` from `\steamapps\common\Hades\Hades.exe`) into `apps[].match`, save, then refresh from settings. For title details add `"detail": true`; to keep counting videos/music while idle add `"idle_exempt": true` (or right-click it in the whitelist page).

### Directory layout

```
ScreenTime/
├─ collector.py          Collector (resident pythonw process)
├─ server.py             Dashboard server + settings API (serves web/ and web/i18n/)
├─ web/
│  ├─ index.html         Page template (zero build, assembled by server.py)
│  ├─ style.css          Styles
│  ├─ app.js             Dashboard frontend logic (i18n lookups via T())
│  └─ i18n/
│     └─ en.json         English UI strings (new language = add a xx.json with _name)
├─ merge.py              Compression / cleanup
├─ demo_data.py          Sample data (fictional, isolated from real data)
├─ config.example.json   Config template (copied to config.json on first run)
├─ install.ps1           Install / uninstall / status (including desktop shortcut)
├─ 打开看板.vbs           Silent launcher (ASCII, no console window)
├─ ScreenTime.ico        Icon
├─ README.md / README.en.md
├─ scripts/ui_smoke.mjs  Dev-only UI smoke script (ego-browser, optional)
├─ data/usage.db         Database (.gitignore, not committed)
└─ tests/                Unit tests
```

### Data & privacy

- Database: `data/usage.db` (SQLite, WAL mode). **This file contains your window titles — do not commit or share it.**
- Window titles may contain chat partners, project names or URLs. If that matters to you:
  1. turn off "Record window titles" in settings (`record_title: false`); the collector stops writing titles;
  2. or remove `detail` from sensitive apps in `apps[]` — duration only, no breakdown;
  3. or remove the app from the whitelist.
- The dashboard only listens on `127.0.0.1`; write APIs validate `Origin`/`Referer` and accept only local pages, preventing other websites from clearing your data cross-site.
- The clear-data API additionally requires `confirm: "DELETE"`; the frontend already has a confirmation dialog.

### Compression schemes

| Scheme | Kept dimensions | 1 year ≈ |
|---|---|---|
| A | day + app | 0.5–1 MB |
| B | day + app + title | 1.5–2 MB |
| C | day + app + hour | 6–10 MB |
| **D (default)** | day + app + hour + title | 12–20 MB |

Compression runs when the collector starts and once an hour, and only compresses records older than `detail_retain_days`; sessions spanning midnight are split at 00:00 local time.

### Development

```powershell
python -m py_compile collector.py server.py merge.py demo_data.py   # syntax check
python -m unittest discover -s tests -v                              # unit tests
```

Tests cover: midnight-split sessions, sample-data isolation, per-day compression, atomic config writes, title-detail toggle, idle exemption, unmatched migration / demotion, rename migration, Origin checks and UI translation coverage. CI runs on Windows with Python 3.10 / 3.12 / 3.14.

**UI smoke (optional, local)**: after installing [ego-browser](https://github.com/CitroLabs/ego-browser), run `python server.py --open`, then

```powershell
ego-browser nodejs -e "await import('file:///E:/XJLC/AI/Product/ScreenTime-public/scripts/ui_smoke.mjs')"
```

The script is read-only (it never clicks Save / Clear data) and covers: all four tabs render, day arrows, keyboard tab switching, calendar cell clicks, settings dialog semantics and Esc close, all four whitelist tabs, the language selector and zero page errors. Adjust the path to your checkout. This is a dev tool, not a runtime dependency.

### Feedback & issues

- **Bugs / feature ideas**: prefer [Issues](https://github.com/Cloudbreak-Dawn/ScreenTime/issues) with your Windows version, Python version, steps to reproduce and a screenshot.
- **Privacy-related issues** (mis-recorded data, titles that should not be recorded) or anything you would rather not discuss publicly: email `Cloudbreak_Dawn@163.com`.
- Search existing issues first; **do not attach screenshots containing real window titles** (that leaks your own privacy — use `Settings → Sample data` to generate a clean one).

### Known limitations

- Only processes with a focused window are counted; some anti-cheat exclusive-fullscreen games may be attributed to their launcher
- UWP apps are resolved to child processes via `ApplicationFrameHost`; a few still show the host name
- After compression only day / hour / title aggregates remain — the exact start/end of each session is gone
- With fullscreen exemption on, fullscreen idle (e.g. a paused video) keeps counting
- Apps with idle exemption keep counting as long as they are in the foreground and within the "Idle exemption limit" (e.g. paused video/music)
- The UI ships with 简体中文 / English built in; adding a language requires adding a catalog file in `web/i18n/` (no automatic translation)
- Version/date snapshot for the comparison table: TODO

### License

MIT — see [LICENSE](LICENSE).
