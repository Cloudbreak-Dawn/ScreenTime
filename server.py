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
        last_seen TEXT,
        counted REAL NOT NULL DEFAULT 0)""")
    _cols = [r[1] for r in con.execute("PRAGMA table_info(unmatched)")]
    if "counted" not in _cols:  # 老库升级：已迁移秒数，避免重复计入正式统计
        con.execute("ALTER TABLE unmatched ADD COLUMN counted REAL NOT NULL DEFAULT 0")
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
        labels = [str(m) for m in range(1, 13)]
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

    def series_between(s, e):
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
        week_series.append(round(series_between(d, d)))
    pw = ws - datetime.timedelta(days=7)
    prev_week = round(series_between(pw, pw + datetime.timedelta(days=6)))
    w_apps, w_titles, _, _ = load_range(con, ws, today)
    w_items, w_total = app_items(w_apps, w_titles, cfg_map, 8)

    # 本月
    ms = today.replace(day=1)
    import calendar
    nd = calendar.monthrange(today.year, today.month)[1]
    month_series = [[d, round(series_between(datetime.date(today.year, today.month, d),
                                             datetime.date(today.year, today.month, d)))]
                    for d in range(1, nd + 1)]
    m_apps, m_titles, _, _ = load_range(con, ms, today)
    m_items, m_total = app_items(m_apps, m_titles, cfg_map, 8)

    # 本年
    y_start = datetime.date(today.year, 1, 1)
    y_series = []
    for m in range(1, 13):
        s = datetime.date(today.year, m, 1)
        e = datetime.date(today.year, m, calendar.monthrange(today.year, m)[1])
        y_series.append([m, round(series_between(s, e))])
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
                       "apps": d_items, "hours": d_hours, "sessions": d_sessions,
                       "groups": group_items(d_apps, cfg_map)}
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
                                                 datetime.date(my, mm, d)))]
                        for d in range(1, last_day + 1)]
            month_entry = {"label": "%04d-%02d" % (my, mm), "total": round(f_total),
                           "apps": f_items, "series": f_series,
                           "groups": group_items(f_apps, cfg_map)}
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
                     "fullscreen_exempt": cfg.get("fullscreen_exempt", True),
                     "idle_exempt_hours": cfg.get("idle_exempt_hours", 2),
                     "ui_language": cfg.get("ui_language", "")},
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
WEB_DIR = os.path.join(BASE, "web")


def load_page():
    """读取 web/ 下的页面模板、样式与脚本并拼成一张 HTML（零构建、无额外请求）。"""
    def rd(name):
        with open(os.path.join(WEB_DIR, name), "r", encoding="utf-8") as f:
            return f.read()
    return (rd("index.html")
            .replace("__STYLE__", rd("style.css"))
            .replace("__SCRIPT__", rd("app.js")))


def languages():
    """界面语言列表：内置简体中文（源语言）+ web/i18n/*.json 里带 _name 的语言。"""
    out = [{"code": "zh", "name": "简体中文"}]
    d = os.path.join(WEB_DIR, "i18n")
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".json"):
                continue
            code = fn[:-5]
            if not re.match(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$", code):
                continue
            try:
                with open(os.path.join(d, fn), "r", encoding="utf-8") as f:
                    name = json.load(f).get("_name") or code
            except Exception:
                name = code
            out.append({"code": code, "name": name})
    return out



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
        """拒绝跨站写请求：Origin 主机须与本页 Host 同源，或是本机回环；无 Origin 视为本机客户端。"""
        allowed = {"127.0.0.1", "localhost", "::1"}
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if host_hdr.startswith("["):
            host_only = host_hdr.split("]")[0] + "]"
        else:
            host_only = host_hdr.split(":")[0]
        for hdr in ("Origin", "Referer"):
            val = (self.headers.get(hdr) or "").strip()
            if val:
                try:
                    host = (urlparse(val).hostname or "").lower()
                except Exception:
                    return False
                return host in allowed or (bool(host_only) and host == host_only)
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
        if self.path.startswith("/i18n/"):
            name = self.path.split("?", 1)[0][len("/i18n/"):]
            fp = os.path.join(WEB_DIR, "i18n", name)
            if re.match(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?\.json$", name) and os.path.isfile(fp):
                with open(fp, "r", encoding="utf-8") as f:
                    self._send(200, f.read(), "application/json; charset=utf-8")
            else:
                self._send(404, "not found")
            return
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
                    "ORDER BY seconds DESC LIMIT 100").fetchall()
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
        html = (load_page().replace("__GENERATED__", payload["generated"])
                    .replace("__CURRENT__", html_escape(payload["current"]["app"] or "—"))
                    .replace("__DETAIL_NOTE__", payload["detail_note"])
                    .replace("__LANG_LIST__", json.dumps(languages(), ensure_ascii=False))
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
                      "timeline_mode", "apps", "groups", "fullscreen_exempt",
                      "idle_exempt_hours", "ui_language"):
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
            # 已加入白名单：未统计时长迁入正式统计；取消勾选的自定义应用退回未统计
            try:
                con = db()
                ensure(con)
                migrate_unmatched(con, cfg)
                demote_disabled_custom(con, cfg)
            except Exception as exc:
                log("unmatched sync failed: %r" % (exc,))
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


def _enabled_apps(cfg):
    return [a for a in cfg.get("apps", []) if a.get("enabled", True)]


def _match_enabled_app(apps, exe, path):
    low = ((path or "") + " " + (exe or "")).lower()
    for a in apps:
        if any(m and m.lower() in low for m in (a.get("match") or [])):
            return a
    return None


def migrate_unmatched(con, cfg):
    """把已加入白名单的「未统计」秒数迁移成正式 events，只迁移新增部分（counted 记已迁移）。

    保留 unmatched 行：取消勾选后这条历史会重新出现在「未统计」里，再次加入不会重复计数。
    """
    apps = _enabled_apps(cfg)
    moved = 0
    for exe, path, seconds, counted, last_seen in con.execute(
            "SELECT exe, path, seconds, counted, last_seen FROM unmatched").fetchall():
        app = _match_enabled_app(apps, exe, path)
        if not app:
            continue
        seconds = float(seconds or 0)
        counted = float(counted or 0)
        delta = round(seconds - counted, 1)
        if delta >= 0.5:
            try:
                end = datetime.datetime.strptime(last_seen or "", "%Y-%m-%d %H:%M:%S")
            except Exception:
                end = datetime.datetime.now()
            start = end - datetime.timedelta(seconds=delta)
            con.execute(
                "INSERT INTO events(ts_start, ts_end, app, exe, title, seconds) "
                "VALUES(?,?,?,?,?,?)",
                (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"),
                 app["name"], path or exe, "", delta))
            moved += 1
        con.execute("UPDATE unmatched SET counted=? WHERE exe=?",
                    (max(seconds, counted), exe))
    con.commit()
    return moved


def _is_custom_app(a):
    """与前端 isCustomApp 一致：自定义加入的应用（custom 标记或 detail=false）。"""
    return a.get("custom") is True or a.get("detail") is False


def demote_disabled_custom(con, cfg):
    """已取消勾选的自定义应用：正式统计退回「未统计」历史，看板不再显示。

    只处理自定义应用（从「未统计」/「全部」加入的）；预设应用取消勾选后历史记录照旧保留。
    """
    moved = 0
    for a in cfg.get("apps", []):
        if a.get("enabled", True) or not _is_custom_app(a):
            continue
        name = a.get("name")
        if not name:
            continue
        ev_rows = con.execute(
            "SELECT exe, ts_end, seconds FROM events WHERE app=?", (name,)).fetchall()
        ev_total = sum(float(r[2] or 0) for r in ev_rows)
        agg_total = con.execute(
            "SELECT COALESCE(SUM(seconds),0) FROM agg WHERE app=?", (name,)).fetchone()[0] or 0
        total = round(ev_total + float(agg_total), 1)
        if total < 0.5:
            continue
        exe = ""
        for m in a.get("match") or []:
            ml = str(m).lower()
            if ml.endswith(".exe"):
                exe = ml.split("\\")[-1]
                break
        path = ""
        last_end = ""
        if ev_rows:
            latest = max(ev_rows, key=lambda r: (r[1] or ""))
            path = latest[0] or ""
            last_end = latest[1] or ""
            if not exe and path:
                exe = os.path.basename(path).lower()
        if not exe:
            continue
        row = con.execute(
            "SELECT seconds, last_seen FROM unmatched WHERE exe=?", (exe,)).fetchone()
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if row:
            secs = max(float(row[0] or 0), total)
            ls = max(row[1] or "", last_end or "") or now
            con.execute(
                "UPDATE unmatched SET seconds=?, counted=0, last_seen=?, "
                "path=COALESCE(NULLIF(path,''), ?) WHERE exe=?",
                (secs, ls, path, exe))
        else:
            con.execute(
                "INSERT INTO unmatched(exe, path, seconds, last_seen, counted) "
                "VALUES(?,?,?,?,0)",
                (exe, path, total, last_end or now))
        con.execute("DELETE FROM events WHERE app=?", (name,))
        con.execute("DELETE FROM agg WHERE app=?", (name,))
        moved += 1
    con.commit()
    return moved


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


def _port_in_use(port):
    """Windows 上 SO_REUSEADDR 允许重复绑定，main() 需先探测端口是否已有服务。"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def main():
    global _last_request, _httpd
    cfg = load_cfg()
    port = int(cfg.get("port", 12138))
    url = "http://%s:%d/" % (cfg.get("host_alias", "127.0.0.1"), port)
    if _port_in_use(port):
        # 已有实例在跑：直接打开浏览器，不再起第二个服务
        webbrowser.open(url)
        return 0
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
