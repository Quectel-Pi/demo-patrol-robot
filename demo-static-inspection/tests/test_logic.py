# -*- coding: utf-8 -*-
"""纯逻辑单元测试 (统一 10s 交集抑制方案): 人员(发现+逗留) / 火焰 / 烟雾 / 垃圾."""
import sys
import unittest

sys.path.insert(0, ".")

from static_inspection.dwell import DwellDetector
from static_inspection.fire_alarm import FireSmokeAlarm
from static_inspection.garbage import GarbageDangerDetector
from static_inspection.suppress import WindowSuppressor


def det(name, score=0.9, bbox=(100, 100, 200, 300)):
    return {"name": name, "score": score, "bbox": bbox}


class TestSuppressor(unittest.TestCase):
    def test_window_suppression(self):
        w = WindowSuppressor(10.0)
        now = 1000.0
        self.assertTrue(w.check("fire", (0, 0, 100, 100), now))
        self.assertFalse(w.check("fire", (50, 50, 150, 150), now + 5))   # 交集+窗口内
        self.assertTrue(w.check("fire", (400, 400, 500, 500), now + 5))  # 无交集
        self.assertTrue(w.check("fire", (0, 0, 100, 100), now + 11))     # 窗口过后

    def test_keys_independent(self):
        w = WindowSuppressor(10.0)
        now = 1000.0
        self.assertTrue(w.check("fire", (0, 0, 100, 100), now))
        self.assertTrue(w.check("smoke", (0, 0, 100, 100), now))          # 不同 key 不互相抑制


class TestPerson(unittest.TestCase):
    def test_found_then_dwell_every_10s(self):
        d = DwellDetector(suppress_s=10.0)
        t0 = 2000.0
        # 出现 -> person
        ev = d.update([det("person")], 640, 480, now=t0)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "person")
        # 10s 内持续在场 -> 抑制
        for i in range(1, 10):
            self.assertIsNone(d.update([det("person")], 640, 480,
                                       now=t0 + i))
        # 10s 整点 -> dwell
        ev = d.update([det("person")], 640, 480, now=t0 + 10.1)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "dwell")
        # 再来一条 dwell
        ev = d.update([det("person")], 640, 480, now=t0 + 20.5)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "dwell")

    def test_reappear_after_absence(self):
        d = DwellDetector(suppress_s=10.0, absent_after_s=1.0)
        t0 = 3000.0
        d.update([det("person")], 640, 480, now=t0)
        # 离场
        self.assertIsNone(d.update([], 640, 480, now=t0 + 2))
        # 再出现 -> 又是 person (发现)
        ev = d.update([det("person")], 640, 480, now=t0 + 3)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "person")

    def test_zone_limits_persons(self):
        d = DwellDetector(zone_norm=[[0.1, 0.1], [0.5, 0.1], [0.5, 0.9], [0.1, 0.9]],
                          suppress_s=10.0)
        t0 = 4000.0
        # 区域外的人不报
        self.assertIsNone(d.update([det("person", bbox=(600, 10, 640, 90))],
                                   640, 480, now=t0))
        # 区域内报 person
        ev = d.update([det("person", bbox=(100, 100, 200, 300))],
                      640, 480, now=t0 + 1)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "person")

    def test_new_position_also_suppressed_in_window(self):
        """纯冷却: 窗口内换位置也不报."""
        d = DwellDetector(suppress_s=10.0)
        t0 = 5000.0
        d.update([det("person", bbox=(100, 100, 200, 300))], 640, 480, now=t0)
        ev = d.update([det("person", bbox=(500, 300, 620, 470))],
                      640, 480, now=t0 + 4)
        self.assertIsNone(ev)          # 窗口内换位置 -> 不报
        ev = d.update([det("person", bbox=(500, 300, 620, 470))],
                      640, 480, now=t0 + 10.5)
        self.assertIsNotNone(ev)       # 满 10s -> dwell
        self.assertEqual(ev["type"], "dwell")


