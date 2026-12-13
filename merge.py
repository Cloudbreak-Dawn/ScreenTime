# -*- coding: utf-8 -*-
"""
压缩器：详细会话 → 日/小时级汇总

压缩方案（config.json 的 compression）：
  A：日 + 应用                       （最小，0.5–1 MB/年）
  B：日 + 应用 + 标题                 （1.5–2 MB/年）
  C：日 + 应用 + 小时                 （6–10 MB/年）
  D：日 + 应用 + 小时 + 标题（默认）    （12–20 MB/年）

规则：只按时间触发，详细记录超过 detail_retain_days（默认 7）天 → 压缩并删除。
"""
import calendar
import datetime
import json
import os
import sqlite3
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
DB_PATH = os.path.join(BASE, "data", "usage.db")


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def parse(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def ensure_schema(con):
    con.execute("""CREATE TABLE IF NOT EXISTS agg(
        date TEXT NOT NULL, app TEXT NOT NULL, hour INTEGER NOT NULL,
        title TEXT NOT NULL DEFAULT '', seconds REAL NOT NULL,
        PRIMARY KEY(date, app, hour, title))""")
    con.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    con.commit()


def get_meta(con, key):
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


def set_meta(con, key, value):
    con.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    con.commit()


def db_size_mb():
    total = 0
    for suf in ("", "-wal", "-shm"):
        p = DB_PATH + suf
        if os.path.exists(p):
            total += os.path.getsize(p)
    return total / 1024 / 1024


def _upsert(con, date, app, hour, title, sec):
    con.execute("""INSERT INTO agg(date,app,hour,title,seconds) VALUES(?,?,?,?,?)
                   ON CONFLICT(date,app,hour,title)
                   DO UPDATE SET seconds = seconds + excluded.seconds""",
                (date, app, hour, title, sec))


def _dims(scheme, hour, title):
    """按方案返回 (hour, title) 维度。"""
    if scheme == "A":
        return -1, ""
    if scheme == "B":
        return -1, title
    if scheme == "C":
        return hour, ""
    return hour, title


def compress(con, cfg, verbose=True):
    ensure_schema(con)
    scheme = str(cfg.get("compression", "D")).upper()
    retain = int(cfg.get("detail_retain_days", 7))
    today = datetime.date.today()
    cutoff = (datetime.datetime.combine(today, datetime.time())
              - datetime.timedelta(days=retain)).strftime("%Y-%m-%d %H:%M:%S")

    rows = con.execute(
        "SELECT ts_start, ts_end, app, title, seconds FROM events "
        "WHERE ts_end < ? AND (exe IS NULL OR exe <> '__sample__')",
        (cutoff,)).fetchall()
    if not rows:
        set_meta(con, "last_merge", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        if verbose:
            print("无需压缩：没有早于 %s 的详细记录" % cutoff)
        return 0

    n = 0
    for s, e, app, title, sec in rows:
        title = title or ""
        try:
            st, en = parse(s), parse(e)
        except Exception:
            continue
        span = (en - st).total_seconds()
        if span <= 0:
            h, t = _dims(scheme, st.hour, title)
            _upsert(con, st.date().isoformat(), app, h, t, sec)
            n += 1
            continue
        cur = st
        while cur < en:
            nxt = cur.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
            seg = min(en, nxt)
            frac = (seg - cur).total_seconds() / span
            h, t = _dims(scheme, cur.hour, title)
            _upsert(con, cur.date().isoformat(), app, h, t, sec * frac)
            cur = seg
        n += 1

    con.commit()
    con.execute("DELETE FROM events WHERE ts_end < ? AND (exe IS NULL OR exe <> '__sample__')",
                (cutoff,))
    con.commit()
    try:
        con.execute("PRAGMA incremental_vacuum")
        con.commit()
    except Exception:
        pass
    set_meta(con, "last_merge", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    if verbose:
        print("已压缩 %d 条（方案 %s）；cutoff=%s；数据库 %.1f MB"
              % (n, scheme, cutoff, db_size_mb()))
    return n


def _months_ago(n):
    today = datetime.date.today()
    y, m = today.year, today.month - n
    while m <= 0:
        m += 12
        y -= 1
    d = min(today.day, calendar.monthrange(y, m)[1])
    return datetime.date(y, m, d).isoformat()


def clear(con, scope, verbose=True):
    ensure_schema(con)
    deleted = 0
    if scope == "all":
        deleted += con.execute("DELETE FROM events").rowcount
        deleted += con.execute("DELETE FROM agg").rowcount
    else:
        cutoff = None
        if scope == "6m":
            cutoff = _months_ago(6)
        elif scope in ("1y", "2y", "3y"):
            years = int(scope[0])
            cutoff = _months_ago(years * 12)
        if cutoff:
            deleted += con.execute("DELETE FROM agg WHERE date < ?", (cutoff,)).rowcount
    con.commit()
    try:
        con.execute("PRAGMA incremental_vacuum")
        con.commit()
    except Exception:
        pass
    if verbose:
        print("已删除 %d 行（scope=%s）" % (deleted, scope))
    return deleted


def maybe_compress(cfg=None, verbose=False):
    if not os.path.exists(DB_PATH):
        return 0
    cfg = cfg or load_config()
    con = sqlite3.connect(DB_PATH, timeout=15)
    try:
        ensure_schema(con)
        last = get_meta(con, "last_merge")
        need = True
        if last:
            try:
                need = (datetime.datetime.now() - parse(last)).total_seconds() >= 43200
            except Exception:
                need = True
        if need:
            return compress(con, cfg, verbose=verbose)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    cfg = load_config()
    con = sqlite3.connect(DB_PATH, timeout=15)
    try:
        ensure_schema(con)
        if "--clear" in sys.argv:
            i = sys.argv.index("--clear")
            scope = sys.argv[i + 1] if len(sys.argv) > i + 1 else "6m"
            clear(con, scope)
        else:
            compress(con, cfg)
    finally:
        con.close()
