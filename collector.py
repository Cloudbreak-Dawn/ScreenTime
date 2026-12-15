# -*- coding: utf-8 -*-
"""
ScreenTime 采集器 v2

特性：
  · 只统计前台窗口；空闲 / 锁屏 / 非白名单 / 后台一律不计
  · 白名单按 exe 完整路径匹配（config.json 的 apps[].match）
  · 完整记录窗口标题（聊天对话框、项目名），可用 record_title 关闭
  · 写盘：应用切换 + 每 checkpoint_seconds（30 秒）
  · 启动时/每小时检查一次合并（详细 7 天 → 汇总，或数据库 >60MB 提前合并）

运行：pythonw collector.py
"""
import ctypes
import ctypes.wintypes as wt
import datetime
import json
import os
import sqlite3
import time

import merge

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
CONFIG_EXAMPLE = os.path.join(BASE, "config.example.json")
DATA_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA_DIR, "usage.db")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DESKTOP_READOBJECTS = 0x0001
AF_HOST = "applicationframehost.exe"


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                ("right", wt.LONG), ("bottom", wt.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT),
                ("rcWork", RECT), ("dwFlags", wt.DWORD)]


user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
user32.MonitorFromWindow.restype = wt.HANDLE
user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(MONITORINFO)]
MONITOR_DEFAULTTONEAREST = 2


user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.OpenInputDesktop.restype = wt.HANDLE
user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
user32.CloseDesktop.argtypes = [wt.HANDLE]
user32.EnumChildWindows.argtypes = [wt.HWND, ctypes.c_void_p, wt.LPARAM]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GetTickCount64.restype = ctypes.c_ulonglong


def get_pid(hwnd):
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def get_exe_path(pid):
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(2048)
        size = wt.DWORD(2048)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(h)
    return ""


def get_title(hwnd):
    buf = ctypes.create_unicode_buffer(1024)
    user32.GetWindowTextW(hwnd, buf, 1024)
    t = " ".join(buf.value.split())
    return t[:120]


def resolve_uwp_pid(hwnd):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(h, _):
        p = get_pid(h)
        if p and p != get_pid(hwnd):
            found.append(p)
        return True

    user32.EnumChildWindows(hwnd, _cb, 0)
    return found[0] if found else None


def is_fullscreen(hwnd):
    """窗口是否铺满整个显示器（游戏/全屏视频）。"""
    try:
        r = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return False
        mon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not mon:
            return False
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False
        m = mi.rcMonitor
        tol = 4
        return (abs(r.left - m.left) <= tol and abs(r.top - m.top) <= tol and
                abs(r.right - m.right) <= tol and abs(r.bottom - m.bottom) <= tol)
    except Exception:
        return False


def is_locked():
    h = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if h:
        user32.CloseDesktop(h)
        return False
    return True


def idle_seconds():
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0
    return (kernel32.GetTickCount64() - lii.dwTime) / 1000.0


def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_config():
    if not os.path.exists(CONFIG_PATH) and os.path.exists(CONFIG_EXAMPLE):
        with open(CONFIG_EXAMPLE, "r", encoding="utf-8") as f:
            base = json.load(f)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False, indent=2)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def ensure_schema(con):
    """建表：events（正式统计）+ unmatched（未白名单诊断）。"""
    con.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts_start TEXT NOT NULL, ts_end TEXT NOT NULL,
        app TEXT NOT NULL, exe TEXT, title TEXT,
        seconds REAL NOT NULL DEFAULT 0)""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_end ON events(ts_end)")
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


def open_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.execute("PRAGMA auto_vacuum=INCREMENTAL")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    ensure_schema(con)
    con.execute("DELETE FROM events WHERE seconds IS NULL OR seconds <= 0.5")
    con.commit()
    merge.ensure_schema(con)
    return con


