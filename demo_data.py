# -*- coding: utf-8 -*-
"""
示例数据：用于预览看板效果，不影响真实数据。

规则：
  · 示例数据一律带 exe='__sample__' 标记
  · 存在示例数据时，看板只展示示例数据（真实数据原样保留、不参与统计）
  · 关闭示例 → 删除示例行，真实数据恢复显示
  · 压缩器不会压缩/删除示例数据
"""
import datetime
import sqlite3

MARK = "__sample__"

# (天偏移, 应用, 标题, 起始小时, 分钟) — 全部为虚构示例，不代表任何真实用户
PLAN = [
    (0, "聊天工具", "项目群", 9, 28),
    (0, "浏览器", "示例网页", 12, 40),
    (0, "聊天工具", "同事 A", 20, 17),
    (0, "代码编辑器", "main.py", 10, 95),
    (0, "代码编辑器", "utils.py", 15, 48),
    (0, "浏览器", "文档站点", 21, 32),
    (0, "浏览器", "示例视频站", 14, 44),
    (0, "单机游戏", "示例游戏", 19, 62),
    (0, "在线视频", "示例视频", 22, 34),
    (0, "音乐播放器", "示例歌单", 18, 26),
    (0, "办公文档", "周报.docx", 16, 18),
    (0, "聊天工具", "项目群", 10, 25),
    (0, "浏览器", "示例视频站", 15, 20),
    (0, "音乐播放器", "示例歌单", 21, 20),
    (1, "聊天工具", "项目群", 9, 30),
    (1, "在线视频", "示例视频", 20, 25),
    (1, "聊天工具", "同事 B", 8, 22),
    (1, "聊天工具", "项目群", 13, 35),
    (1, "代码编辑器", "main.py", 9, 120),
    (1, "浏览器", "文档站点", 16, 55),
    (1, "浏览器", "示例网页", 11, 38),
    (1, "单机游戏", "示例游戏", 20, 78),
    (1, "音乐播放器", "示例歌单", 17, 30),
    (2, "聊天工具", "项目群", 10, 41),
    (2, "聊天工具", "同事 B", 21, 12),
    (2, "代码编辑器", "utils.py", 9, 88),
    (2, "代码编辑器", "main.py", 14, 66),
    (2, "在线视频", "示例视频", 22, 48),
    (2, "浏览器", "示例网页", 15, 26),
    (3, "聊天工具", "项目群", 9, 18),
    (3, "代码编辑器", "main.py", 10, 140),
    (3, "单机游戏", "示例游戏", 19, 95),
    (3, "音乐播放器", "示例歌单", 20, 40),
    (3, "笔记", "读书笔记", 16, 22),
    (4, "聊天工具", "项目群", 11, 25),
    (4, "浏览器", "文档站点", 9, 72),
    (4, "浏览器", "示例视频站", 21, 55),
    (4, "在线视频", "示例视频", 23, 20),
    (4, "办公文档", "周报.docx", 15, 30),
    (5, "聊天工具", "同事 A", 10, 33),
    (5, "代码编辑器", "main.py", 9, 110),
    (5, "单机游戏", "示例游戏", 20, 70),
    (5, "音乐播放器", "示例歌单", 18, 25),
    (6, "聊天工具", "项目群", 9, 20),
    (6, "代码编辑器", "utils.py", 13, 60),
    (6, "浏览器", "文档站点", 16, 42),
    (6, "在线视频", "示例视频", 22, 28),
]


def has_samples(con):
    r = con.execute("SELECT 1 FROM events WHERE exe=? LIMIT 1", (MARK,)).fetchone()
    return bool(r)


def _ensure_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts_start TEXT NOT NULL, ts_end TEXT NOT NULL,
        app TEXT NOT NULL, exe TEXT, title TEXT,
        seconds REAL NOT NULL DEFAULT 0)""")


def insert_samples(con):
    _ensure_table(con)
    clear_samples(con)
    today = datetime.date.today()
    now = datetime.datetime.now()
    n = 0
    for off, app, title, hour, mins in PLAN:
        day = today - datetime.timedelta(days=off)
        st = datetime.datetime(day.year, day.month, day.day, hour, 0, 0)
        en = st + datetime.timedelta(minutes=mins)
        if en > now:
            en = now
        if en <= st:
            continue
        con.execute(
            "INSERT INTO events(ts_start, ts_end, app, exe, title, seconds) VALUES(?,?,?,?,?,?)",
            (st.strftime("%Y-%m-%d %H:%M:%S"), en.strftime("%Y-%m-%d %H:%M:%S"),
             app, MARK, title, (en - st).total_seconds()))
        n += 1
    con.commit()
    return n


def clear_samples(con):
    _ensure_table(con)
    n = con.execute("DELETE FROM events WHERE exe=?", (MARK,)).rowcount
    con.commit()
    return n
