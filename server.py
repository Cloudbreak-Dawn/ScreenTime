# -*- coding: utf-8 -*-
"""
ScreenTime 看板服务（仅本机，临时运行）

  · 监听 127.0.0.1:12138
  · 打开看板时启动，页面关闭或 15 分钟无请求后自动退出
  · 提供设置接口：写 config.json、清理数据、切换压缩方案
"""
import datetime
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import demo_data

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
CONFIG_EXAMPLE = os.path.join(BASE, "config.example.json")
DB_PATH = os.path.join(BASE, "data", "usage.db")

PALETTE = ["#5B7CFA", "#6A8AFF", "#7899FF", "#86A8FF", "#94B6FF",
           "#A2C2FF", "#7D8CFF", "#8E9BFF", "#9FAAFF", "#B0B8FF",
           "#6E7BFF", "#C0C6FF"]

IDLE_EXIT_SECONDS = 15 * 60
_last_request = time.time()
_httpd = None


# ---------------- 基础 ----------------
def load_cfg():
    """读 config.json；首次运行时自动从 config.example.json 生成。"""
    if not os.path.exists(CONFIG_PATH) and os.path.exists(CONFIG_EXAMPLE):
        with open(CONFIG_EXAMPLE, "r", encoding="utf-8") as f:
            base = json.load(f)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False, indent=2)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_cfg(cfg):
    """原子写：先写临时文件再替换，避免断电/崩溃留下半截 JSON。"""
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CONFIG_PATH)


def detail_names(cfg):
    """可展开标题明细的应用 = config.apps[] 里 detail 为 true 的那些。"""
    return {a.get("name") for a in cfg.get("apps", []) if a.get("detail")}


LOG_PATH = os.path.join(BASE, "data", "server.log")


def log(msg):
    """极简日志：追加到 data/server.log，写失败也不影响主流程。"""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def detail_note(cfg):
    names = sorted(detail_names(cfg))
    if not names:
        return "可在设置里给应用开启「标题明细」"
    shown = " / ".join(names[:3]) + (" 等" if len(names) > 3 else "")
    return shown + " 可展开标题明细"


