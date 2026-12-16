# -*- coding: utf-8 -*-
"""核心逻辑单元测试：不读真实数据库，全部用内存 SQLite。

运行：python -m unittest discover -s tests -v
"""
import datetime
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import demo_data  # noqa: E402
import merge      # noqa: E402
import server     # noqa: E402


def new_db():
    con = sqlite3.connect(":memory:")
    server.ensure(con)
    return con


def add_event(con, start, end, app="A", title="t", sec=None, exe="C:\\x\\a.exe"):
    if sec is None:
        sec = (end - start).total_seconds()
    con.execute(
        "INSERT INTO events(ts_start, ts_end, app, exe, title, seconds) VALUES(?,?,?,?,?,?)",
        (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"),
         app, exe, title, sec))
    con.commit()


class TestCrossMidnight(unittest.TestCase):
    """跨零点会话必须按 00:00 切开，两天相加等于原时长。"""

    def test_split_into_two_days(self):
        con = new_db()
        st = datetime.datetime(2026, 6, 1, 23, 59, 0)
        en = datetime.datetime(2026, 6, 2, 0, 1, 0)      # 120 秒，各 60
        add_event(con, st, en)
        d1, d2 = datetime.date(2026, 6, 1), datetime.date(2026, 6, 2)

        _, _, t1, h1 = server.load_range(con, d1, d1)
        _, _, t2, h2 = server.load_range(con, d2, d2)

        self.assertAlmostEqual(t1[d1.isoformat()], 60.0, places=1)
        self.assertAlmostEqual(t2[d2.isoformat()], 60.0, places=1)
        self.assertAlmostEqual(h1[23]["A"], 60.0, places=1)
        self.assertAlmostEqual(h2[0]["A"], 60.0, places=1)
        self.assertAlmostEqual(t1[d1.isoformat()] + t2[d2.isoformat()], 120.0, places=1)

    def test_single_day_query_only_counts_that_day(self):
        con = new_db()
        add_event(con, datetime.datetime(2026, 6, 1, 23, 59, 0),
                  datetime.datetime(2026, 6, 2, 0, 1, 0))
        apps, _, _, _ = server.load_range(con, datetime.date(2026, 6, 2),
                                          datetime.date(2026, 6, 2))
        # 第二天只应拿到 60 秒，而不是整段 120 秒
        self.assertAlmostEqual(apps["A"], 60.0, places=1)


class TestSampleIsolation(unittest.TestCase):
    def test_samples_hidden_and_restorable(self):
        con = new_db()
        now = datetime.datetime.now().replace(microsecond=0)
        add_event(con, now - datetime.timedelta(minutes=10), now, app="REAL")

        n = demo_data.insert_samples(con)
        self.assertGreater(n, 0)
        self.assertTrue(demo_data.has_samples(con))

        # 示例开启期间，看板只看到示例应用
        today = datetime.date.today()
        apps, _, _, _ = server.load_range(con, today, today)
        self.assertNotIn("REAL", apps)

        demo_data.clear_samples(con)
        self.assertFalse(demo_data.has_samples(con))
        apps, _, _, _ = server.load_range(con, today, today)
        self.assertIn("REAL", apps)


class TestCompress(unittest.TestCase):
    def test_splits_by_day_and_removes_detail(self):
        con = new_db()
        old_start = datetime.datetime.now() - datetime.timedelta(days=10)
        old_start = old_start.replace(hour=23, minute=30, second=0, microsecond=0)
        old_end = old_start + datetime.timedelta(hours=1)
        add_event(con, old_start, old_end, app="G", title="会话")

        cfg = {"compression": "D", "detail_retain_days": 7}
        merge.compress(con, cfg, verbose=False)

        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        rows = con.execute("SELECT date, hour, title, seconds FROM agg").fetchall()
        self.assertEqual(len(rows), 2)                       # 23:30-24:00 与 00:00-00:30
        self.assertAlmostEqual(sum(r[3] for r in rows), 3600.0, places=0)
        hours = sorted(r[1] for r in rows)
        self.assertEqual(hours, [0, 23])

    def test_scheme_a_drops_hour_and_title(self):
        con = new_db()
        st = (datetime.datetime.now() - datetime.timedelta(days=10)).replace(minute=0, second=0)
        add_event(con, st, st + datetime.timedelta(minutes=30), app="G", title="会话")
        merge.compress(con, {"compression": "A", "detail_retain_days": 7}, verbose=False)
        rows = con.execute("SELECT hour, title FROM agg").fetchall()
        self.assertEqual(rows, [(-1, "")])