class TestFireSmoke(unittest.TestCase):
    def test_fire_single_hit_triggers(self):
        a = FireSmokeAlarm(fire_conf=0.6, suppress_s=10)
        now = 2000.0
        ev = a.update([det("fire", 0.9)], now)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "fire")

    def test_fire_plain_cooldown_ignores_position(self):
        """纯 10s 冷却: 窗口内换位置也不报, 10s 后恢复."""
        a = FireSmokeAlarm(fire_conf=0.6, suppress_s=10)
        now = 2000.0
        self.assertIsNotNone(a.update([det("fire", 0.9, (100, 100, 200, 200))], now))
        # 窗口内: 同位置和新位置都不报
        self.assertIsNone(a.update([det("fire", 0.9, (100, 100, 200, 200))], now + 5))
        self.assertIsNone(a.update([det("fire", 0.9, (400, 400, 500, 500))], now + 8))
        # 10s 后恢复
        ev = a.update([det("fire", 0.9, (100, 100, 200, 200))], now + 10.5)
        self.assertIsNotNone(ev)

    def test_smoke_single_hit_with_cooldown(self):
        a = FireSmokeAlarm(smoke_conf=0.5, suppress_s=10)
        now = 3000.0
        ev = a.update([det("smoke", 0.8)], now)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["type"], "smoke")
        # 冷却内任何位置不报
        self.assertIsNone(a.update([det("smoke", 0.8, (300, 300, 400, 400))], now + 3))
        ev = a.update([det("smoke", 0.8)], now + 10.5)
        self.assertIsNotNone(ev)

    def test_low_score_no_alarm(self):
        a = FireSmokeAlarm(fire_conf=0.6, smoke_conf=0.5)
        now = 2000.0
        self.assertIsNone(a.update([det("fire", 0.4)], now))
        self.assertIsNone(a.update([det("smoke", 0.3)], now))


class TestGarbageDanger(unittest.TestCase):
    def test_single_hit_triggers_with_suppression(self):
        g = GarbageDangerDetector(suppress_s=10)
        now = 4000.0
        evs = g.update([det("bottle", 0.7, (10, 10, 80, 80))], now=now)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["type"], "garbage")
        # 同位置窗口内抑制
        self.assertEqual(g.update([det("bottle", 0.7, (10, 10, 80, 80))],
                                  now=now + 5), [])
        # 窗口过后再报
        evs = g.update([det("bottle", 0.7, (10, 10, 80, 80))], now=now + 10.5)
        self.assertEqual(len(evs), 1)

    def test_one_event_per_type_per_cycle(self):
        """同周期多个同类目标只出一条(取分最高), 防事件洪泛."""
        g = GarbageDangerDetector(suppress_s=10)
        now = 4500.0
        evs = g.update([det("bottle", 0.7, (10, 10, 80, 80)),
                        det("bottle", 0.8, (200, 200, 300, 300)),
                        det("cup", 0.6, (400, 100, 450, 160)),
                        det("knife", 0.9, (500, 400, 560, 470))], now=now)
        types = sorted(e["type"] for e in evs)
        self.assertEqual(types, ["danger", "garbage"])   # 每类最多 1 条
        for e in evs:                     # 每条是同类分数最高的
            if e["type"] == "garbage":
                self.assertEqual(e["name"], "bottle")
                self.assertAlmostEqual(e["det"]["score"], 0.8)

    def test_danger_immediate(self):
        g = GarbageDangerDetector(suppress_s=10)
        now = 5000.0
        evs = g.update([det("knife", 0.8, (10, 10, 60, 60))], now=now)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["type"], "danger")

    def test_new_position_also_suppressed_in_window(self):
        """纯冷却: 窗口内换位置也不报 (多目标最高分会来回跳)."""
        g = GarbageDangerDetector(suppress_s=10)
        now = 5200.0
        g.update([det("bottle", 0.7, (10, 10, 80, 80))], now=now)
        evs = g.update([det("bottle", 0.7, (400, 400, 500, 500))], now=now + 3)
        self.assertEqual(evs, [])
        evs = g.update([det("bottle", 0.7, (400, 400, 500, 500))], now=now + 10.5)
        self.assertEqual(len(evs), 1)

    def test_person_ignored(self):
        g = GarbageDangerDetector()
        now = 7000.0
        for i in range(10):
            g.update([det("person")], now=now + i * 0.3)
        self.assertEqual(g.last_dets, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