def parse(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def db():
    # 首次运行（含全新克隆）时 data/ 还不存在，必须先建目录，否则连库直接失败
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts_start TEXT NOT NULL, ts_end TEXT NOT NULL,
        app TEXT NOT NULL, exe TEXT, title TEXT,
        seconds REAL NOT NULL DEFAULT 0)""")
    con.execute("""CREATE TABLE IF NOT EXISTS agg(
        date TEXT NOT NULL, app TEXT NOT NULL, hour INTEGER NOT NULL,
        title TEXT NOT NULL DEFAULT '', seconds REAL NOT NULL,
        PRIMARY KEY(date, app, hour, title))""")
    con.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_start ON events(ts_start)")
    con.execute("""CREATE TABLE IF NOT EXISTS unmatched(
        exe TEXT PRIMARY KEY,
        path TEXT,
        seconds REAL NOT NULL DEFAULT 0,
        last_seen TEXT)""")
    con.commit()


# ---------------- 聚合 ----------------
def sample_mode(con):
    return demo_data.has_samples(con)


def load_range(con, start, end):
    """返回 (apps, titles, day_totals, hour_apps)
       apps: name→秒  titles: name→{title:秒}  day_totals: date→秒
       hour_apps: today 的 hour→{app:秒}"""
    apps, titles, day_totals, hour_apps = {}, {}, {}, {}
    today = datetime.date.today().isoformat()
    s_iso, e_iso = start.isoformat(), end.isoformat()

    _sm = sample_mode(con)
    for d, app, hour, title, sec in ([] if _sm else con.execute(
            "SELECT date, app, hour, title, seconds FROM agg WHERE date BETWEEN ? AND ?",
            (s_iso, e_iso))):
        if not sec or sec <= 0:
            continue
        apps[app] = apps.get(app, 0) + sec
        day_totals[d] = day_totals.get(d, 0) + sec
        if title:
            titles.setdefault(app, {})
            titles[app][title] = titles[app].get(title, 0) + sec
        if d == today and hour >= 0:
            hour_apps.setdefault(hour, {})
            hour_apps[hour][app] = hour_apps[hour].get(app, 0) + sec

    _cond = ("exe = '__sample__'" if _sm else "(exe IS NULL OR exe <> '__sample__')")
    # 按「区间重叠」取记录，而不是按 ts_start 落点：跨零点（或跨月）的会话
    # 必须切到它实际经过的每一天，否则前一天最后一局会整段算给前一天，
    # 后一天只剩零点后的碎片。
    rows = con.execute(
        "SELECT ts_start, ts_end, app, title, seconds FROM events "
        "WHERE ts_end > ? AND ts_start < ? AND " + _cond,
        (s_iso + " 00:00:00", (end + datetime.timedelta(days=1)).isoformat() + " 00:00:00")
    ).fetchall()
    for s, e, app, title, sec in rows:
        if not sec or sec <= 0:
            continue
        try:
            st, en = parse(s), parse(e)
        except Exception:
            continue
        span = (en - st).total_seconds()
        if span <= 0:
            key = st.date().isoformat()
            if s_iso <= key <= e_iso:
                apps[app] = apps.get(app, 0) + sec
                day_totals[key] = day_totals.get(key, 0) + sec
                if title:
                    titles.setdefault(app, {})
                    titles[app][title] = titles[app].get(title, 0) + sec
            if st.date() == start and start == end:
                hour_apps.setdefault(st.hour, {})
                hour_apps[st.hour][app] = hour_apps[st.hour].get(app, 0) + sec
            continue
        cur = st
        while cur < en:
            nxt = cur.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
            seg = min(en, nxt)
            frac = (seg - cur).total_seconds() / span
            key = cur.date().isoformat()
            if s_iso <= key <= e_iso:      # 只累加落在查询区间内的部分
                apps[app] = apps.get(app, 0) + sec * frac
                day_totals[key] = day_totals.get(key, 0) + sec * frac
                if title:
                    titles.setdefault(app, {})
                    titles[app][title] = titles[app].get(title, 0) + sec * frac
            if cur.date() == start and start == end:
                hour_apps.setdefault(cur.hour, {})
                hour_apps[cur.hour][app] = hour_apps[cur.hour].get(app, 0) + sec * frac
            cur = seg
    return apps, titles, day_totals, hour_apps


def _clip_session_rows(con, day, cond=""):
    """取与 day 这一天有交集的会话，并把时长/起止时间裁到当天。"""
    s0 = day.isoformat() + " 00:00:00"
    s1 = (day + datetime.timedelta(days=1)).isoformat() + " 00:00:00"
    b0, b1 = parse(s0), parse(s1)
    out = []
    for ss, ee, app, title, sec in con.execute(
            "SELECT ts_start, ts_end, app, title, seconds FROM events "
            "WHERE ts_end > ? AND ts_start < ? " + cond + " ORDER BY ts_start", (s0, s1)):
        if not sec or sec <= 0:
            continue
        try:
            st, en = parse(ss), parse(ee)
        except Exception:
            continue
        span = (en - st).total_seconds()
        cs, ce = max(st, b0), min(en, b1)
        if span <= 0:
            part = sec
        else:
            part = sec * max(0.0, (ce - cs).total_seconds()) / span
        if part <= 0:
            continue
        out.append({"app": app, "title": title or "", "sec": part,
                    "start": cs.strftime("%H:%M"),
                    "end": "24:00" if ce >= b1 else ce.strftime("%H:%M")})
    return out


def title_series(con, app, title, start, end):
    """某个标题（微信对话框 / DSH 项目）按天的时长。"""
    daily = {}
    _sm2 = sample_mode(con)
    s_iso, e_iso = start.isoformat(), end.isoformat()
    for d, sec in ([] if _sm2 else con.execute(
            "SELECT date, seconds FROM agg WHERE app=? AND title=? AND date BETWEEN ? AND ?",
            (app, title, s_iso, e_iso))):
        if sec and sec > 0:
            daily[d] = daily.get(d, 0) + sec
    _cond4 = ("AND exe = '__sample__'" if _sm2 else "AND (exe IS NULL OR exe <> '__sample__')")
    for ss, ee, sec in con.execute(
            "SELECT ts_start, ts_end, seconds FROM events WHERE app=? AND title=? " + _cond4,
            (app, title)):
        if not sec or sec <= 0:
            continue
        try:
            st, en = parse(ss), parse(ee)
        except Exception:
            continue
        span = (en - st).total_seconds()
        if span <= 0:
            k = st.date().isoformat()
            daily[k] = daily.get(k, 0) + sec
            continue
        cur = st
        while cur < en:
            nxt = cur.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
            seg = min(en, nxt)
            frac = (seg - cur).total_seconds() / span
            k = cur.date().isoformat()
            daily[k] = daily.get(k, 0) + sec * frac
            cur = seg
    return daily


def build_focus(con, app, title, rng):
    today = datetime.date.today()
    if rng == "today":
        rng = "month"
    if rng == "week":
        start = today - datetime.timedelta(days=today.weekday())
        labels = [(start + datetime.timedelta(days=i)).strftime("%m-%d") for i in range(7)]
        keys = [(start + datetime.timedelta(days=i)) for i in range(7)]
        label = "%s ~ %s" % (start.strftime("%m-%d"), today.strftime("%m-%d"))
    elif rng == "year":
        start = datetime.date(today.year, 1, 1)
        labels = ["%d 月" % m for m in range(1, 13)]
        keys = [datetime.date(today.year, m, 1) for m in range(1, 13)]
        label = str(today.year)
    else:
        start = today.replace(day=1)
        import calendar as _cal
        nd = _cal.monthrange(today.year, today.month)[1]
        labels = [str(d) for d in range(1, nd + 1)]
        keys = [datetime.date(today.year, today.month, d) for d in range(1, nd + 1)]
        label = today.strftime("%Y-%m")

    daily = title_series(con, app, title, start, today)
    if rng == "year":
        series = []
        for m in range(1, 13):
            v = 0
            for d, sec in daily.items():
                dd = datetime.date.fromisoformat(d)
                if dd.month == m:
                    v += sec
            series.append(round(v))
    else:
        series = [round(daily.get(k.isoformat(), 0)) for k in keys]
    total = sum(series)
    sessions = []
    _cond5 = ("AND exe = '__sample__'" if sample_mode(con) else "AND (exe IS NULL OR exe <> '__sample__')")
    for ss, ee, sec in con.execute(
            "SELECT ts_start, ts_end, seconds FROM events WHERE app=? AND title=? " + _cond5 +
            " ORDER BY ts_start DESC LIMIT 40", (app, title)):
        if sec and sec >= 5:
            sessions.append({"start": ss[5:16], "end": ee[11:16], "sec": round(sec)})
    return {"app": app, "title": title, "range": rng, "label": label,
            "total": round(total), "labels": labels, "series": series,
            "sessions": sessions}


def group_items(apps, cfg_map):
    """把「应用 → 秒」按配置里的 cat 汇总成分组时长（未设 cat 的归「未分组」）。"""
    totals = {}
    for name, sec in apps.items():
        if not sec or sec <= 0:
            continue
        cat = (cfg_map.get(name) or {}).get("cat") or ""
        cat = cat.strip()
        totals[cat] = totals.get(cat, 0) + sec
    out = [{"name": (k or "未分组"), "sec": round(v)}
           for k, v in sorted(totals.items(), key=lambda kv: -kv[1])]
    return out


def app_items(apps, titles, cfg_map, limit=None):
    total = sum(apps.values())
    out = []
    for name, sec in sorted(apps.items(), key=lambda kv: -kv[1]):
        if sec < 1:
            continue
        info = cfg_map.get(name, {})
        item = {"name": name, "sec": round(sec), "cat": info.get("cat", "")}
        if info.get("detail") and titles.get(name):
            item["titles"] = [[t, round(v)] for t, v in
                              sorted(titles[name].items(), key=lambda kv: -kv[1])[:30] if v >= 1]
        out.append(item)
        if limit and len(out) >= limit:
            break
    return out, total


def build_payload(con, cfg, focus_date=None, focus_month=None, focus_app=None, focus_title=None, focus_range='month'):
    today = datetime.date.today()
    cfg_map = {a["name"]: a for a in cfg.get("apps", [])}

    # 今日
    apps, titles, day_totals, hour_apps = load_range(con, today, today)
    items, total = app_items(apps, titles, cfg_map)
    hours = []
    for h in range(24):
        segs = sorted(hour_apps.get(h, {}).items(), key=lambda kv: -kv[1])
        hours.append([[a, round(v)] for a, v in segs if v >= 1])
    _cond2 = ("exe = '__sample__'" if sample_mode(con) else "(exe IS NULL OR exe <> '__sample__')")
    sessions = [{"app": x["app"], "title": x["title"], "sec": round(x["sec"]),
                 "start": x["start"], "end": x["end"]}
                for x in _clip_session_rows(con, today, "AND " + _cond2) if x["sec"] >= 10]
    today_p = {"label": today.strftime("%Y-%m-%d"), "total": round(total),
               "apps": items, "hours": hours, "sessions": sessions,
               "groups": group_items(apps, cfg_map)}

    # 历史汇总（供周/月/季/年）
    hist_start = today - datetime.timedelta(days=900)
    h_apps, h_titles, h_days, _ = load_range(con, hist_start, today)

    def series_between(s, e, unit):
        total = 0
        for k, v in h_days.items():
            d = datetime.date.fromisoformat(k)
            if s <= d <= e:
                total += v
        return total

    # 本周（周一起）
    ws = today - datetime.timedelta(days=today.weekday())
    week_labels, week_series, week_dates = [], [], []
    for i in range(7):
        d = ws + datetime.timedelta(days=i)
        week_labels.append(d.strftime("%m-%d"))
        week_dates.append(d.isoformat() if d <= today else None)
        week_series.append(round(series_between(d, d, "d")))
    pw = ws - datetime.timedelta(days=7)
    prev_week = round(series_between(pw, pw + datetime.timedelta(days=6), "d"))
    w_apps, w_titles, _, _ = load_range(con, ws, today)
    w_items, w_total = app_items(w_apps, w_titles, cfg_map, 8)

    # 本月
    ms = today.replace(day=1)
    import calendar
    nd = calendar.monthrange(today.year, today.month)[1]
    month_series = [[d, round(series_between(datetime.date(today.year, today.month, d),
                                             datetime.date(today.year, today.month, d), "d"))]
                    for d in range(1, nd + 1)]
    m_apps, m_titles, _, _ = load_range(con, ms, today)
    m_items, m_total = app_items(m_apps, m_titles, cfg_map, 8)

    # 本年
    y_start = datetime.date(today.year, 1, 1)
    y_series = []
    for m in range(1, 13):
        s = datetime.date(today.year, m, 1)
        e = datetime.date(today.year, m, calendar.monthrange(today.year, m)[1])
        y_series.append([m, round(series_between(s, e, "m"))])
    y_apps, y_titles, _, _ = load_range(con, y_start, today)
    y_items, y_total = app_items(y_apps, y_titles, cfg_map, 12)

    month_entry = {"label": today.strftime("%Y-%m"), "total": round(m_total),
                   "apps": m_items, "series": month_series,
                   "groups": group_items(m_apps, cfg_map)}
    default_tab = "today"

    if focus_date:
        try:
            fd = datetime.datetime.strptime(focus_date, "%Y-%m-%d").date()
        except Exception:
            fd = None
        if fd:
            d_apps, d_titles, _, d_hour = load_range(con, fd, fd)
            d_items, d_total = app_items(d_apps, d_titles, cfg_map)
            d_hours = []
            for h in range(24):
                segs = sorted(d_hour.get(h, {}).items(), key=lambda kv: -kv[1])
                d_hours.append([[a, round(v)] for a, v in segs if v >= 1])
            d_sessions = [{"app": x["app"], "title": x["title"], "sec": round(x["sec"]),
                           "start": x["start"], "end": x["end"]}
                          for x in _clip_session_rows(con, fd) if x["sec"] >= 10]
            today_p = {"label": fd.strftime("%Y-%m-%d"), "total": round(d_total),
                       "apps": d_items, "hours": d_hours, "sessions": d_sessions}
            default_tab = "today"

    if focus_month:
        try:
            my, mm = [int(x) for x in focus_month.split("-")[:2]]
            m_start = datetime.date(my, mm, 1)
        except Exception:
            m_start = None
        if m_start:
            import calendar as _cal
            last_day = _cal.monthrange(my, mm)[1]
            m_end = min(datetime.date(my, mm, last_day), today)
            f_apps, f_titles, _, _ = load_range(con, m_start, m_end)
            f_items, f_total = app_items(f_apps, f_titles, cfg_map, 8)
            f_series = [[d, round(series_between(datetime.date(my, mm, d),
                                                 datetime.date(my, mm, d), "d"))]
                        for d in range(1, last_day + 1)]
            month_entry = {"label": "%04d-%02d" % (my, mm), "total": round(f_total),
                           "apps": f_items, "series": f_series}
            default_tab = "month"

    focus = None
    if focus_app and focus_title:
        focus = build_focus(con, focus_app, focus_title, focus_range or "month")
        default_tab = "focus"

    _cond3 = ("exe = '__sample__'" if sample_mode(con) else "(exe IS NULL OR exe <> '__sample__')")
    row = con.execute("SELECT app, title, ts_end FROM events WHERE " + _cond3 +
                      " ORDER BY ts_end DESC LIMIT 1").fetchone()
    current = {"app": row[0] if row else "", "title": row[1] if row else "",
               "at": row[2][11:16] if row else ""}

    return {
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "current": current,
        "detail_note": detail_note(cfg),
        "defaultTab": default_tab,
        "focus": focus,
        "sample": sample_mode(con),
        "settings": {"compression": cfg.get("compression", "D"),
                     "retain_days": cfg.get("detail_retain_days", 7),
                     "record_title": cfg.get("record_title", True),
                     "timeline_mode": cfg.get("timeline_mode", "stack"),
                     "poll": cfg.get("poll_seconds", 2),
                     "idle": cfg.get("idle_seconds", 120),
                     "checkpoint": cfg.get("checkpoint_seconds", 30),
                     "fullscreen_exempt": cfg.get("fullscreen_exempt", True)},
        "periods": {
            "today": today_p,
            "week": {"label": "%s ~ %s" % (ws.strftime("%m-%d"), today.strftime("%m-%d")),
                     "total": round(w_total), "prev_total": prev_week, "apps": w_items,
                     "labels": week_labels, "series": week_series, "dates": week_dates,
                     "groups": group_items(w_apps, cfg_map)},
            "month": month_entry,
            "year": {"label": str(today.year), "total": round(y_total),
                     "apps": y_items, "series": y_series,
                     "groups": group_items(y_apps, cfg_map)},
        },
    }




# ---------------- 已安装软件检测 ----------------
_SCAN_CACHE = {"at": 0, "data": None}
_SCAN_ROOTS = [
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"D:\SteamLibrary\steamapps\common",
    r"E:\SteamLibrary\steamapps\common",
    r"C:\Program Files (x86)\Steam\steamapps\common",
    r"E:\WeGameApps\rail_apps",
    r"C:\Program Files\Epic Games",
]


def _collect_installed_text():
    """收集已安装程序的名称/路径文本，用于与白名单 match 规则比对。"""
    parts = []
    try:
        import winreg
        for hive, sub in [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]:
            try:
                k = winreg.OpenKey(hive, sub)
            except OSError:
                continue
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                try:
                    sk = winreg.OpenKey(k, name)
                    for field in ("DisplayName", "InstallLocation", "DisplayIcon", "Publisher"):
                        try:
                            v, _ = winreg.QueryValueEx(sk, field)
                            if v:
                                parts.append(str(v))
                        except OSError:
                            pass
                    winreg.CloseKey(sk)
                except OSError:
                    continue
            winreg.CloseKey(k)
    except Exception:
        pass

    # Steam / WeGame / Epic 目录名
    for root in _SCAN_ROOTS[2:]:
        try:
            for d in os.listdir(root):
                parts.append(d)
        except OSError:
            pass
    return " | ".join(parts)


def _collect_exe_names():
    """在常见安装目录里找 .exe 文件名（限制深度，避免过慢）。"""
    names = set()
    roots = _SCAN_ROOTS[:2] + _SCAN_ROOTS[2:]
    for root in roots:
        if not os.path.isdir(root):
            continue
        base_depth = root.rstrip("\\").count("\\")
        for dirpath, dirnames, filenames in os.walk(root):
            depth = dirpath.count("\\") - base_depth
            if depth >= 5:
                dirnames[:] = []
            for f in filenames:
                if f.lower().endswith(".exe"):
                    names.add(f.lower())
    return names


def scan_installed(cfg, force=False):
    import time as _t
    if not force and _SCAN_CACHE["data"] is not None and _t.time() - _SCAN_CACHE["at"] < 300:
        return _SCAN_CACHE["data"]
    text = _collect_installed_text().lower()
    exes = _collect_exe_names()
    text_all = text + " | " + " ".join(sorted(exes))
    detected = {}
    apps = cfg.get("apps", [])
    for app in apps:
        hit = False
        for m in app.get("match", []):
            ml = m.lower()
            if ml.endswith(".exe"):
                if os.path.basename(ml) in exes or ml in text:
                    hit = True
                    break
            elif ml.strip("\\") and ml in text_all:
                hit = True
                break
        detected[app["name"]] = hit
    data = {"detected": detected,
            "installed_count": sum(1 for v in detected.values() if v),
            "total": len(apps),
            "scanned_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    _SCAN_CACHE["at"] = _t.time()
    _SCAN_CACHE["data"] = data
    return data




# ---------------- 全量已安装程序 ----------------
_ALL_CACHE = {"at": 0, "data": None}
_PROG_EXCLUDE = re.compile(
    r"(更新|补丁|Update|Hotfix|KB\d{4,}|Runtime|Redistributable|Visual C\+\+|\.NET|SDK|"
    r"Driver|驱动|运行库|语言包|Language Pack|Documentation|帮助|Help|卸载|Uninstall|"
    r"Microsoft Edge WebView2|DirectX|PhysX|Installer|Setup|Telemetry|"
    r"Object Enabler|Material Library|Network License Manager|Interoperability|"
    r"Genuine Service|CAD Manager|Performance Feedback|Single Sign On|App Manager|"
    r"Shared|Access|CER|Sample|Content|Fonts|Plugin|Add-in|Extension|"
    r"Components|Feature|Patch|Support)", re.I)


def _exe_from_icon(icon):
    if not icon:
        return ""
    first = icon.split(",")[0].strip().strip('"')
    if first.lower().endswith(".exe"):
        return os.path.basename(first)
    return ""


def _guess_exe(loc, name):
    if not loc or not os.path.isdir(loc):
        return ""
    try:
        files = [f for f in os.listdir(loc) if f.lower().endswith(".exe")]
    except OSError:
        return ""
    if not files:
        return ""
    low = name.lower().replace(" ", "")
    for f in files:
        if low and low in f.lower().replace(" ", ""):
            return f
    return files[0]


def scan_all_programs(cfg, force=False):
    import time as _t
    if not force and _ALL_CACHE["data"] is not None and _t.time() - _ALL_CACHE["at"] < 300:
        return _ALL_CACHE["data"]

    progs = {}
    try:
        import winreg
        for hive, sub in [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]:
            try:
                k = winreg.OpenKey(hive, sub)
            except OSError:
                continue
            i = 0
            while True:
                try:
                    key = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                try:
                    sk = winreg.OpenKey(k, key)
                except OSError:
                    continue
                vals = {}
                for f in ("DisplayName", "DisplayIcon", "InstallLocation"):
                    try:
                        vals[f], _ = winreg.QueryValueEx(sk, f)
                    except OSError:
                        vals[f] = ""
                winreg.CloseKey(sk)
                name = (vals.get("DisplayName") or "").strip()
                if not name or _PROG_EXCLUDE.search(name):
                    continue
                icon = vals.get("DisplayIcon") or ""
                exe = _exe_from_icon(icon) or _guess_exe(vals.get("InstallLocation"), name)
                loc = vals.get("InstallLocation") or ""
                if not loc and icon:
                    loc = os.path.dirname(icon.split(",")[0].strip().strip('"'))
                progs.setdefault(name, {"name": name, "exe": exe, "path": loc})
            winreg.CloseKey(k)
    except Exception:
        pass

    # 游戏平台目录
    for root in (r"D:\SteamLibrary\steamapps\common", r"E:\SteamLibrary\steamapps\common",
                 r"E:\WeGameApps\rail_apps", r"C:\Program Files\Epic Games"):
        try:
            for d in os.listdir(root):
                if not _PROG_EXCLUDE.search(d) and not d.startswith("."):
                    progs.setdefault(d, {"name": d, "exe": _guess_exe(os.path.join(root, d), d),
                                         "path": os.path.join(root, d)})
        except OSError:
            pass

    # pypinyin 可选：没装就把中文名统一归到 "#" 分组，不影响其它功能
    try:
        from pypinyin import lazy_pinyin as _lazy_pinyin
    except Exception:
        _lazy_pinyin = None

    catalog = []
    for a in cfg.get("apps", []):
        for m in a.get("match", []):
            catalog.append(m.lower())

    out = []
    for rec in progs.values():
        name = rec["name"]
        ch = name[0]
        if ch.isascii() and ch.isalpha():
            letter = ch.upper()
        elif _lazy_pinyin is not None:
            py = _lazy_pinyin(name[0])
            letter = (py[0][0].upper() if py and py[0] else "#")
        else:
            letter = "#"
        if not letter.isalpha():
            letter = "#"
        hay = ((rec.get("exe") or "") + " " + (rec.get("path") or "") + " " + name).lower()
        in_cat = any(m and m in hay for m in catalog)
        out.append({"name": name, "exe": rec.get("exe") or "", "letter": letter,
                    "path": (rec.get("path") or "")[:160], "in_catalog": in_cat})
    out.sort(key=lambda x: (x["letter"] == "#", x["letter"],
                            _lazy_pinyin(x["name"]) if _lazy_pinyin else x["name"]))
    data = {"programs": out, "count": len(out),
            "scanned_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    _ALL_CACHE["at"] = _t.time()
    _ALL_CACHE["data"] = data
    return data


# ---------------- 采集器重启 ----------------
def _pythonw():
    """找到同目录下的 pythonw.exe（无控制台窗口）；找不到就用当前解释器。"""
    exe = sys.executable or "python.exe"
    if exe.lower().endswith("python.exe"):
        cand = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(cand):
            return cand
    return exe


def restart_collector():
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | "
             "Where-Object { $_.CommandLine -like '*collector.py*' } | "
             "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
            capture_output=True, timeout=20)
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        # 打包成 exe 时没有独立采集器进程，配置改动在下次启动生效
        return
    try:
        subprocess.Popen([_pythonw(), os.path.join(BASE, "collector.py")],
                         cwd=BASE, creationflags=0x08000000, close_fds=True)
    except Exception:
        pass


# ---------------- 页面 ----------------
PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#070B10">
<title>使用看板</title>
<style>
:root{
  color-scheme:dark;
  --bg:#070B10; --surface:#0F1922; --surface2:#0B121A;
  --line:rgba(120,180,255,.14); --line-strong:rgba(120,180,255,.28);
  --text:#E8EFF7; --dim:#8FA3B8; --dim2:#6E8397;
  --accent:#6E8BFF; --accent2:#A66BFF; --warn:#F6BD16;
  --shadow:0 18px 50px -22px rgba(0,0,0,.9);
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  background:
    radial-gradient(1100px 620px at 8% -10%, rgba(166,107,255,.13), transparent 60%),
    radial-gradient(1200px 640px at 96% 8%, rgba(110,139,255,.16), transparent 62%),
    radial-gradient(900px 520px at 50% 118%, rgba(199,125,255,.08), transparent 60%),
    var(--bg);
  color:var(--text);
  font-family:"Microsoft YaHei UI","Segoe UI",system-ui,sans-serif;
  font-size:14px; line-height:1.5; min-height:100vh;
}
body::before{
  content:"";position:fixed;inset:0;pointer-events:none;z-index:0;
  background-image:linear-gradient(rgba(120,180,255,.035) 1px,transparent 1px),
                   linear-gradient(90deg,rgba(120,180,255,.035) 1px,transparent 1px);
  background-size:56px 56px;
  mask-image:radial-gradient(60% 50% at 50% 0%,#000 20%,transparent 80%);
}
.wrap{position:relative;z-index:1;max-width:1200px;margin:0 auto;padding:26px 22px 54px}
header{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;margin-bottom:22px}
h1{
  margin:0;font-size:26px;font-weight:700;letter-spacing:.5px;
  background:linear-gradient(100deg,#F3EEFF 0%,#B9C8FF 40%,#C77DFF 100%);
  -webkit-background-clip:text;background-clip:text;color:transparent;
}
.sub{color:var(--dim);font-size:12px;margin-top:6px}
.sub b{color:#B9D4EE;font-weight:600}
.hbtns{display:flex;gap:10px;align-items:center}
.icon-btn{
  width:40px;height:40px;border-radius:12px;display:grid;place-items:center;
  background:linear-gradient(160deg,#101C27,#0A1119);border:1px solid var(--line);
  color:var(--dim);cursor:pointer;transition:background-color .22s ease, border-color .22s ease, color .22s ease, transform .22s ease, box-shadow .22s ease;
  padding:0;font:inherit;line-height:1;
}
.icon-btn:hover{color:#DCEBFF;border-color:var(--line-strong);transform:translateY(-1px);
  box-shadow:0 8px 22px -12px rgba(78,161,255,.65)}
.tabs{display:flex;gap:6px;margin:0 0 20px;padding:5px;width:max-content;
  background:rgba(15,25,34,.72);border:1px solid var(--line);border-radius:14px;
  backdrop-filter:blur(10px)}
.tabrow{display:flex;align-items:center;gap:8px;margin:0 0 20px}
.tabrow .tabs{margin:0}
.daynav{display:flex;gap:6px;align-items:center}
.daynav a{width:32px;height:32px;border-radius:10px;display:flex;align-items:center;
  justify-content:center;color:#9FB3C8;text-decoration:none;font-size:15px;line-height:1;
  background:rgba(15,25,34,.72);border:1px solid var(--line);transition:background-color .2s ease, border-color .2s ease, color .2s ease}
.daynav a:hover{color:#E8F0FF;border-color:var(--line-strong);background:rgba(120,180,255,.12)}
.daynav a.today{width:auto;padding:0 11px;font-size:12px;letter-spacing:.5px}
.tab{padding:7px 18px;border-radius:10px;color:var(--dim);cursor:pointer;font-size:13px;
  transition:background-color .2s ease, color .2s ease;user-select:none;border:0;background:transparent;font:inherit}
.tab:hover{color:#CFE3F8}
.tab.on{color:#04121B;font-weight:700;
  background:linear-gradient(120deg,#6E8BFF,#A66BFF);
  box-shadow:0 8px 22px -12px rgba(150,110,255,.95)}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:18px}
.card{
  position:relative;border-radius:16px;padding:18px 20px;overflow:hidden;
  background:linear-gradient(160deg,#101B25 0%,#0A1119 100%);
  border:1px solid transparent;
  background-clip:padding-box;
  transition:transform .25s ease, box-shadow .25s ease;
}
.card::before{
  content:"";position:absolute;inset:0;border-radius:16px;padding:1px;
  background:linear-gradient(150deg,rgba(170,150,255,.46),rgba(199,125,255,.12) 46%,rgba(140,150,255,.06));
  -webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);
  -webkit-mask-composite:xor;mask-composite:exclude;pointer-events:none;
}
.card::after{content:"";position:absolute;left:18px;right:18px;top:0;height:1px;
  background:linear-gradient(90deg,transparent,rgba(160,220,255,.5),transparent)}
.card:hover{transform:translateY(-2px);box-shadow:var(--shadow)}
.card .k{font-size:12px;color:var(--dim);margin-bottom:10px;letter-spacing:.4px}
.card .v{font-size:28px;font-weight:700;letter-spacing:.3px;
  font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}
.card .v.grad{background:linear-gradient(100deg,#DCD6FF,#C77DFF);-webkit-background-clip:text;
  background-clip:text;color:transparent}
.card .s{font-size:11.5px;color:var(--dim2);margin-top:8px}
.grid{display:grid;grid-template-columns:minmax(0,1.02fr) minmax(0,1.42fr);gap:16px}
.grid.grid3{grid-template-columns:minmax(0,1fr) 382px minmax(0,1.2fr)}
@media(max-width:1000px){.cards{grid-template-columns:repeat(2,1fr)}.grid{grid-template-columns:1fr}.grid.grid3{grid-template-columns:1fr}}
@media(max-width:620px){.cards{grid-template-columns:1fr}.wrap{padding:18px 14px 40px}h1{font-size:21px}}
.panel{position:relative;border-radius:16px;padding:18px 20px;
  background:linear-gradient(165deg,rgba(17,28,38,.92),rgba(9,16,23,.96));
  border:1px solid var(--line);box-shadow:0 20px 44px -30px rgba(0,0,0,.95)}
.panel h2{margin:0 0 16px;font-size:12.5px;font-weight:600;color:var(--dim);letter-spacing:.6px}
.row{display:flex;align-items:center;gap:12px;padding:8px 8px;border-radius:10px;transition:background-color .18s ease, opacity .18s ease}
.row.sel{background:linear-gradient(90deg,rgba(110,139,255,.20),rgba(199,125,255,.07))}
.row:hover{background:rgba(120,180,255,.06)}
.row .nm{width:138px;flex:none;font-size:13px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;cursor:pointer;border:0;background:transparent;padding:0;font:inherit;text-align:left}
.row .nm:hover{color:#CFE8FF}
.tag{font-size:10px;color:#7E93A8;border:1px solid var(--line);border-radius:6px;
  padding:0 5px;margin-left:6px}
.track{flex:1;display:block;height:11px;border-radius:6px;background:rgba(120,180,255,.07);overflow:hidden}
.fill{display:block;height:100%;border-radius:6px;transition:width .7s cubic-bezier(.2,.8,.2,1)}
.val{width:84px;flex:none;text-align:right;color:var(--dim);font-size:12px;
  font-variant-numeric:tabular-nums}
.sub-list{margin:4px 0 8px 150px;border-left:1px solid var(--line);padding-left:12px}
.sub-item{display:flex;justify-content:space-between;color:#A9BDD0;font-size:12px;padding:3px 0;width:100%;border:0;background:transparent;font:inherit;text-align:left;cursor:pointer}
.timeline{display:flex;align-items:flex-end;gap:8px;height:210px;margin-top:4px}
.col{flex:1;display:flex;flex-direction:column;justify-content:flex-end;gap:0;height:100%;
  border-radius:4px;transition:opacity .2s ease, filter .2s ease}
.seg{border-radius:3px;transition:opacity .25s, filter .25s}
.seg.dim{opacity:.07;filter:grayscale(.55) brightness(.55)}
.seg.hl{filter:brightness(1.28) saturate(1.25);box-shadow:0 0 0 1.5px rgba(255,255,255,.38);position:relative;z-index:2}
.cap{font-size:10.5px;color:#6E829A;margin-top:8px;line-height:1.6}
.heat{display:grid;grid-template-columns:repeat(7,42px);gap:8px;justify-content:center}
.heat .d{width:42px;height:42px;border-radius:50%;display:flex;align-items:center;
  justify-content:center;font-size:13px;color:#93A7BC;cursor:pointer;transition:background-color .18s ease, color .18s ease;border:0;padding:0;font:inherit;background:transparent}
.heat .d:hover{color:#E8F0FF;background:rgba(120,180,255,.16)!important}
.cap b{color:#9FB3C8;font-weight:600}
.hl-lbl{font-size:9px;color:#D8E6FA;text-align:center;white-space:nowrap;margin-bottom:3px;letter-spacing:.2px}
.hours{display:flex;gap:8px;margin-top:8px;color:var(--dim2);font-size:9.5px}
.hours span{flex:1;text-align:center}
.legend{display:flex;flex-wrap:wrap;gap:14px;margin-top:14px;color:var(--dim);font-size:11px}
.legend i{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:5px}
.mode{display:inline-flex;padding:3px;border-radius:10px;background:rgba(120,180,255,.07);
  border:1px solid var(--line)}
.mode button{border:0;background:transparent;color:var(--dim);padding:4px 12px;border-radius:8px;
  font-size:11.5px;cursor:pointer;transition:background-color .2s ease, color .2s ease}
.mode button.on{background:linear-gradient(120deg,#6E8BFF,#A66BFF);color:#0B0716;font-weight:700}
.empty{color:var(--dim2);text-align:center;padding:26px 0;font-size:12.5px}
svg{display:block;width:100%;height:auto}
.axis{fill:#6A8099;font-size:10px}
footer{margin-top:26px;color:#4F6579;font-size:11px;text-align:center;letter-spacing:.3px}
/* ---------- 设置 ---------- */
.mask{position:fixed;inset:0;z-index:50;background:rgba(4,8,12,.55);backdrop-filter:blur(6px);
  display:none;align-items:center;justify-content:center;padding:24px}
.mask.on{display:flex;animation:fade .18s ease}
@keyframes fade{from{opacity:0}to{opacity:1}}
.sheet{width:min(760px,96vw);max-height:86vh;overflow:auto;border-radius:20px;position:relative;
  background:linear-gradient(165deg,rgba(22,34,46,.82),rgba(8,14,20,.88));
  backdrop-filter:blur(22px) saturate(140%);
  border:1px solid rgba(150,205,255,.22);
  box-shadow:0 40px 100px -30px rgba(0,0,0,.95), inset 0 1px 0 rgba(200,235,255,.12);
  animation:pop .22s cubic-bezier(.2,.9,.2,1);padding:22px 24px 26px}
@keyframes pop{from{opacity:0;transform:translateY(10px) scale(.985)}to{opacity:1;transform:none}}
.sheet h3{margin:0 0 4px;font-size:18px;background:linear-gradient(100deg,#F2ECFF,#C77DFF);
  -webkit-background-clip:text;background-clip:text;color:transparent}
.snote{color:var(--dim2);font-size:11.5px;margin-bottom:16px}
.sec{border-top:1px solid rgba(150,205,255,.12);padding:14px 0 4px}
.sec:first-of-type{border-top:0}
.sec h4{margin:0 0 10px;font-size:12px;color:#9FB8CE;letter-spacing:.8px;font-weight:600}
.fld{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:7px 0}
.fld .lb{font-size:13px;color:#CFE0F0}
.fld .hint{font-size:11px;color:var(--dim2);margin-top:2px}
select,input[type=text]{background:rgba(120,180,255,.07);border:1px solid var(--line);
  color:#DCEBFA;border-radius:9px;padding:6px 10px;font-size:12.5px;min-width:120px}
select option{background:#0F1922;color:#DCEBFA}
select:focus-visible,input:focus-visible{outline:2px solid #8FABFF;outline-offset:2px;border-color:rgba(150,150,255,.5)}
.btn{border:0;border-radius:10px;padding:8px 16px;font-size:12.5px;cursor:pointer;
  background:linear-gradient(120deg,#6E8BFF,#A66BFF);color:#0B0716;font-weight:700;transition:background-color .2s ease, transform .2s ease, filter .2s ease}
.btn:hover{filter:brightness(1.08);transform:translateY(-1px)}
.btn.ghost{background:rgba(120,180,255,.09);color:#BBD6F0;border:1px solid var(--line);font-weight:500}
.btn.danger{background:linear-gradient(120deg,#FF7A5C,#F6465D);color:#fff}
.nav{display:flex;align-items:center;gap:8px;cursor:pointer;padding:9px 2px;color:#CFE0F0;width:100%;background:transparent;border:0;font:inherit;text-align:left}
.nav:hover{color:#fff}
.nav .arr{margin-left:auto;color:var(--dim2)}
.wl-group{margin:6px 0 10px}
.wl-head{display:flex;align-items:center;gap:8px;font-size:12.5px;color:#BBD3E8;padding:6px 0}
.wl-head .count{color:var(--dim2);font-size:11px}
.wl-items{display:grid;grid-template-columns:repeat(auto-fill,minmax(158px,1fr));gap:4px 12px;
  padding:2px 0 6px 22px}
.wl-items label{display:flex;align-items:center;gap:7px;font-size:12px;color:#A9C0D4;cursor:pointer;white-space:nowrap;overflow:hidden}
.wltabs{display:flex;gap:6px;margin:8px 0 12px}
.wltab{padding:5px 16px;border-radius:9px;border:1px solid var(--line);color:var(--dim);cursor:pointer;font-size:12px;user-select:none}
.wltab:hover{color:#EAF3FF}
.wltab.on{background:linear-gradient(120deg,#6E8BFF,#A66BFF);color:#0B0716;font-weight:700;border-color:transparent}
.wl-sec{display:flex;align-items:center;gap:10px;margin:16px 0 8px;color:#9FB8CE;font-size:11.5px;letter-spacing:1px}
.wl-sec:before,.wl-sec:after{content:"";flex:1;height:1px;background:rgba(140,160,255,.16)}
.wl-wrap{display:flex;gap:12px;align-items:flex-start}
.wl-idx{position:sticky;top:6px;display:flex;flex-direction:column;font-size:10px;color:#6E829A;flex:none;padding-top:6px}
.wl-idx span{cursor:pointer;line-height:1.45;padding:0 4px;border-radius:4px}
.wl-idx span:hover{color:#fff;background:rgba(140,160,255,.18)}
.wl-items input{accent-color:#35D6C0}
.back{display:inline-flex;align-items:center;gap:6px;color:var(--dim);font-size:12px;
  cursor:pointer;margin-bottom:10px}
.back:hover{color:#fff}
.warn{color:#FFB86B;font-size:11.5px;margin-top:6px}
.mask2{position:fixed;inset:0;z-index:80;background:rgba(4,8,12,.62);backdrop-filter:blur(8px);
  display:none;align-items:center;justify-content:center;padding:24px}
.mask2.on{display:flex;animation:fade .18s ease}
.sheet2{width:min(820px,96vw);max-height:84vh;overflow:auto;border-radius:20px;padding:22px 24px 24px;
  background:linear-gradient(165deg,rgba(24,34,52,.92),rgba(9,14,24,.94));
  backdrop-filter:blur(24px) saturate(150%);
  border:1px solid rgba(160,170,255,.22);
  box-shadow:0 40px 110px -30px rgba(0,0,0,.95), inset 0 1px 0 rgba(210,220,255,.14);
  animation:pop .22s cubic-bezier(.2,.9,.2,1)}
.sheet2 h3{margin:0 0 6px;font-size:18px;background:linear-gradient(100deg,#EAF2FF,#C9A5FF);
  -webkit-background-clip:text;background-clip:text;color:transparent}
.comp-item{border-radius:14px;padding:14px 16px;margin:10px 0;
  background:linear-gradient(160deg,rgba(120,140,255,.10),rgba(20,26,40,.35));
  border:1px solid rgba(140,160,255,.16)}
.comp-item.def{border-color:rgba(180,150,255,.45);box-shadow:0 0 0 1px rgba(180,150,255,.18) inset}
.comp-head{display:flex;align-items:baseline;gap:10px;margin-bottom:6px}
.comp-head b{font-size:14px;color:#E8EFF7}
.comp-head .brief{font-size:12px;color:#9FB3C8}
.comp-badge{font-size:10px;padding:1px 7px;border-radius:8px;background:linear-gradient(120deg,#6E8BFF,#A66BFF);color:#0B0716;font-weight:700}
.comp-row{font-size:11.5px;color:#B9C8DA;line-height:1.75}
.comp-row span.k{color:#7E93A8;display:inline-block;min-width:54px}
.comp-ex{font-size:11.5px;color:#CFD8E3;background:rgba(0,0,0,.22);border-radius:8px;
  padding:6px 10px;margin-top:6px;font-family:Consolas,monospace;white-space:pre-wrap}
.comp-na{font-size:11px;color:#7A8494;margin-top:4px}
.sec.foot{position:sticky;bottom:-26px;display:flex;justify-content:flex-end;gap:10px;
  padding:14px 0 8px;background:linear-gradient(180deg,rgba(10,17,25,0),rgba(10,17,25,.96) 40%)}
:focus-visible{outline:2px solid #8FABFF;outline-offset:2px}
.skip{position:absolute;left:-9999px;top:8px;padding:8px 14px;background:#16232f;color:#E8EFF7;z-index:9999;border-radius:8px;font-size:12.5px;text-decoration:none}
.skip:focus{left:12px}
button,a{touch-action:manipulation}
.sheet,.sheet2{overscroll-behavior:contain}
@media (prefers-reduced-motion: reduce){*,*::before,*::after{animation-duration:.001ms!important;animation-iteration-count:1!important;transition-duration:.001ms!important;scroll-behavior:auto!important}}
</style></head><body>
<a class="skip" href="#cards">跳到内容</a>
<div class="wrap">
  <header>
    <div>
      <h1>使用看板</h1>
      <div class="sub">生成于 <b>__GENERATED__</b> &nbsp;·&nbsp; 当前：<b>__CURRENT__</b>
        &nbsp;·&nbsp; __DETAIL_NOTE__</div>
    </div>
    <div class="hbtns">
      <button type="button" class="icon-btn" id="refresh" title="刷新" aria-label="刷新">⟳</button>
      <button type="button" class="icon-btn" id="gear" title="设置" aria-label="设置">⚙</button>
    </div>
  </header>
  <div class="tabrow" id="tabrow">
    <div class="tabs" id="tabs" role="tablist" aria-label="时间范围"></div>
    <div class="daynav" id="dayNav"></div>
  </div>
  <div class="cards" id="cards"></div>
  <div class="grid" id="mainGrid">
    <div class="panel"><h2 id="appsTitle">应用排行</h2><div id="apps"></div></div>
    <div class="panel">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <h2 style="margin:0" id="chartTitle">24 小时时间轴</h2>
        <div class="mode" id="mode">
          <button data-m="stack">堆叠</button><button data-m="hl">高亮</button>
        </div>
      </div>
      <div id="chart"></div>
      <div class="legend" id="legend"></div>
    </div>
    <div class="panel" id="panel3" style="display:none">
      <h2 style="margin:0 0 12px" id="chartTitle3">当月每日时长（点柱看当天）</h2>
      <div id="chart3"></div>
    </div>
  </div>
  <footer>ScreenTime · 只统计前台窗口 · 空闲 / 锁屏 / 后台不计 · 详细 7 天后压缩（保留标题）</footer>
</div>

<div class="mask2" id="compMask" role="dialog" aria-modal="true" aria-label="压缩方案说明">
  <div class="sheet2" id="compSheet">
    <h3>压缩方案说明</h3>
    <div class="snote">7 天前的详细记录会按下面选中的方案压缩；数字是「一年的压缩数据量」估算，实际取决于使用强度</div>
    <div id="compBody"></div>
    <div style="display:flex;justify-content:flex-end;margin-top:12px">
      <button class="btn" id="compClose">知道了</button>
    </div>
  </div>
</div>
<div class="mask" id="mask" role="dialog" aria-modal="true" aria-label="设置">
  <div class="sheet" id="sheet">
    <h3>设置</h3>
    <div class="snote">所有改动保存后立即生效（采集器会自动重启）</div>
    <div id="settingsBody"></div>
  </div>
</div>
<script>
const DATA=__DATA__;
const CFG=__CONFIG__;
const PALETTE=__PALETTE__;
const TABS=[["today","今日"],["week","本周"],["month","本月"],["year","本年"]];
let active=DATA.defaultTab||"today", mode=DATA.settings.timeline_mode||"stack", selected=null;
let wlDraft=null;

function fmt(s){s=Math.round(s||0);if(s<60)return s+" 秒";const m=Math.round(s/60);
  if(m<60)return m+" 分钟";const h=Math.floor(m/60);return h+" 小时"+(m%60?" "+(m%60)+" 分":"");}
function esc(s){return String(s||"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function colorOf(name){
  let h=0;for(const ch of name)h=(h*31+ch.charCodeAt(0))>>>0;
  return PALETTE[h%PALETTE.length];
}
function grad(c){return "linear-gradient(90deg,"+c+", "+c+"B3)";}

function selectTab(k){
  if(k===active)return;
  // 在「某天/某月」视图里点「今日」，回到今天而不是继续显示那个日期
  const qp=new URLSearchParams(location.search);
  if(k==="today"&&(qp.get("date")||qp.get("month")||qp.get("app"))){location.href="/";return;}
  active=k;selected=null;tabs();render();
  const on=document.querySelector('#tabs .tab.on'); if(on)on.focus();
}
function tabs(){
  const t=document.getElementById("tabs");
  t.innerHTML=TABS.map(([k,l])=>'<button type="button" class="tab'+(k===active?' on':'')+'" role="tab" aria-selected="'+(k===active?'true':'false')+'" data-k="'+k+'">'+l+'</button>').join("");
  t.querySelectorAll(".tab").forEach(e=>{
    e.onclick=()=>selectTab(e.dataset.k);
    e.onkeydown=(ev)=>{
      const ks=[...t.querySelectorAll(".tab")].map(x=>x.dataset.k);
      let i=ks.indexOf(e.dataset.k);
      if(ev.key==="ArrowRight"){i=(i+1)%ks.length;}
      else if(ev.key==="ArrowLeft"){i=(i-1+ks.length)%ks.length;}
      else if(ev.key==="Home"){i=0;}
      else if(ev.key==="End"){i=ks.length-1;}
      else return;
      ev.preventDefault();
      selectTab(ks[i]);
    };
  });
  dayNav();
}
function shiftDay(s,delta){
  const [y,m,d]=String(s).split("-").map(Number);
  const t=new Date(y,m-1,d+delta);
  return t.getFullYear()+"-"+String(t.getMonth()+1).padStart(2,"0")+"-"+String(t.getDate()).padStart(2,"0");
}
function dayNav(){
  const nav=document.getElementById("dayNav");
  if(!nav)return;
  const today=(DATA.generated||"").slice(0,10);
  const shown=(DATA.periods.today||{}).label||today;
  if(active!=="today"||!today){nav.innerHTML="";nav.style.display="none";return;}
  nav.style.display="flex";
  const prev=shiftDay(shown,-1), next=shiftDay(shown,1);
  const href=d=>(d===today?"/":"/?date="+d);
  let h='<a href="'+href(prev)+'" title="前一天 '+prev+'" aria-label="前一天 '+prev+'">‹</a>';
  if(shown<today){
    h+='<a href="'+href(next)+'" title="后一天 '+next+'" aria-label="后一天 '+next+'">›</a>';
    h+='<a class="today" href="/" title="回到今天" aria-label="回到今天">今日</a>';
  }
  nav.innerHTML=h;
}
function cards(p){
  const d=DATA.periods;
  const cur=DATA.current;
  let c="";
  if(active==="today"){
    c+='<div class="card"><div class="k">今日使用</div><div class="v grad">'+fmt(p.total)+'</div><div class="s">'+p.label+'</div></div>'+
       '<div class="card"><div class="k">应用数</div><div class="v">'+p.apps.length+'</div><div class="s">有前台使用的应用</div></div>'+
       '<div class="card"><div class="k">当前</div><div class="v" style="font-size:18px">'+esc(cur.app||"—")+'</div><div class="s">'+esc(cur.title||"")+' '+esc(cur.at||"")+'</div></div>'+
       '<div class="card"><div class="k">本周合计</div><div class="v">'+fmt(d.week.total)+'</div><div class="s">'+esc(d.week.label)+'</div></div>';
  }else{
    const diff=(p.prev_total!==undefined&&p.prev_total>0)?((p.total-p.prev_total)/p.prev_total*100):null;
    c+='<div class="card"><div class="k">'+esc(p.label)+' 合计</div><div class="v grad">'+fmt(p.total)+'</div><div class="s">'+esc(p.label)+'</div></div>'+
       '<div class="card"><div class="k">应用数</div><div class="v">'+p.apps.length+'</div><div class="s">有前台使用的应用</div></div>';
    if(diff!==null)c+='<div class="card"><div class="k">环比上周</div><div class="v" style="color:'+(diff>=0?'var(--warn)':'#5AD8A6')+'">'+(diff>=0?'+':'')+diff.toFixed(1)+'%</div><div class="s">上周 '+fmt(p.prev_total)+'</div></div>';
    else c+='<div class="card"><div class="k">日均</div><div class="v">'+fmt(p.total/(active==="year"?365:30))+'</div><div class="s">按周期估算</div></div>';
    c+='<div class="card"><div class="k">当前</div><div class="v" style="font-size:18px">'+esc(cur.app||"—")+'</div><div class="s">'+esc(cur.at||"")+'</div></div>';
  }
  return c;
}
function appList(apps){
  if(!apps.length)return '<div class="empty">这个周期还没有数据</div>';
  const max=apps[0].sec||1;
  return apps.map(a=>{
    const c=colorOf(a.name), pct=Math.max(1.5,a.sec/max*100);
    const sel=selected===a.name?" sel":"";
    const dimRow=(selected&&selected!==a.name)?' style="opacity:.45"':'';
    let h='<div class="row'+sel+'"'+dimRow+' data-app="'+esc(a.name)+'">'+
      '<button type="button" class="nm" aria-expanded="'+(selected===a.name?'true':'false')+'">'+esc(a.name)+'<span class="tag">'+esc(a.cat||"应用")+'</span></button>'+
      '<span class="track"><span class="fill" style="width:'+pct+'%;background:'+c+'"></span></span>'+
      '<span class="val">'+fmt(a.sec)+'</span></div>';
    if(selected===a.name&&a.titles&&a.titles.length){
      h+='<div class="sub-list">'+a.titles.map(t=>
        '<button type="button" class="sub-item" data-open-title="'+esc(a.name)+'||'+esc(t[0]||"")+'" style="cursor:pointer">'+
        '<span>'+esc(t[0]||"(未识别)")+'</span><span>'+fmt(t[1])+'</span></button>').join("")+'</div>';
    }
    return h;
  }).join("");
}
function groupStats(list){
  if(!list||!list.length) return "";
  const total=list.reduce((s,x)=>s+(x.sec||0),0)||1;
  const max=Math.max.apply(null,list.map(x=>x.sec||1).concat([1]));
  const lbl={today:"今日",week:"本周",month:"本月",year:"本年"}[active]||"";
  return '<div style="margin-top:16px;padding-top:12px;border-top:1px solid rgba(120,180,255,.12)">'+
    '<div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:9px">'+
      '<div style="font-size:12px;color:#8FA3B8;font-weight:600;letter-spacing:.3px">分组统计 · '+lbl+'</div>'+
      '<div style="font-size:10.5px;color:#6E8397">合计 '+fmt(total)+'</div>'+
    '</div>'+
    list.slice(0,8).map((g,i)=>{
      const w=Math.max(3,(g.sec||0)/max*100);
      const c=PALETTE[i%PALETTE.length];
      return '<div style="display:flex;align-items:center;gap:8px;margin:5px 0">'+
        '<div style="width:76px;font-size:11.5px;color:#A9C0D4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="'+esc(g.name)+'">'+esc(g.name)+'</div>'+
        '<div style="flex:1;height:6px;border-radius:3px;background:rgba(120,180,255,.08);overflow:hidden">'+
          '<div style="width:'+w+'%;height:100%;border-radius:3px;background:'+c+'"></div></div>'+
        '<div style="width:74px;text-align:right;font-size:11px;color:#9FB3C8">'+fmt(g.sec||0)+'</div>'+
        '<div style="width:32px;text-align:right;font-size:10.5px;color:#6E8397">'+Math.round((g.sec||0)/total*100)+'%</div>'+
      '</div>';
    }).join("")+'</div>';
}
function timeline(p){
  const hours=p.hours||[];
  const max=Math.max(1,...hours.map(segs=>segs.reduce((s,x)=>s+x[1],0)));
  let html='<div class="timeline">';
  for(let h=0;h<24;h++){
    const segs=(hours[h]||[]);
    let inner="";
    let lbl="";
    if(mode==="hl"&&selected){
      const hit=segs.find(x=>x[0]===selected);
      if(hit&&hit[1]>=30){ lbl='<div class="hl-lbl">'+Math.round(hit[1]/60)+'m</div>'; }
    } else if(mode==="stack"){
      const tot=segs.reduce((x,y)=>x+y[1],0);
      if(tot>=60){ lbl='<div class="hl-lbl">'+Math.round(tot/60)+'m</div>'; }
    }
    segs.forEach(([app,sec],si)=>{
      const hh=Math.max(3,sec/max*195), c=colorOf(app);
      const dim=(mode==="hl"&&selected&&selected!==app)?" dim":"";
      const lit=(mode==="hl"&&selected===app)?" hl":((mode==="hl"&&selected)?dim:"");
      const radius=(si===0)?"6px 6px 0 0":"0";
      inner+='<div class="seg'+lit+'" style="height:'+hh.toFixed(1)+'px;border-radius:'+radius+';background:'+c+'" title="'+esc(app)+' '+fmt(sec)+'"></div>';
    });
    html+='<div class="col" data-h="'+h+'">'+lbl+inner+'</div>';
  }
  html+='</div><div class="hours">';
  for(let h=0;h<24;h++)html+='<span>'+(h%2===0?h:"")+'</span>';
  html+='</div>';
  const used={};
  hours.forEach(segs=>segs.forEach(([a,s])=>used[a]=(used[a]||0)+s));
  const top=Object.entries(used).sort((a,b)=>b[1]-a[1]).slice(0,6);
  html+='<div class="cap">横轴：<b>0–23 点</b>　纵轴：<b>该小时的使用时长</b>　·　每根柱子代表一个小时</div>';
  html+='<div class="legend">'+top.map(([a,s])=>'<span><i style="background:'+colorOf(a)+'"></i>'+esc(a)+'</span>').join("")+'</div>';
  return html;
}
function sessionsPanel(p){
  if(active!=="today"||!selected)return "";
  const list=(p.sessions||[]).filter(x=>x.app===selected);
  if(!list.length)return "";
  return '<div class="panel" style="margin-top:16px"><h2>'+esc(selected)+' 的会话（今天）</h2>'+
    list.map(x=>'<div class="sub-item"><span>'+esc(x.start)+' – '+esc(x.end)+(x.title?' · '+esc(x.title):'')+'</span><span>'+fmt(x.sec)+'</span></div>').join("")+
    '</div>';
}
function cols(labels,values,color,height,opts){
  opts=opts||{};
  const W=opts.w||1000,H=height||230,pad=30,bw=W/Math.max(labels.length,1);
  const max=Math.max.apply(null,values.concat([1]));
  const useMin=max<7200;
  const tick=function(v){return useMin?(Math.round(v/60)+" 分"):((v/3600).toFixed(1)+" h");};
  let s='<svg viewBox="0 0 '+W+' '+H+'"><defs><linearGradient id="g1" x1="0" y1="0" x2="0" y2="1">'+
    '<stop offset="0%" stop-color="'+color+'" stop-opacity=".95"/><stop offset="100%" stop-color="'+color+'" stop-opacity=".28"/>'+
    '</linearGradient></defs>';
  for(let i=0;i<=4;i++){const y=pad+(H-pad*2)*(i/4);
    s+='<line x1="'+pad+'" y1="'+y+'" x2="'+(W-6)+'" y2="'+y+'" stroke="rgba(120,180,255,.10)"/>';
    s+='<text class="axis" x="2" y="'+(y+3)+'">'+tick(max*(4-i)/4)+'</text>';}
  values.forEach((v,i)=>{const h2=(v/max)*(H-pad*2),x=pad+i*bw+bw*0.16,y=H-pad-h2;
    const dt=(opts.dates&&opts.dates[i])?String(opts.dates[i]):"";
    s+='<rect x="'+x+'" y="'+y+'" width="'+(bw*0.68)+'" height="'+Math.max(h2,0)+'" rx="5" fill="url(#g1)">'+
       '<title>'+(labels[i]!==undefined?esc(String(labels[i])):"")+'：'+fmt(v)+'</title></rect>';
    if(labels[i]!==undefined&&(labels.length<=12||i%3===0))
      s+='<text class="axis" x="'+(x+bw*0.34)+'" y="'+(H-pad+14)+'" text-anchor="middle">'+esc(labels[i])+'</text>';
    if(dt)
      s+='<rect data-d="'+esc(dt)+'" x="'+(pad+i*bw)+'" y="'+pad+'" width="'+bw+'" height="'+(H-pad*2)+'" fill="rgba(0,0,0,0)" style="cursor:pointer">'+
         '<title>'+esc(labels[i])+'：'+fmt(v)+'　点击查看当天明细</title></rect>';});
  s+='</svg>';
  const _clk=(opts.dates&&opts.dates.some(x=>x))?'　·　<b>点柱看当天明细</b>':'';
  s+='<div class="cap">'+(opts.short
     ? '悬停看数值'+_clk
     : '横轴：<b>'+esc(opts.xLabel||"日期")+'</b>　纵轴：<b>使用时长（'+(useMin?"分钟":"小时")+'）</b>　·　鼠标悬停可看数值'+_clk)+'</div>';
  return s;
}
function heat(series,y,m){
  const first=new Date(y,m-1,1),days=new Date(y,m,0).getDate(),pad0=(first.getDay()+6)%7;
  const map={};series.forEach(([d,v])=>map[d]=v);
  const max=Math.max.apply(null,Object.values(map).concat([1]));
  const nm=["一","二","三","四","五","六","日"];
  let h='<div class="heat">'+nm.map(x=>'<div class="axis" style="text-align:center">'+x+'</div>').join("");
  for(let i=0;i<pad0;i++)h+='<div></div>';
  for(let d=1;d<=days;d++){const v=map[d]||0,a=v/max;
    h+='<button type="button" class="d" data-d="'+d+'" title="'+d+'日 '+fmt(v)+'" aria-label="'+d+'日 '+fmt(v)+'"'+
      (v?' style="background:linear-gradient(160deg, rgba(110,139,255,'+(0.18+a*0.72)+'), rgba(199,125,255,'+(0.10+a*0.55)+'));color:#E6EEFF;font-weight:600"':'')+'>'+d+'</button>';}
  return h+'</div>';
}
function renderFocus(){
  const f=DATA.focus;
  if(!document.getElementById("_bk")){
    const _h=document.createElement("a");
    _h.id="_bk"; _h.textContent="← 返回当前"; _h.href="/";
    _h.style.cssText="color:#9FB3C8;font-size:12px;text-decoration:none;padding:0 8px;align-self:center";
    document.querySelector("header .hbtns").prepend(_h);
  }
  document.getElementById("tabrow").style.display="none";
  document.getElementById("appsTitle").textContent="会话记录（最近 40 条）";
  document.getElementById("cards").innerHTML=
    '<div class="card"><div class="k">'+esc(f.app)+' · 合计</div><div class="v grad">'+fmt(f.total)+'</div><div class="s">'+esc(f.title||"(未识别)")+'</div></div>'+
    '<div class="card"><div class="k">统计范围</div><div class="v" style="font-size:20px">'+esc(f.label)+'</div><div class="s">'+(f.range==="year"?"按月":f.range==="week"?"本周":"本月")+'</div></div>'+
    '<div class="card"><div class="k">会话数</div><div class="v">'+f.sessions.length+'</div><div class="s">最近记录（仅 7 天内）</div></div>';
  const base='/?app='+encodeURIComponent(f.app)+'&title='+encodeURIComponent(f.title||"")+'&range=';
  const rngs=[["week","本周"],["month","本月"],["year","本年"]];
  document.getElementById("cards").innerHTML+='<div class="card"><div class="k">统计范围</div><div class="s" style="font-size:13px;line-height:2">'+
    rngs.map(function(r){ return '<a href="'+base+r[0]+'" style="color:'+(r[0]===f.range?'#C9A5FF':'#9FB3C8')+';text-decoration:none;margin-right:14px;font-weight:'+(r[0]===f.range?'700':'400')+'">'+r[1]+'</a>'; }).join("")+
    '</div></div>';
  const rows=(f.sessions||[]).map(x=>'<div class="sub-item"><span>'+esc(x.start)+' → '+esc(x.end)+'</span><span>'+fmt(x.sec)+'</span></div>').join("");
  document.getElementById("apps").innerHTML=rows||'<div class="empty">没有近期会话（可能已被压缩）</div>';
  const _max=Math.max.apply(null,f.series.concat([1]));
  const _mi=f.series.indexOf(_max);
  const _pl=(f.labels[_mi]||"");
  let _peak="—";
  if(f.series[_mi]){
    const _v=fmt(f.series[_mi]);
    if(f.range==="year") _peak=f.label+" 年 "+_pl+" 月（"+_v+"）";
    else if(f.range==="month") _peak=f.label+"-"+String(_pl).padStart(2,"0")+"（"+_v+"）";
    else _peak=_pl+"（"+_v+"）";
  }
  document.getElementById("chart").innerHTML=
    '<div class="cap" style="margin:0 0 8px">统计范围：<b>'+esc(f.label)+'</b>　合计：<b>'+fmt(f.total)+
    '</b>　最高：<b>'+esc(_peak)+'</b></div>'+
    cols(f.labels,f.series,"#A66BFF",240,{xLabel:(f.range==="year"?"月份":"日期（日）")});
  const ct=document.getElementById("chartTitle");
  if(ct)ct.textContent=esc(f.app)+" · "+esc(f.title||"")+" 趋势";
  document.getElementById("mode").style.display="none";
  document.getElementById("legend").innerHTML="";
}
function render(){
  if(DATA.focus){ renderFocus(); return; }
  const p=DATA.periods[active];
  document.getElementById("cards").innerHTML=cards(p);
  document.getElementById("apps").innerHTML=appList(p.apps)+groupStats(p.groups);
  document.getElementById("apps").querySelectorAll(".row").forEach(r=>{
    r.querySelector(".nm").onclick=()=>{selected=(selected===r.dataset.app)?null:r.dataset.app;render();};
  });
  document.getElementById("apps").querySelectorAll("[data-open-title]").forEach(el=>{
    el.onclick=(e)=>{ e.stopPropagation();
      const [ap,tt]=(el.dataset.openTitle||"").split("||");
      location.href='/?app='+encodeURIComponent(ap)+'&title='+encodeURIComponent(tt)+'&range='+(active==="today"?"month":active);
    };
  });
  let ch="", ch3="";
  if(active==="today"||active==="week"){
    ch=(active==="today")?timeline(p):cols(p.labels,p.series,"#6E8BFF",230,{xLabel:"日期（月-日）",dates:p.dates});
  }else if(active==="month"){
    const [y,m]=p.label.split("-").map(Number);
    ch=heat(p.series,y,m)+'<div class="cap">颜色越深表示当天用得越久 · 点日期可看当天明细</div>';
    ch3=cols(p.series.map(s=>String(s[0])), p.series.map(s=>s[1]), "#6E8BFF", 300,
             {xLabel:"日期", w:420, short:true, dates:p.series.map(s=>p.label+"-"+String(s[0]).padStart(2,"0"))});
  }else{
    ch=cols(p.series.map(s=>s[0]+" 月"),p.series.map(s=>s[1]),"#6E8BFF",240,{xLabel:"月份"});
  }
  const _titles={today:"24 小时时间轴",week:"每天使用时长（点柱看当天）",month:"日历（点日期看当天）",year:"月度分布（点柱看当月）"};
  const _ct=document.getElementById("chartTitle");
  if(_ct){
    let _t=_titles[active]||"";
    if(active==="today"&&selected&&mode==="hl"){
      const _a=(p.apps||[]).find(x=>x.name===selected);
      if(_a)_t=selected+" · 今日 "+fmt(_a.sec);
    }
    _ct.textContent=_t;
  }
  document.getElementById("chart").innerHTML=ch;
  // 本月视图第三栏：当月每日柱状图
  const _isMonth=(active==="month");
  document.getElementById("mainGrid").classList.toggle("grid3",_isMonth);
  document.getElementById("panel3").style.display=_isMonth?"":"none";
  const _c3=document.getElementById("chart3");
  _c3.innerHTML=ch3;
  if(_isMonth){
    _c3.querySelectorAll("[data-d]").forEach(el=>{
      el.onclick=()=>{location.href='/?date='+el.dataset.d;};
    });
  }
  if(active==="month"){
    const parts=(p.label||"").split("-").map(Number);
    document.querySelectorAll('#chart [data-d]').forEach(el=>{
      el.onclick=()=>{location.href='/?date='+parts[0]+'-'+String(parts[1]).padStart(2,'0')+'-'+String(el.dataset.d).padStart(2,'0');};
    });
  }
  if(active==="week"){
    document.querySelectorAll('#chart [data-d]').forEach(el=>{
      el.onclick=()=>{location.href='/?date='+el.dataset.d;};
    });
  }
  if(active==="year"){
    const rects=[...document.querySelectorAll('#chart svg rect')];
    rects.forEach((r,i)=>{ if(i<12){ r.style.cursor='pointer';
      r.onclick=()=>{location.href='/?month='+p.label+'-'+String(i+1).padStart(2,'0');}; }});
  }
  document.getElementById("mode").style.display=(active==="today")?"inline-flex":"none";
  document.getElementById("mode").querySelectorAll("button").forEach(b=>{
    b.classList.toggle("on",b.dataset.m===mode);
    b.setAttribute("aria-pressed", String(b.dataset.m===mode));
    b.onclick=()=>{mode=b.dataset.m;DATA.settings.timeline_mode=mode;render();};
  });
  const sp=sessionsPanel(p);
  const grid=document.querySelector(".grid");
  let extra=document.getElementById("sess");
  if(!extra){extra=document.createElement("div");extra.id="sess";grid.parentNode.appendChild(extra);}
  extra.innerHTML=sp;
}

/* ---------------- 设置 ---------------- */
function groupsFromCfg(cfg){
  const g={};
  (cfg.apps||[]).forEach(a=>{const c=a.cat||"其他";g[c]=g[c]||[];g[c].push(a);});
  return g;
}
let _lastFocus=null;
function openSettings(){
  _lastFocus=document.activeElement;
  wlDraft=JSON.parse(JSON.stringify(CFG));
  document.getElementById("mask").classList.add("on");
  renderSettings();
}
function closeSettings(){document.getElementById("mask").classList.remove("on");
  if(_lastFocus&&_lastFocus.focus)_lastFocus.focus();}
function renderSettings(){
  const s=DATA.settings;
  const body=document.getElementById("settingsBody");
  body.innerHTML=
   '<div class="sec"><h4>记录</h4>'+
    '<div class="fld"><div><div class="lb">采样间隔</div><div class="hint">越小越准，开销越大</div></div>'+
     '<select id="setPoll" aria-label="采样间隔">'+[1,2,3,5].map(v=>'<option value="'+v+'"'+(v==s.poll?" selected":"")+'>'+v+' 秒</option>').join("")+'</select></div>'+
    '<div class="fld"><div><div class="lb">空闲判定</div><div class="hint">超过该时长无操作则暂停计时</div></div>'+
     '<select id="setIdle" aria-label="空闲判定">'+[60,120,180,300].map(v=>'<option value="'+v+'"'+(v==s.idle?" selected":"")+'>'+(v/60)+' 分钟</option>').join("")+'</select></div>'+
    '<div class="fld"><div><div class="lb">保存间隔</div><div class="hint">写盘频率，30 秒足够</div></div>'+
     '<select id="setCp" aria-label="保存间隔">'+[15,30,60,120].map(v=>'<option value="'+v+'"'+(v==s.checkpoint?" selected":"")+'>'+v+' 秒</option>').join("")+'</select></div>'+
    '<div class="fld"><div><div class="lb">记录窗口标题</div><div class="hint">用于微信对话框 / DSH 项目明细</div></div>'+
     '<select id="setTitle" aria-label="记录窗口标题"><option value="1"'+(s.record_title?" selected":"")+'>开启</option><option value="0"'+(!s.record_title?" selected":"")+'>关闭</option></select></div>'+
    '<div class="fld"><div><div class="lb">全屏豁免</div><div class="hint">全屏时即使长时间不动鼠标也继续计时（游戏/视频）</div></div>'+
     '<select id="setFs" aria-label="全屏豁免"><option value="1"'+(s.fullscreen_exempt?" selected":"")+'>开启</option><option value="0"'+(!s.fullscreen_exempt?" selected":"")+'>关闭</option></select></div>'+
   '</div>'+
   '<div class="sec"><h4>白名单</h4><button type="button" class="nav" id="openWl" aria-label="选择要记录的应用"><span>选择要记录的应用</span><span class="arr" aria-hidden="true">›</span></button>'+
    '<div class="hint">默认记录游戏/社交/办公/浏览器/影音/工具；点击进入可逐项勾选</div></div>'+
   '<div class="sec"><h4>压缩</h4>'+
    '<div class="fld"><div><div class="lb">压缩方案</div><div class="hint">A 最小 · B 加标题 · C 加时段 · D 全部</div></div>'+
     '<select id="setComp" aria-label="压缩方案">'+["A","B","C","D"].map(v=>'<option value="'+v+'"'+(v==s.compression?" selected":"")+'>'+v+'</option>').join("")+'</select></div>'+
    '<div class="fld"><div><div class="lb">方案说明</div><div class="hint">各方案保留什么、占用多大、举例</div></div>'+
     '<button class="btn ghost" id="openComp" style="padding:5px 12px;font-size:12px">查看说明</button></div>'+
    '<div class="fld"><div><div class="lb">详细保留</div><div class="hint">超过该天数自动压缩</div></div>'+
     '<select id="setRetain" aria-label="详细保留天数">'+[3,7,14,30].map(v=>'<option value="'+v+'"'+(v==s.retain_days?" selected":"")+'>'+v+' 天</option>').join("")+'</select></div></div>'+
   '<div class="sec"><h4>示例数据</h4>'+
    '<div class="fld"><div><div class="lb">示例数据预览</div><div class="hint">'+
    (DATA.sample?'当前显示示例数据，真实数据已临时隐藏':'生成一套预设数据，用来预览看板效果')+'</div></div>'+
    '<button class="btn '+(DATA.sample?'danger':'ghost')+'" id="demoBtn">'+(DATA.sample?'清除示例数据':'生成示例数据')+'</button></div></div>'+
   '<div class="sec"><h4>清除数据</h4>'+
    '<div class="fld"><div><div class="lb">删除范围</div><div class="hint">只删汇总，详细由压缩自动处理</div></div>'+
     '<select id="setClear" aria-label="删除范围"><option value="">选择范围</option><option value="6m">6 个月前</option><option value="1y">1 年前</option><option value="2y">2 年前</option><option value="3y">3 年前</option><option value="all">清除全部数据</option></select></div>'+
    '<div class="fld"><div></div><button class="btn danger" id="doClear">执行</button></div></div>'+
   '<div class="sec foot">'+
    '<button class="btn ghost" id="cancel">取消</button><button class="btn" id="save">保存</button></div>';

  document.getElementById("cancel").onclick=closeSettings;
  document.getElementById("openWl").onclick=()=>{WL_TAB="added";SCAN=null;ALLP=null;UNMATCHED=null;RENAMES={};loadWhitelist(false);};
  const _oc=document.getElementById("openComp");
  if(_oc)_oc.onclick=openCompInfo;
  document.getElementById("save").onclick=saveSettings;
  document.getElementById("doClear").onclick=doClear;
  const _db=document.getElementById("demoBtn");
  if(_db)_db.onclick=async()=>{
    const r=await fetch("/api/demo",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
    if(r.ok){closeSettings();setTimeout(()=>location.reload(),200);}else alert("操作失败");
  };
}
let SCAN=null, ALLP=null, UNMATCHED=null, RENAMES={}, WL_TAB="added";
async function ensureScan(force){
  if(!SCAN||force){
    try{ SCAN=await (await fetch("/api/scan"+(force?"?force=1":""))).json(); }
    catch(e){ SCAN={detected:{},installed_count:0,total:0,scanned_at:"扫描失败"}; }
  }
}
async function ensureAll(force){
  if(!ALLP||force){
    try{ ALLP=await (await fetch("/api/all"+(force?"?force=1":""))).json(); }
    catch(e){ ALLP={programs:[],count:0,scanned_at:"扫描失败"}; }
  }
}
async function ensureUnmatched(force){
  if(!UNMATCHED||force){
    try{ UNMATCHED=await (await fetch("/api/unmatched"+(force?"?t="+Date.now():""))).json(); }
    catch(e){ UNMATCHED={items:[],count:0}; }
  }
}
function addToWhitelistFromUnmatched(it){
  const key=String(it.exe||it.path||"").toLowerCase();
  const name=String(it.exe||"").replace(/\.exe$/i,"") || "自定义程序";
  let cus=wlDraft.apps.find(a=>a.name===name);
  if(cus){
    cus.enabled=true;
    cus.match=cus.match||[];
    if(key&&!cus.match.includes(key)) cus.match.push(key);
  } else {
    wlDraft.apps.push({name:name, cat:"自定义", enabled:true, detail:false, match:[key]});
  }
}
/* ---------- 右键菜单 ---------- */
let _ctx=null;
function closeCtx(){ if(_ctx){ _ctx.remove(); _ctx=null; } }
function showCtx(ev, items){
  closeCtx();
  const d=document.createElement("div");
  d.style.cssText="position:fixed;z-index:9999;min-width:140px;padding:5px;border-radius:10px;"+
    "background:linear-gradient(160deg,#16232f,#0d151d);border:1px solid rgba(120,180,255,.22);"+
    "box-shadow:0 16px 40px -18px rgba(0,0,0,.9);font-size:12.5px;color:#D6E4F3";
  d.innerHTML=items.map((it,i)=>'<div data-ci="'+i+'" style="padding:6px 10px;border-radius:7px;cursor:pointer'+
    (it.danger?';color:#FF9AA2':'')+'">'+esc(it.label)+'</div>').join("");
  document.body.appendChild(d);
  const r=d.getBoundingClientRect();
  d.style.left=Math.min(ev.clientX, window.innerWidth-r.width-8)+"px";
  d.style.top=Math.min(ev.clientY, window.innerHeight-r.height-8)+"px";
  d.querySelectorAll("[data-ci]").forEach(el=>{
    el.onmouseenter=()=>el.style.background="rgba(120,180,255,.14)";
    el.onmouseleave=()=>el.style.background="transparent";
    el.onclick=(e)=>{ e.stopPropagation(); const it=items[+el.dataset.ci]; closeCtx(); if(it&&it.fn) it.fn(); };
  });
  _ctx=d;
}
document.addEventListener("click", closeCtx);
document.addEventListener("keydown", e=>{
  if(e.key!=="Escape") return;
  closeCtx();
  const cm=document.getElementById("compMask");
  if(cm&&cm.classList.contains("on")){cm.classList.remove("on");return;}
  const mk=document.getElementById("mask");
  if(mk&&mk.classList.contains("on")) closeSettings();
});
function renameApp(oldName){
  const app=wlDraft.apps.find(a=>a.name===oldName);
  if(!app) return;
  const nn=prompt("重命名「"+oldName+"」\n\n只改显示名，匹配规则不变。\n保存时会把历史记录里的旧名字一起改过来。", oldName);
  if(nn===null) return;
  const t=nn.trim();
  if(!t||t===oldName) return;
  if(wlDraft.apps.some(a=>a.name===t)){ alert("已经有同名应用「"+t+"」了"); return; }
  app.name=t;
  let from=oldName;
  for(const k in RENAMES){ if(RENAMES[k]===oldName){ from=k; delete RENAMES[k]; break; } }
  RENAMES[from]=t;
  renderWhitelist();
}
function renameGroup(oldName){
  const nn=prompt("重命名分组「"+oldName+"」\n\n组内软件会一起归到新分组名。", oldName);
  if(nn===null) return;
  const t=nn.trim();
  if(!t||t===oldName) return;
  if((wlDraft.groups||[]).includes(t)){ alert("分组「"+t+"」已存在"); return; }
  wlDraft.groups=(wlDraft.groups||[]).map(g=>g===oldName?t:g);
  (wlDraft.apps||[]).forEach(a=>{ if((a.cat||"")===oldName) a.cat=t; });
  renderWhitelist();
}
function draftGroupSec(cat){
  // 按「草稿里的分组映射 + 今日应用时长」估算，改完分组立刻能看到数字变化
  const apps=(DATA.periods&&DATA.periods.today&&DATA.periods.today.apps)||[];
  let sum=0;
  apps.forEach(x=>{
    const a=(wlDraft.apps||[]).find(z=>z.name===x.name);
    if(((a&&a.cat)||"")===cat) sum+=(x.sec||0);
  });
  return sum;
}
function setAppEnabled(name,on){
  const app=wlDraft.apps.find(a=>a.name===name);
  if(app){ app.enabled=on; renderWhitelist(); }
}
/* ---------- 分组 ---------- */
function ensureGroups(){
  if(!Array.isArray(wlDraft.groups)) wlDraft.groups=[];
  const cats=[...new Set((wlDraft.apps||[]).map(a=>a.cat||"").filter(Boolean))];
  cats.forEach(c=>{ if(!wlDraft.groups.includes(c)) wlDraft.groups.push(c); });
  wlDraft.groups=wlDraft.groups.filter(g=>typeof g==="string"&&g.trim());
}
function addGroup(){
  const n=prompt("新建分组名称（例如：工作、娱乐、学习）","");
  if(n===null) return;
  const t=n.trim();
  if(!t) return;
  if(wlDraft.groups.includes(t)){ alert("分组「"+t+"」已存在"); return; }
  wlDraft.groups.push(t);
  renderWhitelist();
}
function deleteGroup(name){
  if(!confirm("删除分组「"+name+"」？\n里面的软件会移到「未分组」，不会被删掉。")) return;
  (wlDraft.apps||[]).forEach(a=>{ if((a.cat||"")===name) a.cat=""; });
  wlDraft.groups=(wlDraft.groups||[]).filter(g=>g!==name);
  renderWhitelist();
}
function moveToGroup(appName,group){
  const app=wlDraft.apps.find(a=>a.name===appName);
  if(!app) return;
  app.cat=group||"";
  renderWhitelist();
}
function bindGroupDnD(body){
  body.querySelectorAll("[data-drag]").forEach(el=>{
    el.setAttribute("draggable","true");
    el.ondragstart=(e)=>{
      e.dataTransfer.setData("text/plain", el.dataset.drag);
      e.dataTransfer.effectAllowed="move";
      el.style.opacity=".45";
    };
    el.ondragend=()=>{ el.style.opacity=""; };
  });
  body.querySelectorAll("[data-group]").forEach(zone=>{
    zone.ondragover=(e)=>{
      e.preventDefault();
      e.dataTransfer.dropEffect="move";
      zone.style.background="rgba(120,180,255,.10)";
    };
    zone.ondragleave=()=>{ zone.style.background=""; };
    zone.ondrop=(e)=>{
      e.preventDefault();
      zone.style.background="";
      const name=e.dataTransfer.getData("text/plain");
      if(name) moveToGroup(name, zone.dataset.group);
    };
  });
}
async function loadWhitelist(force){
  const body=document.getElementById("settingsBody");
  body.innerHTML='<div class="back" id="wlBack">‹ 返回设置</div><div class="empty" style="padding:40px 0">正在扫描本机软件…</div>';
  document.getElementById("wlBack").onclick=renderSettings;
  await ensureScan(force); await ensureAll(force);
  renderWhitelist();
}
function matchCatalog(p){
  const exe=(p.exe||"").toLowerCase();
  const nm=(p.name||"").toLowerCase();
  const pth=(p.path||"").toLowerCase();
  const hay=exe+" "+nm+" "+pth;
  return wlDraft.apps.find(a=>a.cat!=="自定义"&&(a.match||[]).some(m=>{
    const ml=(m||"").toLowerCase();
    if(!ml) return false;
    if(ml.endsWith(".exe")){
      const bn=ml.split("\\").pop();
      return (exe&&exe===bn) || hay.includes(bn);
    }
    return hay.includes(ml) || ml.includes(nm);
  }));
}
function progState(p){
  const cat=matchCatalog(p);
  if(cat) return cat.enabled!==false;
  const cus=wlDraft.apps.find(a=>a.name===p.name);
  return cus? cus.enabled!==false : false;
}
function toggleProgram(p,on){
  const cat=matchCatalog(p);
  if(cat){ cat.enabled=on; return; }
  let cus=wlDraft.apps.find(a=>a.name===p.name);
  if(on){
    if(cus) cus.enabled=true;
    else wlDraft.apps.push({name:p.name, cat:"自定义", enabled:true, detail:false,
                            match:[((p.exe||p.name)||"").toLowerCase()]});
  } else if(cus){ cus.enabled=false; }
}
function renderWhitelist(){
  const body=document.getElementById("settingsBody");
  const det=(SCAN&&SCAN.detected)||{};
  const inst=SCAN?SCAN.installed_count:0, total=SCAN?SCAN.total:wlDraft.apps.length;
  const all=(ALLP&&ALLP.programs)||[];
  let h='<div class="back" id="wlBack">‹ 返回设置</div>'+
    '<div class="wltabs">'+
    '<div class="wltab'+(WL_TAB==="added"?" on":"")+'" data-t="added">已加入'+
      ' <b style="color:#7FE6D6">'+(wlDraft.apps||[]).filter(a=>a.enabled!==false).length+'</b></div>'+
    '<div class="wltab'+(WL_TAB==="preset"?" on":"")+'" data-t="preset">预设</div>'+
    '<div class="wltab'+(WL_TAB==="all"?" on":"")+'" data-t="all">全部</div>'+
    '<div class="wltab'+(WL_TAB==="unmatched"?" on":"")+'" data-t="unmatched">未统计'+
      ((UNMATCHED&&UNMATCHED.items&&UNMATCHED.items.length)?' <b style="color:#F6BD16">'+UNMATCHED.items.length+'</b>':'')+
    '</div>'+
    '</div>';
  if(WL_TAB==="added"){
    ensureGroups();
    const added=(wlDraft.apps||[]).filter(a=>a.enabled!==false);
    const groups=wlDraft.groups||[];
    const bucket={};
    added.forEach(a=>{
      const c=(a.cat&&groups.includes(a.cat))?a.cat:"";
      (bucket[c]=bucket[c]||[]).push(a);
    });
    const row=(a)=>'<label data-added="'+esc(a.name)+'" data-drag="'+esc(a.name)+'" style="cursor:grab">'+
        '<input type="checkbox" checked data-en="'+esc(a.name)+'">'+esc(a.name)+
        (a.detail?' <span style="font-size:9px;color:#7FE6D6">明细</span>':'')+'</label>';
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px">'+
       '<div class="hint">已加入 <b style="color:#C9A5FF">'+added.length+'</b> 个 · <b>拖动</b>可换分组 · <b>右键</b>重命名 / 移除</div>'+
       '<button class="btn ghost" id="wlNewGroup" style="padding:4px 10px;font-size:11.5px">＋ 新建分组</button></div>';
    if(!added.length){
      h+='<div class="hint">还没有加入任何软件。去「预设」或「全部」里勾选，或在「未统计」里一键加入。</div>';
    } else {
      groups.forEach(cat=>{
        const list=bucket[cat]||[];
        const gsec=draftGroupSec(cat);
        h+='<div class="wl-group" data-group="'+esc(cat)+'" style="border-radius:9px;transition:background-color .15s ease">'+
           '<div class="wl-head" data-ghead="'+esc(cat)+'" style="cursor:context-menu">'+esc(cat)+
           '<span class="count">'+list.length+' 个'+(gsec>=1?' · 今日 '+fmt(gsec):'')+'</span></div><div class="wl-items">'+
           (list.length?list.map(row).join("")
             :'<span style="font-size:11px;color:#6E8397">（空，把软件拖到这里）</span>')+
           '</div></div>';
      });
      const rest=bucket[""]||[];
      const rsec=draftGroupSec("");
      h+='<div class="wl-group" data-group="" style="border-radius:9px;transition:background-color .15s ease;border:1px dashed rgba(120,180,255,.18)">'+
         '<div class="wl-head" style="cursor:default">未分组'+
         '<span class="count">'+rest.length+' 个'+(rsec>=1?' · 今日 '+fmt(rsec):'')+' · 拖到上面可归组</span></div><div class="wl-items">'+
         (rest.length?rest.map(row).join("")
           :'<span style="font-size:11px;color:#6E8397">没有未分组的软件</span>')+
         '</div></div>';
    }
  } else if(WL_TAB==="preset"){
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">'+
       '<div class="hint">预设规则 · 本机已装 <b style="color:#C9A5FF">'+inst+'</b>/'+total+
       (SCAN&&SCAN.scanned_at?' · '+esc(SCAN.scanned_at):'')+'</div>'+
       '<div style="display:flex;gap:8px"><button class="btn ghost" id="wlRescan" style="padding:4px 10px;font-size:11.5px">重新检测</button>'+
       '<button class="btn ghost" id="wlPickInstalled" style="padding:4px 10px;font-size:11.5px">全选已安装</button></div></div>';
    const g={};
    wlDraft.apps.forEach(a=>{const c=a.cat||"未分组";(g[c]=g[c]||[]).push(a);});
    Object.entries(g).forEach(([cat,list])=>{
      const shown=list.filter(a=>det[a.name]!==false);
      if(!shown.length) return;
      const on=shown.filter(a=>a.enabled!==false).length;
      h+='<div class="wl-group"><div class="wl-head"><input type="checkbox" data-cat="'+esc(cat)+'" '+(on===shown.length?"checked":"")+'>'+
         esc(cat)+'<span class="count">已装 '+shown.length+'/'+list.length+' · 启用 '+on+'</span></div><div class="wl-items">'+
         shown.map(a=>'<label><input type="checkbox" data-name="'+esc(a.name)+'" '+(a.enabled!==false?"checked":"")+'>'+esc(a.name)+'</label>').join("")+
         '</div></div>';
    });
  } else if(WL_TAB==="all"){
    const letters=[...new Set(all.map(p=>p.letter))];
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:4px">'+
       '<div class="hint">本机探查到 <b style="color:#C9A5FF">'+(ALLP?ALLP.count:0)+'</b> 个程序 · '+
       (ALLP&&ALLP.scanned_at?esc(ALLP.scanned_at):'')+' · 勾选即加入白名单</div>'+
       '<button class="btn ghost" id="wlAllRescan" style="padding:4px 10px;font-size:11.5px">重新扫描</button></div>';
    h+='<div class="wl-wrap"><div style="flex:1">';
    let cur="";
    all.forEach(p=>{
      if(p.letter!==cur){ cur=p.letter; h+='<div class="wl-sec" id="sec-'+esc(cur)+'">'+esc(cur)+'</div>'; }
      const on=progState(p);
      h+='<label style="display:inline-flex;align-items:center;gap:7px;font-size:12px;color:#A9C0D4;margin:3px 14px 3px 0;white-space:nowrap;overflow:hidden">'+
         '<input type="checkbox" data-prog="'+esc(p.name)+'" '+(on?"checked":"")+'>'+esc(p.name)+
         (p.in_catalog?'<span style="font-size:9px;color:#7FE6D6">预设</span>':'')+'</label>';
    });
    h+='</div><div class="wl-idx">'+letters.map(L=>'<span data-jump="'+esc(L)+'">'+esc(L)+'</span>').join("")+'</div></div>';
  } else {
    const list=(UNMATCHED&&UNMATCHED.items)||[];
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px">'+
       '<div class="hint">有前台使用、但<b>没进白名单</b>的程序 · 点「加入」开始统计，加完记得点底部保存</div>'+
       '<div style="display:flex;gap:8px">'+
       '<button class="btn ghost" id="wlUnRefresh" style="padding:4px 10px;font-size:11.5px">刷新</button>'+
       '<button class="btn ghost" id="wlUnClear" style="padding:4px 10px;font-size:11.5px">清空</button></div></div>';
    if(!UNMATCHED){
      h+='<div class="hint">加载中…</div>';
    } else if(!list.length){
      h+='<div class="hint">暂时没有漏记的程序。以后哪个软件在用却没被统计，就会出现在这里。</div>'+
         '<div class="hint" style="margin-top:6px;opacity:.7">判断依据：前台窗口对应的 exe 不在白名单 match 里，累计 2 秒以上才记。</div>';
    } else {
      h+='<div style="display:flex;flex-direction:column;gap:5px">'+list.map(x=>
        '<div style="display:flex;align-items:center;gap:10px;padding:6px 9px;border-radius:8px;background:rgba(120,180,255,.05)">'+
          '<div style="flex:1;min-width:0">'+
            '<div style="font-size:12.5px;color:#DCEBFF">'+esc(x.exe)+'</div>'+
            '<div style="font-size:10.5px;color:#6E829A;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="'+esc(x.path||"")+'">'+esc(x.path||"")+'</div>'+
          '</div>'+
          '<div style="font-size:11.5px;color:#9FB3C8;white-space:nowrap">'+fmt(x.seconds)+'</div>'+
          '<button class="btn ghost" data-addun="'+esc(x.exe)+'" style="padding:3px 10px;font-size:11px">加入</button>'+
        '</div>').join("")+'</div>';
    }
  }
  body.innerHTML=h;
  document.getElementById("wlBack").onclick=renderSettings;
  body.querySelectorAll("[data-t]").forEach(t=>t.onclick=async()=>{
    WL_TAB=t.dataset.t;
    if(WL_TAB==="unmatched"&&!UNMATCHED){ await ensureUnmatched(false); }
    renderWhitelist();
  });
  if(WL_TAB==="added"){
    body.querySelectorAll("[data-en]").forEach(cb=>{
      cb.onchange=()=>setAppEnabled(cb.dataset.en, cb.checked);
    });
    body.querySelectorAll("[data-added]").forEach(el=>{
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        showCtx(e,[
          {label:"重命名", fn:()=>renameApp(el.dataset.added)},
          {label:"移出白名单", danger:true, fn:()=>setAppEnabled(el.dataset.added,false)}
        ]);
      };
    });
    const ng=document.getElementById("wlNewGroup");
    if(ng) ng.onclick=addGroup;
    body.querySelectorAll("[data-ghead]").forEach(el=>{
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const g=el.dataset.ghead;
        showCtx(e,[
          {label:"重命名分组", fn:()=>renameGroup(g)},
          {label:"删除分组「"+g+"」", danger:true, fn:()=>deleteGroup(g)}
        ]);
      };
    });
    bindGroupDnD(body);
  } else if(WL_TAB==="preset"){
    document.getElementById("wlRescan").onclick=async()=>{SCAN=null;ALLP=null;loadWhitelist(true);};
    document.getElementById("wlPickInstalled").onclick=()=>{
      wlDraft.apps.forEach(a=>{ if(det[a.name]) a.enabled=true; });
      renderWhitelist();
    };
    body.querySelectorAll("[data-cat]").forEach(cb=>{
      cb.onchange=()=>{
        const cat=cb.dataset.cat;
        wlDraft.apps.filter(a=>(a.cat||"其他")===cat&&det[a.name]!==false).forEach(a=>a.enabled=cb.checked);
        renderWhitelist();
      };
    });
    body.querySelectorAll("[data-name]").forEach(cb=>{
      cb.onchange=()=>{
        const a=wlDraft.apps.find(x=>x.name===cb.dataset.name);
        if(a)a.enabled=cb.checked;
      };
    });
    body.querySelectorAll("label[data-name]").forEach(el=>{
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const nm=el.dataset.name;
        showCtx(e,[
          {label:"重命名", fn:()=>renameApp(nm)},
          {label:"移出白名单", danger:true, fn:()=>setAppEnabled(nm,false)}
        ]);
      };
    });
  } else if(WL_TAB==="all"){
    document.getElementById("wlAllRescan").onclick=async()=>{ALLP=null;await ensureAll(true);renderWhitelist();};
    body.querySelectorAll("[data-prog]").forEach(cb=>{
      cb.onchange=()=>{
        const p=all.find(x=>x.name===cb.dataset.prog);
        if(p) toggleProgram(p, cb.checked);
      };
    });
    body.querySelectorAll("label").forEach(el=>{
      const cb=el.querySelector("[data-prog]");
      if(!cb) return;
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const nm=cb.dataset.prog;
        const inDraft=wlDraft.apps.some(a=>a.name===nm);
        const items=[];
        if(inDraft) items.push({label:"重命名", fn:()=>renameApp(nm)});
        items.push(cb.checked
          ? {label:"移出白名单", danger:true, fn:()=>{const p=all.find(x=>x.name===nm); if(p){toggleProgram(p,false);renderWhitelist();}}}
          : {label:"加入白名单", fn:()=>{const p=all.find(x=>x.name===nm); if(p){toggleProgram(p,true);renderWhitelist();}}});
        showCtx(e, items);
      };
    });
    body.querySelectorAll("[data-jump]").forEach(el=>{
      el.onclick=()=>{ const t=document.getElementById("sec-"+el.dataset.jump); if(t) t.scrollIntoView({block:"start"}); };
    });
  } else {
    const rf=document.getElementById("wlUnRefresh");
    if(rf) rf.onclick=async()=>{UNMATCHED=null;await ensureUnmatched(true);renderWhitelist();};
    const cl=document.getElementById("wlUnClear");
    if(cl) cl.onclick=async()=>{
      if(!confirm("清空「未统计」诊断记录？（不影响正式统计数据）"))return;
      await fetch("/api/unmatched",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
      UNMATCHED=null;await ensureUnmatched(true);renderWhitelist();
    };
    body.querySelectorAll("[data-addun]").forEach(b=>{
      b.onclick=()=>{
        const exe=b.dataset.addun;
        const it=((UNMATCHED&&UNMATCHED.items)||[]).find(x=>x&&x.exe===exe)||{exe:exe,path:exe};
        addToWhitelistFromUnmatched(it);
        b.textContent="已加入 ✓"; b.disabled=true;
      };
    });
  }
}
async function saveSettings(){
  const s=DATA.settings;
  CFG.poll_seconds=+document.getElementById("setPoll").value;
  CFG.idle_seconds=+document.getElementById("setIdle").value;
  CFG.checkpoint_seconds=+document.getElementById("setCp").value;
  CFG.record_title=document.getElementById("setTitle").value==="1";
  CFG.compression=document.getElementById("setComp").value;
  CFG.detail_retain_days=+document.getElementById("setRetain").value;
  CFG.timeline_mode=mode;
  const _fs=document.getElementById("setFs");
  if(_fs) CFG.fullscreen_exempt = _fs.value==="1";
  CFG.apps=wlDraft.apps;
  CFG.groups=wlDraft.groups||[];
  const payload=Object.assign({}, CFG, {
    renames: Object.entries(RENAMES).map(([from,to])=>({from:from,to:to}))
  });
  const r=await fetch("/api/config",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
  if(r.ok){closeSettings();setTimeout(()=>location.reload(),400);}else{alert("保存失败");}
}
async function doClear(){
  const scope=document.getElementById("setClear").value;
  if(!scope){alert("请选择删除范围");return;}
  const names={ "6m":"6 个月前","1y":"1 年前","2y":"2 年前","3y":"3 年前","all":"全部数据" };
  if(!confirm("确认删除：「"+names[scope]+"」的汇总数据？此操作不可撤销。"))return;
  const r=await fetch("/api/clear",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({scope,confirm:"DELETE"})});
  if(r.ok){const j=await r.json();alert("已删除 "+j.deleted+" 行");setTimeout(()=>location.reload(),300);}
  else alert("删除失败");
}

const COMP_INFO=[
 {k:"A",name:"最小",brief:"只记「每天每个应用用了多久」",
  rows:[["保留","日 + 应用"],["一年体积","约 0.5–1 MB"],["看不到","哪个小时用的、跟谁聊的"]],
  ex:"2026-12-05\n浏览器 2 小时 13 分\n聊天工具 48 分钟\n代码编辑器 1 小时 05 分"},
 {k:"B",name:"加标题",brief:"多了对话框 / 项目这一层",
  rows:[["保留","日 + 应用 + 标题"],["一年体积","约 1.5–2 MB"],["看不到","具体几点到几点在用"]],
  ex:"2026-12-05\n聊天工具·同事 A 80 分钟\n聊天工具·项目群 45 分钟\n代码编辑器·main.py 120 分钟"},
 {k:"C",name:"加时段",brief:"能看时间轴，但没有标题",
  rows:[["保留","日 + 应用 + 小时"],["一年体积","约 6–10 MB"],["看不到","对话框 / 项目明细"]],
  ex:"2026-12-05\n浏览器 08 点 28 分钟\n聊天工具 12 点 40 分钟\n浏览器 14 点 44 分钟"},
 {k:"D",name:"全部",brief:"时段 + 标题都要（默认）",
  rows:[["保留","日 + 应用 + 小时 + 标题"],["一年体积","约 12–20 MB"],["看不到","只剩单次会话的秒级起止"]],
  ex:"2026-12-05\n聊天工具 08 点·同事 A 28 分钟\n聊天工具 12 点·项目群 40 分钟\n代码编辑器 09 点·main.py 55 分钟"}
];
function openCompInfo(){
  const cur=DATA.settings.compression||"D";
  document.getElementById("compBody").innerHTML=COMP_INFO.map(c=>
    '<div class="comp-item'+(c.k===cur?' def':'')+'">'+
      '<div class="comp-head"><b>'+c.k+' · '+c.name+'</b>'+
      (c.k===cur?'<span class="comp-badge">当前</span>':'')+
      '<span class="brief">'+c.brief+'</span></div>'+
      c.rows.map(r=>'<div class="comp-row"><span class="k">'+r[0]+'</span>'+r[1]+'</div>').join("")+
      '<div class="comp-ex">'+esc(c.ex)+'</div>'+
    '</div>').join("");
  document.getElementById("compMask").classList.add("on");
}
document.getElementById("compClose").onclick=()=>document.getElementById("compMask").classList.remove("on");
document.getElementById("compMask").onclick=e=>{if(e.target.id==="compMask")e.currentTarget.classList.remove("on");};
document.getElementById("gear").onclick=openSettings;
document.getElementById("mask").onclick=e=>{if(e.target.id==="mask")closeSettings();};
document.getElementById("refresh").onclick=()=>location.reload();
const _qp=new URLSearchParams(location.search);
if(_qp.get("date")||_qp.get("month")){
  const _bk=document.createElement("a");
  _bk.textContent="← 返回当前";
  _bk.href="/";
  _bk.style.cssText="color:#9FB3C8;font-size:12px;text-decoration:none;padding:0 8px;align-self:center";
  document.querySelector("header .hbtns").prepend(_bk);
}
if(DATA.sample){
  const _b=document.createElement("div");
  _b.textContent="示例数据预览中 · 真实数据已隐藏，清除示例后自动恢复";
  _b.style.cssText="margin:0 0 14px;padding:8px 14px;border-radius:10px;font-size:12px;color:#D9C9FF;background:linear-gradient(90deg,rgba(110,139,255,.18),rgba(199,125,255,.12));border:1px solid rgba(150,150,255,.25)";
  const _w=document.querySelector(".wrap");
  _w.insertBefore(_b, document.getElementById("tabrow"));
}
tabs();render();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ScreenTime/1.0"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _origin_ok(self):
        """拒绝跨站写请求：只接受本机页面或非浏览器客户端（无 Origin）。"""
        allowed = {"127.0.0.1", "localhost", "::1"}
        for hdr in ("Origin", "Referer"):
            val = (self.headers.get(hdr) or "").strip()
            if val:
                try:
                    host = urlparse(val).hostname or ""
                except Exception:
                    return False
                return host in allowed
        return True

    def do_GET(self):
        global _last_request
        _last_request = time.time()
        try:
            self._get()
        except Exception as exc:
            log("GET %s failed: %r" % (self.path, exc))
            try:
                self._send(500, "internal error")
            except Exception:
                pass

    def _get(self):
        if self.path.startswith("/api/config"):
            self._send(200, json.dumps(load_cfg(), ensure_ascii=False), "application/json")
            return
        if self.path.startswith("/api/all"):
            cfg = load_cfg()
            force = "force=1" in self.path
            self._send(200, json.dumps(scan_all_programs(cfg, force), ensure_ascii=False),
                       "application/json")
            return
        if self.path.startswith("/api/scan"):
            cfg = load_cfg()
            force = "force=1" in self.path
            self._send(200, json.dumps(scan_installed(cfg, force), ensure_ascii=False),
                       "application/json")
            return
        if self.path.startswith("/api/unmatched"):
            con = db()
            try:
                ensure(con)
                rows = con.execute(
                    "SELECT exe, path, seconds, last_seen FROM unmatched "
                    "ORDER BY seconds DESC LIMIT 20").fetchall()
            finally:
                con.close()
            items = [{"exe": r[0], "path": r[1] or "", "seconds": round(r[2] or 0),
                      "last_seen": r[3] or ""} for r in rows]
            self._send(200, json.dumps({"items": items, "count": len(items)},
                                       ensure_ascii=False), "application/json")
            return
        if self.path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        con = db()
        try:
            ensure(con)
            cfg = load_cfg()
            qs = parse_qs(urlparse(self.path).query)
            payload = build_payload(con, cfg,
                                    (qs.get("date") or [None])[0],
                                    (qs.get("month") or [None])[0],
                                    (qs.get("app") or [None])[0],
                                    (qs.get("title") or [None])[0],
                                    (qs.get("range") or ["month"])[0])
        finally:
            con.close()
        html = (PAGE.replace("__GENERATED__", payload["generated"])
                    .replace("__CURRENT__", html_escape(payload["current"]["app"] or "—"))
                    .replace("__DETAIL_NOTE__", payload["detail_note"])
                    .replace("__PALETTE__", json.dumps(PALETTE))
                    .replace("__CONFIG__", json.dumps(load_cfg(), ensure_ascii=False))
                    .replace("__DATA__", json.dumps(payload, ensure_ascii=False)))
        self._send(200, html)

    def do_POST(self):
        global _last_request
        _last_request = time.time()
        try:
            self._post()
        except Exception as exc:
            log("POST %s failed: %r" % (self.path, exc))
            try:
                self._send(500, "internal error")
            except Exception:
                pass

    def _post(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send(400, json.dumps({"error": "bad json"}), "application/json")
            return
        if not isinstance(body, dict):
            self._send(400, json.dumps({"error": "body must be an object"}), "application/json")
            return
        if not self._origin_ok():
            self._send(403, json.dumps({"error": "cross-origin request blocked"}), "application/json")
            return

        if self.path == "/api/config":
            cfg = load_cfg()
            for k in ("poll_seconds", "idle_seconds", "checkpoint_seconds",
                      "record_title", "compression", "detail_retain_days",
                      "timeline_mode", "apps", "groups", "fullscreen_exempt"):
                if k in body:
                    cfg[k] = body[k]
            save_cfg(cfg)
            # 重命名：配置改完后，把历史记录里的旧名字一并迁移，避免看板拆成两条
            renames = body.get("renames")
            if isinstance(renames, list) and renames:
                con = db()
                try:
                    ensure(con)
                    for r in renames[:50]:
                        if isinstance(r, dict):
                            apply_rename(con, r.get("from"), r.get("to"))
                except Exception as exc:
                    log("rename failed: %r" % (exc,))
                finally:
                    con.close()
            restart_collector()
            self._send(200, json.dumps({"ok": True}), "application/json")
            return

        if self.path == "/api/unmatched":
            con = db()
            try:
                ensure(con)
                n = con.execute("DELETE FROM unmatched").rowcount
                con.commit()
            finally:
                con.close()
            self._send(200, json.dumps({"ok": True, "cleared": n}), "application/json")
            return

        if self.path == "/api/demo":
            con = db()
            try:
                ensure(con)
                if demo_data.has_samples(con):
                    n = demo_data.clear_samples(con)
                    on = False
                else:
                    n = demo_data.insert_samples(con)
                    on = True
            finally:
                con.close()
            self._send(200, json.dumps({"ok": True, "sample": on, "rows": n}),
                       "application/json")
            return

        if self.path == "/api/clear":
            scope = body.get("scope", "")
            if body.get("confirm") != "DELETE":
                self._send(400, json.dumps({"error": "missing confirm:DELETE"}), "application/json")
                return
            con = db()
            try:
                ensure(con)
                deleted = clear_data(con, scope)
            finally:
                con.close()
            self._send(200, json.dumps({"ok": True, "deleted": deleted}), "application/json")
            return

        self._send(404, json.dumps({"error": "not found"}), "application/json")


def html_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def apply_rename(con, old, new):
    """把历史数据里的应用名从 old 改成 new（events 直接改；agg 需要合并同名桶）。"""
    old = (old or "").strip()
    new = (new or "").strip()
    if not old or not new or old == new:
        return 0
    n = con.execute("UPDATE events SET app=? WHERE app=?", (new, old)).rowcount
    rows = con.execute(
        "SELECT date, hour, title, seconds FROM agg WHERE app=?", (old,)).fetchall()
    for date, hour, title, sec in rows:
        con.execute(
            "INSERT INTO agg(date, app, hour, title, seconds) VALUES(?,?,?,?,?) "
            "ON CONFLICT(date, app, hour, title) DO UPDATE SET seconds = seconds + excluded.seconds",
            (date, new, hour, title, sec))
    if rows:
        con.execute("DELETE FROM agg WHERE app=?", (old,))
    con.commit()
    return n


def clear_data(con, scope):
    import merge
    return merge.clear(con, scope, verbose=False)


def _idle_watchdog():
    while True:
        time.sleep(30)
        if time.time() - _last_request > IDLE_EXIT_SECONDS:
            try:
                if _httpd is not None:
                    _httpd.shutdown()
                    return
            except Exception:
                pass
            os._exit(0)


def main():
    global _last_request, _httpd
    cfg = load_cfg()
    port = int(cfg.get("port", 12138))
    url = "http://%s:%d/" % (cfg.get("host_alias", "127.0.0.1"), port)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        # 已有实例在跑：直接打开浏览器
        webbrowser.open(url)
        return 0
    _httpd = httpd
    threading.Thread(target=_idle_watchdog, daemon=True).start()
    if "--open" in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    _last_request = time.time()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