class Collector:
    def __init__(self, cfg, db):
        self.cfg = cfg
        self.db = db
        self.poll = float(cfg.get("poll_seconds", 2))
        self.idle_limit = float(cfg.get("idle_seconds", 120))
        self.fs_exempt = bool(cfg.get("fullscreen_exempt", True))
        try:
            self.idle_exempt_limit = max(0.01, float(cfg.get("idle_exempt_hours", 2))) * 3600.0
        except (TypeError, ValueError):
            self.idle_exempt_limit = 2 * 3600.0
        self.checkpoint = float(cfg.get("checkpoint_seconds", 30))
        self.record_title = bool(cfg.get("record_title", True))
        self.exclude_exe = {x.lower() for x in cfg.get("exclude_exe", [])}
        self.exclude_paths = [x.lower() for x in cfg.get("exclude_paths", [])]
        self.apps = [a for a in cfg.get("apps", []) if a.get("enabled", True)]
        self.cur = None          # dict(app, exe, title, id, seconds)
        self.un = None           # 未白名单前台程序的临时累计 {exe, path, seconds}
        self.un_checkpoint = time.time()
        self.last_checkpoint = time.time()
        self.last_merge_check = 0
        self._last_tick = time.monotonic()
        self.path_cache = {}
        self.running = True

    # ---------- 匹配 ----------
    def match_app(self, path):
        low = path.lower()
        for ex in self.exclude_exe:
            if low.endswith("\\" + ex):
                return None
        for ex in self.exclude_paths:
            if ex in low:
                return None
        for app in self.apps:
            for m in app["match"]:
                if m.lower() in low:
                    return app
        return None

    # ---------- 会话 ----------
    def start(self, app, path, title):
        cur = self.db.execute(
            "INSERT INTO events(ts_start, ts_end, app, exe, title, seconds) VALUES(?,?,?,?,?,0)",
            (now_str(), now_str(), app["name"], path, title))
        self.db.commit()
        self.cur = {"id": cur.lastrowid, "app": app["name"], "path": path,
                    "title": title, "seconds": 0.0}

    def flush(self):
        if not self.cur:
            return
        self.db.execute("UPDATE events SET ts_end=?, seconds=? WHERE id=?",
                        (now_str(), round(self.cur["seconds"], 1), self.cur["id"]))
        self.db.commit()
        self.last_checkpoint = time.time()

    def end(self):
        if self.cur:
            if self.cur["seconds"] < 0.5:
                self.db.execute("DELETE FROM events WHERE id=?", (self.cur["id"],))
                self.db.commit()
            else:
                self.flush()
        self.cur = None

    # ---------- 未白名单诊断 ----------
    def flush_unmatched(self):
        """把未白名单的前台累计写进 unmatched 表（只做诊断，不计入正式统计）。"""
        un = self.un
        self.un = None
        self.un_checkpoint = time.time()
        if not un or un["seconds"] < 2:
            return
        try:
            self.db.execute(
                "INSERT INTO unmatched(exe, path, seconds, last_seen) VALUES(?,?,?,?) "
                "ON CONFLICT(exe) DO UPDATE SET "
                "seconds = seconds + excluded.seconds, path = excluded.path, "
                "last_seen = excluded.last_seen",
                (un["exe"], un["path"], round(un["seconds"], 1), now_str()))
            self.db.commit()
        except Exception:
            pass

    def _prune_unmatched(self):
        """诊断表只留最近 30 天的记录，避免无限增长。"""
        try:
            cutoff = (datetime.datetime.now() - datetime.timedelta(days=30)).strftime(
                "%Y-%m-%d %H:%M:%S")
            self.db.execute("DELETE FROM unmatched WHERE last_seen < ?", (cutoff,))
            self.db.commit()
        except Exception:
            pass

    # ---------- 采样 ----------
    def tick(self):
        # 用真实时间差计时（采样卡顿/系统繁忙时不会累积偏差），单次最多补 3 个周期
        now = time.monotonic()
        dt = max(0.0, min(now - self._last_tick, self.poll * 3))
        self._last_tick = now

        hwnd = user32.GetForegroundWindow()
        if not hwnd or is_locked():
            self.end()
            self.flush_unmatched()
            return

        pid = get_pid(hwnd)
        if not pid:
            self.end()
            self.flush_unmatched()
            return

        path = self.path_cache.get(pid)
        if path is None:
            path = get_exe_path(pid)
            if not path:
                self.end()
                self.flush_unmatched()
                return
            if os.path.basename(path).lower() == AF_HOST:
                real = resolve_uwp_pid(hwnd)
                if real:
                    path = get_exe_path(real) or path
            self.path_cache[pid] = path

        app = self.match_app(path)

        # 空闲判定：全屏豁免，或应用开了「空闲豁免」且空闲未超过上限
        idle = idle_seconds()
        if idle > self.idle_limit:
            exempt = bool(app and app.get("idle_exempt") and idle <= self.idle_exempt_limit)
            if not exempt and not (self.fs_exempt and is_fullscreen(hwnd)):
                self.end()
                self.flush_unmatched()
                return

        if not app:
            # 不在白名单：累计到诊断表，方便在设置里发现「漏掉的程序」
            self.end()
            base = os.path.basename(path).lower()
            if base:
                if self.un and self.un["exe"] == base:
                    self.un["seconds"] += dt
                else:
                    self.flush_unmatched()
                    self.un = {"exe": base, "path": path, "seconds": dt}
                if time.time() - self.un_checkpoint >= self.checkpoint:
                    self.flush_unmatched()
            return

        self.flush_unmatched()
        title = get_title(hwnd) if self.record_title else ""

        if not self.cur:
            self.start(app, path, title)
            self.cur["seconds"] = dt
            return

        if app["name"] != self.cur["app"]:
            self.end()
            self.start(app, path, title)
            self.cur["seconds"] = dt
            return

        # 同应用：标题变化才切段（连续 >8 秒）
        if title != self.cur["title"]:
            if not hasattr(self, "_pt") or self._pt != title:
                self._pt, self._pts = title, time.time()
            elif time.time() - self._pts >= 8:
                self.end()
                self.start(app, path, title)
                self.cur["seconds"] = dt
                return

        self.cur["seconds"] += dt

        if time.time() - self.last_checkpoint >= self.checkpoint:
            self.flush()
            if len(self.path_cache) > 500:
                self.path_cache.clear()

        # 每小时检查一次合并，顺手清理过期的诊断记录
        if time.time() - self.last_merge_check > 3600:
            self.last_merge_check = time.time()
            try:
                merge.maybe_compress(self.cfg)
            except Exception:
                pass
            self._prune_unmatched()

    def run(self):
        try:
            merge.maybe_compress(self.cfg, verbose=False)
        except Exception:
            pass
        self._prune_unmatched()
        while self.running:
            try:
                self.tick()
            except Exception:
                try:
                    self.end()
                except Exception:
                    pass
            time.sleep(self.poll)
        self.end()
        self.db.close()


if __name__ == "__main__":
    cfg = load_config()
    db = open_db()
    c = Collector(cfg, db)
    try:
        c.run()
    except KeyboardInterrupt:
        c.running = False
        c.end()