class TestConfigIO(unittest.TestCase):
    def test_atomic_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_path = server.CONFIG_PATH
            try:
                server.CONFIG_PATH = os.path.join(tmp, "config.json")
                cfg = {"port": 1, "apps": [{"name": "X", "match": ["x"]}]}
                server.save_cfg(cfg)
                self.assertEqual(server.load_cfg(), cfg)
                self.assertFalse(os.path.exists(server.CONFIG_PATH + ".tmp"))
            finally:
                server.CONFIG_PATH = old_path


class TestDetailToggle(unittest.TestCase):
    def test_titles_only_when_detail_enabled(self):
        apps = {"A": 100.0, "B": 50.0}
        titles = {"A": {"t1": 100.0}, "B": {"t2": 50.0}}
        cfg_map = {"A": {"detail": True}, "B": {"detail": False}}
        items, total = server.app_items(apps, titles, cfg_map)
        by_name = {i["name"]: i for i in items}
        self.assertIn("titles", by_name["A"])
        self.assertNotIn("titles", by_name["B"])
        self.assertEqual(total, 150.0)


class TestUnmatchedDiagnostic(unittest.TestCase):
    """未白名单的前台程序只进诊断表，不进正式统计。"""

    def _collector(self):
        import collector
        con = sqlite3.connect(":memory:")
        collector.ensure_schema(con)
        cfg = {"apps": [], "exclude_exe": [], "exclude_paths": [], "poll_seconds": 2}
        return collector.Collector(cfg, con), con

    def test_accumulates_same_exe(self):
        c, con = self._collector()
        c.un = {"exe": "foo.exe", "path": "C:\\x\\foo.exe", "seconds": 5.0}
        c.flush_unmatched()
        c.un = {"exe": "foo.exe", "path": "C:\\x\\foo.exe", "seconds": 6.0}
        c.flush_unmatched()
        row = con.execute("SELECT exe, seconds FROM unmatched").fetchone()
        self.assertEqual(row[0], "foo.exe")
        self.assertAlmostEqual(row[1], 11.0, places=1)

    def test_short_session_dropped(self):
        c, con = self._collector()
        c.un = {"exe": "blip.exe", "path": "C:\\x\\blip.exe", "seconds": 1.0}
        c.flush_unmatched()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM unmatched").fetchone()[0], 0)

    def test_does_not_touch_events(self):
        c, con = self._collector()
        c.un = {"exe": "foo.exe", "path": "C:\\x\\foo.exe", "seconds": 30.0}
        c.flush_unmatched()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)


class TestMigrateUnmatched(unittest.TestCase):
    """从「未统计」加入：累计秒数迁移成正式事件，且只迁移一次；禁用后行保留。"""

    def _db(self):
        con = sqlite3.connect(":memory:")
        server.ensure(con)
        con.executemany(
            "INSERT INTO unmatched(exe, path, seconds, last_seen) VALUES(?,?,?,?)",
            [("ego.exe", "C:\\Program Files\\Citro\\ego.exe", 300.0, "2026-12-14 10:00:00"),
             ("other.exe", "C:\\x\\other.exe", 10.0, "2026-12-14 10:00:00")])
        con.commit()
        return con

    def test_migrates_seconds_to_events_once(self):
        con = self._db()
        cfg = {"apps": [{"name": "ego", "enabled": True, "match": ["ego.exe"]},
                        {"name": "off", "enabled": False, "match": ["other.exe"]}]}
        self.assertEqual(server.migrate_unmatched(con, cfg), 1)
        row = con.execute("SELECT app, title, seconds FROM events").fetchone()
        self.assertEqual(row[0], "ego")
        self.assertEqual(row[2], 300.0)
        # 再保存一次不重复计数
        self.assertEqual(server.migrate_unmatched(con, cfg), 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        # unmatched 行保留（禁用后能回到未统计）
        self.assertEqual(con.execute("SELECT COUNT(*) FROM unmatched").fetchone()[0], 2)

    def test_only_new_seconds_migrate_again(self):
        con = self._db()
        cfg = {"apps": [{"name": "ego", "enabled": True, "match": ["ego.exe"]}]}
        server.migrate_unmatched(con, cfg)
        con.execute("UPDATE unmatched SET seconds=420 WHERE exe='ego.exe'")
        con.commit()
        self.assertEqual(server.migrate_unmatched(con, cfg), 1)
        secs = [r[0] for r in con.execute("SELECT seconds FROM events ORDER BY id")]
        self.assertEqual(secs, [300.0, 120.0])

    def test_disabled_app_not_migrated(self):
        con = self._db()
        cfg = {"apps": [{"name": "ego", "enabled": False, "match": ["ego.exe"]}]}
        self.assertEqual(server.migrate_unmatched(con, cfg), 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)


class TestDemoteDisabledCustom(unittest.TestCase):
    """取消勾选的自定义应用：正式统计退回未统计，看板不再显示；预设应用不受影响。"""

    def _db(self):
        con = sqlite3.connect(":memory:")
        server.ensure(con)
        return con

    def test_disabled_custom_moves_events_back_to_unmatched(self):
        con = self._db()
        con.execute("INSERT INTO events(ts_start,ts_end,app,exe,title,seconds) VALUES(?,?,?,?,?,?)",
                    ("2026-12-14 10:00:00", "2026-12-14 10:10:00", "testapp",
                     "C:\\x\\testapp.exe", "", 600))
        con.execute("INSERT INTO unmatched(exe,path,seconds,last_seen,counted) VALUES(?,?,?,?,?)",
                    ("testapp.exe", "C:\\x\\testapp.exe", 600, "2026-12-14 10:10:00", 600))
        con.commit()
        cfg = {"apps": [{"name": "testapp", "enabled": False, "detail": False,
                         "custom": True, "match": ["testapp.exe"]}]}
        self.assertEqual(server.demote_disabled_custom(con, cfg), 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        row = con.execute("SELECT seconds, counted FROM unmatched WHERE exe='testapp.exe'").fetchone()
        self.assertEqual(row[0], 600.0)
        self.assertEqual(row[1], 0.0)
        # 重新启用 → 能再迁回，不丢时长
        cfg["apps"][0]["enabled"] = True
        self.assertEqual(server.migrate_unmatched(con, cfg), 1)
        self.assertEqual(con.execute("SELECT SUM(seconds) FROM events").fetchone()[0], 600.0)

    def test_preset_app_disabled_keeps_history(self):
        con = self._db()
        con.execute("INSERT INTO events(ts_start,ts_end,app,exe,title,seconds) VALUES(?,?,?,?,?,?)",
                    ("2026-12-14 09:00:00", "2026-12-14 09:05:00", "微信",
                     "C:\\wechat.exe", "", 300))
        con.commit()
        cfg = {"apps": [{"name": "微信", "enabled": False, "cat": "社交", "match": ["wechat"]}]}
        self.assertEqual(server.demote_disabled_custom(con, cfg), 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)

    def test_agg_moved_too(self):
        con = self._db()
        con.execute("INSERT INTO agg(date,app,hour,title,seconds) VALUES(?,?,?,?,?)",
                    ("2026-12-01", "testapp", 9, "", 120))
        con.commit()
        cfg = {"apps": [{"name": "testapp", "enabled": False, "detail": False,
                         "match": ["testapp.exe"]}]}
        self.assertEqual(server.demote_disabled_custom(con, cfg), 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM agg").fetchone()[0], 0)
        row = con.execute("SELECT seconds FROM unmatched WHERE exe='testapp.exe'").fetchone()
        self.assertEqual(row[0], 120.0)


class TestUnmatchedSchemaUpgrade(unittest.TestCase):
    def test_ensure_adds_counted_column_to_old_table(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE unmatched(exe TEXT PRIMARY KEY, path TEXT, "
                    "seconds REAL NOT NULL DEFAULT 0, last_seen TEXT)")
        con.commit()
        server.ensure(con)
        cols = [r[1] for r in con.execute("PRAGMA table_info(unmatched)")]
        self.assertIn("counted", cols)


class TestUnmatchedTick(unittest.TestCase):
    """模拟前台窗口，验证 tick() 能把「不在白名单」的程序累计并落表。"""

    def test_tick_records_unmatched_then_flushes_on_switch(self):
        import types
        import collector

        con = sqlite3.connect(":memory:")
        collector.ensure_schema(con)
        cfg = {"apps": [{"name": "Good", "enabled": True, "match": ["good.exe"]}],
               "exclude_exe": [], "exclude_paths": [], "poll_seconds": 2}
        c = collector.Collector(cfg, con)

        orig = (collector.user32, collector.is_locked, collector.idle_seconds,
                collector.is_fullscreen, collector.get_pid, collector.get_exe_path,
                collector.get_title, collector.resolve_uwp_pid)
        try:
            collector.user32 = types.SimpleNamespace(GetForegroundWindow=lambda: 123)
            collector.is_locked = lambda: False
            collector.idle_seconds = lambda: 0
            collector.is_fullscreen = lambda h: False
            collector.get_pid = lambda h: 4242
            collector.resolve_uwp_pid = lambda h: None
            collector.get_title = lambda h: "标题"
            collector.get_exe_path = lambda pid: r"C:\x\badapp.exe"

            # 每次让 dt 生效（模拟已经过了 5 秒）
            c._last_tick -= 5
            c.tick()
            c._last_tick -= 5
            c.tick()
            self.assertTrue(c.un)
            self.assertEqual(c.un["exe"], "badapp.exe")

            # 切到白名单程序 → 触发落表
            collector.get_exe_path = lambda pid: r"C:\x\good.exe"
            c.path_cache.clear()
            c._last_tick -= 5
            c.tick()

            rows = con.execute("SELECT exe, seconds FROM unmatched").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], "badapp.exe")
            self.assertGreater(rows[0][1], 2)
            # 正式统计里应只出现白名单那个
            self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        finally:
            (collector.user32, collector.is_locked, collector.idle_seconds,
             collector.is_fullscreen, collector.get_pid, collector.get_exe_path,
             collector.get_title, collector.resolve_uwp_pid) = orig


class TestIdleExempt(unittest.TestCase):
    """空闲豁免：标记的应用无操作也计时；超过上限/锁屏/未标记照旧暂停。"""

    def _events(self, flagged=True, idle=600, hours=2.0, locked=False, fullscreen=False):
        import types
        import collector
        con = sqlite3.connect(":memory:")
        collector.ensure_schema(con)
        app = {"name": "抖音", "enabled": True, "match": ["douyin"]}
        if flagged:
            app["idle_exempt"] = True
        cfg = {"apps": [app], "exclude_exe": [], "exclude_paths": [], "poll_seconds": 2,
               "idle_seconds": 120, "idle_exempt_hours": hours, "fullscreen_exempt": True}
        c = collector.Collector(cfg, con)
        orig = (collector.user32, collector.is_locked, collector.idle_seconds,
                collector.is_fullscreen, collector.get_pid, collector.get_exe_path,
                collector.get_title, collector.resolve_uwp_pid)
        try:
            collector.user32 = types.SimpleNamespace(GetForegroundWindow=lambda: 123)
            collector.is_locked = lambda: locked
            collector.idle_seconds = lambda: idle
            collector.is_fullscreen = lambda h: fullscreen
            collector.get_pid = lambda h: 4242
            collector.resolve_uwp_pid = lambda h: None
            collector.get_title = lambda h: "视频 - 抖音"
            collector.get_exe_path = lambda pid: r"C:\x\douyin.exe"
            for _ in range(3):
                c._last_tick -= 5
                c.tick()
            if c.cur:
                c.flush()
            return con.execute("SELECT COUNT(*), COALESCE(SUM(seconds),0) FROM events").fetchone()
        finally:
            (collector.user32, collector.is_locked, collector.idle_seconds,
             collector.is_fullscreen, collector.get_pid, collector.get_exe_path,
             collector.get_title, collector.resolve_uwp_pid) = orig

    def test_exempt_app_counts_when_idle(self):
        cnt, secs = self._events(flagged=True, idle=600, hours=2.0)
        self.assertEqual(cnt, 1)
        self.assertGreater(secs, 5)

    def test_unflagged_app_pauses_when_idle(self):
        cnt, _ = self._events(flagged=False, idle=600)
        self.assertEqual(cnt, 0)

    def test_exempt_pauses_after_limit(self):
        # 上限 0.1 小时 = 6 分钟，空闲 10 分钟 → 暂停
        cnt, _ = self._events(flagged=True, idle=600, hours=0.1)
        self.assertEqual(cnt, 0)

    def test_exempt_within_limit(self):
        cnt, _ = self._events(flagged=True, idle=300, hours=0.1)
        self.assertEqual(cnt, 1)

    def test_lock_still_pauses_exempt(self):
        cnt, _ = self._events(flagged=True, idle=0, locked=True)
        self.assertEqual(cnt, 0)


class TestRename(unittest.TestCase):
    """重命名要连历史一起迁移，否则看板会把同一个软件拆成两条。"""

    def test_migrates_events_and_merges_agg(self):
        con = new_db()
        base = datetime.datetime(2026, 6, 1, 10, 0, 0)
        add_event(con, base, base + datetime.timedelta(minutes=5), app="旧名", title="t")
        add_event(con, base, base + datetime.timedelta(minutes=2), app="旧名", title="t2")
        add_event(con, base, base + datetime.timedelta(minutes=3), app="新名", title="t")
        con.execute("INSERT INTO agg(date,app,hour,title,seconds) VALUES('2026-06-01','旧名',10,'x',60)")
        con.execute("INSERT INTO agg(date,app,hour,title,seconds) VALUES('2026-06-01','新名',10,'x',40)")
        con.commit()

        n = server.apply_rename(con, "旧名", "新名")
        self.assertEqual(n, 2)
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM events WHERE app='旧名'").fetchone()[0], 0)
        # agg 同名桶应合并相加
        sec = con.execute(
            "SELECT seconds FROM agg WHERE app='新名' AND date='2026-06-01' "
            "AND hour=10 AND title='x'").fetchone()[0]
        self.assertAlmostEqual(sec, 100.0, places=1)

    def test_noop_inputs(self):
        con = new_db()
        self.assertEqual(server.apply_rename(con, "", "x"), 0)
        self.assertEqual(server.apply_rename(con, "a", "a"), 0)


class TestGroupTotals(unittest.TestCase):
    """按分组汇总时长：同组相加，没设 cat 的归「未分组」。"""

    def test_sums_by_category(self):
        apps = {"游戏甲": 100.0, "游戏乙": 50.0, "散装": 30.0, "零秒": 0.0}
        cfg_map = {"游戏甲": {"cat": "游戏"}, "游戏乙": {"cat": "游戏"}, "散装": {}}
        rows = {r["name"]: r["sec"] for r in server.group_items(apps, cfg_map)}
        self.assertEqual(rows["游戏"], 150)
        self.assertEqual(rows["未分组"], 30)
        self.assertNotIn("零秒", rows)

    def test_empty_input(self):
        self.assertEqual(server.group_items({}, {}), [])


class TestOriginCheck(unittest.TestCase):
    """写请求来源校验：本机回环或与 Host 同源都放行，跨站拒绝。"""

    def _handler(self, origin, host, referer=None):
        import email.message
        h = object.__new__(server.Handler)
        m = email.message.Message()
        if host:
            m["Host"] = host
        if origin:
            m["Origin"] = origin
        if referer:
            m["Referer"] = referer
        h.headers = m
        return h

    def test_custom_host_alias_allowed(self):
        h = self._handler("http://screentime.cloudbreak:12138", "screentime.cloudbreak:12138")
        self.assertTrue(h._origin_ok())

    def test_loopback_allowed(self):
        h = self._handler("http://127.0.0.1:12138", "127.0.0.1:12138")
        self.assertTrue(h._origin_ok())

    def test_cross_site_blocked(self):
        h = self._handler("http://evil.example.com", "screentime.cloudbreak:12138")
        self.assertFalse(h._origin_ok())

    def test_no_origin_allowed(self):
        h = self._handler(None, "screentime.cloudbreak:12138")
        self.assertTrue(h._origin_ok())


class TestFocusGroups(unittest.TestCase):
    """某天/某月视图也要带分组统计（之前只有今日/本周/本月/本年有）。"""

    def test_focus_date_and_month_include_groups(self):
        import datetime
        con = sqlite3.connect(":memory:")
        server.ensure(con)
        y = datetime.date.today() - datetime.timedelta(days=1)
        st = datetime.datetime.combine(y, datetime.time(9, 0))
        en = st + datetime.timedelta(seconds=600)
        con.execute("INSERT INTO events(ts_start,ts_end,app,exe,title,seconds) VALUES(?,?,?,?,?,?)",
                    (st.strftime("%Y-%m-%d %H:%M:%S"), en.strftime("%Y-%m-%d %H:%M:%S"),
                     "微信", "C:\\wechat.exe", "", 600))
        con.commit()
        cfg = {"apps": [{"name": "微信", "cat": "社交", "enabled": True, "match": ["wechat"]}]}
        p = server.build_payload(con, cfg, focus_date=y.isoformat())
        g = p["periods"]["today"].get("groups")
        self.assertTrue(g)
        self.assertEqual(g[0]["name"], "社交")
        self.assertEqual(g[0]["sec"], 600)
        p2 = server.build_payload(con, cfg, focus_month=y.strftime("%Y-%m"))
        g2 = p2["periods"]["month"].get("groups")
        self.assertTrue(g2)
        self.assertEqual(g2[0]["name"], "社交")


class TestWebAssets(unittest.TestCase):
    """前端拆成 web/ 后，load_page() 应能把三个文件拼回完整页面。"""

    def test_load_page_assembles_web_files(self):
        html = server.load_page()
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn('id="tabs"', html)
        self.assertNotIn("__STYLE__", html)
        self.assertNotIn("__SCRIPT__", html)
        self.assertGreater(len(html), 10000)


class TestI18n(unittest.TestCase):
    """界面多语言：英文词条覆盖所有界面文案，语言列表含 zh/en。"""

    def test_en_catalog_covers_ui_strings(self):
        import json
        import re
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        en = json.load(open(os.path.join(base, "web", "i18n", "en.json"), encoding="utf-8"))
        self.assertEqual(en.get("_name"), "English")
        html = open(os.path.join(base, "web", "index.html"), encoding="utf-8").read()
        for m in re.finditer(r'data-i18n(?:-title|-aria-label)?="([^"]+)"', html):
            self.assertIn(m.group(1), en, "index.html 缺词条: " + m.group(1))
        js = open(os.path.join(base, "web", "app.js"), encoding="utf-8").read()
        keys = set()
        i = 0
        while True:
            j = js.find("T(", i)
            if j < 0:
                break
            k = j + 2
            while k < len(js) and js[k] in " \t\n":
                k += 1
            if k < len(js) and js[k] in "'\"`":
                q = js[k]
                m = k + 1
                buf = []
                while m < len(js):
                    if js[m] == "\\":
                        buf.append(js[m])
                        buf.append(js[m + 1])
                        m += 2
                        continue
                    if js[m] == q:
                        break
                    buf.append(js[m])
                    m += 1
                raw = "".join(buf)
                val = (raw.replace("\\n", "\n").replace("\\'", "'")
                          .replace('\\"', '"').replace("\\\\", "\\"))
                if any("\u4e00" <= c <= "\u9fff" for c in val):
                    keys.add(val)
            i = j + 2
        self.assertTrue(keys)
        for k in sorted(keys):
            self.assertIn(k, en, "app.js 缺词条: " + repr(k))

    def test_languages_list(self):
        langs = server.languages()
        codes = [x["code"] for x in langs]
        self.assertIn("zh", codes)
        self.assertIn("en", codes)
        names = {x["code"]: x["name"] for x in langs}
        self.assertEqual(names["en"], "English")


if __name__ == "__main__":
    unittest.main()
