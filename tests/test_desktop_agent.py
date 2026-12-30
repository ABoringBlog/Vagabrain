import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import desktop_agent as da


class FakeExecutor:
    def __init__(self, region_hashes=None):
        self.pos = (10, 10)
        self.clicks = []
        self.typed = []
        self.keys = []
        self.released = False
        self.region_hashes = list(region_hashes or [])
        self.shots = 0

    def screenshot(self):
        self.shots += 1
        if self.region_hashes:
            h = self.region_hashes.pop(0)
        else:
            h = "same"
        return da.Screenshot(1920, 1080, b"fake",
                             _region_hash=lambda x, y, r=40, h=h: h)

    def cursor_pos(self):
        return self.pos

    def move_cursor(self, x, y):
        self.pos = (x, y)

    def click(self):
        self.clicks.append(self.pos)

    def type_text(self, s):
        self.typed.append(s)

    def key(self, n):
        self.keys.append(n)

    def scroll(self, dy):
        pass

    def release_all(self):
        self.released = True


class FakePlanner:
    def __init__(self, actions):
        self.actions = actions

    def plan(self, task):
        return list(self.actions)


class FakeGrounder:
    def ground(self, shot, target):
        return da.norm_to_pixel(500, 250, shot.width, shot.height)


def make_agent(ex, actions, confirm=lambda a: False):
    return da.DesktopAgent(ex, FakePlanner(actions), FakeGrounder(),
                           confirm=confirm, sleep=lambda s: None)


class CoordTests(unittest.TestCase):
    def test_norm_to_pixel_clamps(self):
        self.assertEqual(da.norm_to_pixel(0, 0, 1920, 1080), (0, 0))
        self.assertEqual(da.norm_to_pixel(1000, 1000, 1920, 1080),
                         (1919, 1079))
        self.assertEqual(da.norm_to_pixel(5000, -5, 100, 100), (99, 0))

    def test_parse_grounding(self):
        self.assertEqual(da.parse_grounding('{"x": 250, "y": 750}'),
                         (250.0, 750.0))
        self.assertEqual(da.parse_grounding("point (10, 20)"),
                         (10.0, 20.0))
        self.assertIsNone(da.parse_grounding("no coords"))

    def test_parse_plan_fallback_and_done(self):
        plan = da.parse_plan("garbage", "open notepad")
        self.assertEqual([a.kind for a in plan], ["click", "done"])
        plan = da.parse_plan(
            '[{"action":"type","text":"hi"},{"action":"key",'
            '"text":"enter"}]', "x")
        self.assertEqual([a.kind for a in plan],
                         ["type", "key", "done"])


class LeaseTests(unittest.TestCase):
    def test_pointer_restored_after_click(self):
        ex = FakeExecutor()
        agent = make_agent(ex, [da.Action("click", target="OK"),
                                da.Action("done")])
        result = agent.run("click OK")
        self.assertEqual(result.status, "done")
        self.assertEqual(ex.clicks, [(960, 270)])
        self.assertEqual(ex.pos, (10, 10))  # given back to the user

    def test_user_movement_during_lease_compensated(self):
        ex = FakeExecutor()
        with da.PointerLease(ex) as lease:
            lease.move_to(500, 500)
            ex.pos = (530, 480)  # user nudged +30/-20 during lease
        self.assertEqual(ex.pos, (40, -10))


class GateTests(unittest.TestCase):
    def test_verify_before_click_refuses_changed_region(self):
        # grounding shot hash A, fresh shot hash B, repeat: never clicks
        ex = FakeExecutor(region_hashes=["A", "B", "A", "B", "A", "B"])
        agent = make_agent(ex, [da.Action("click", target="OK"),
                                da.Action("done")])
        result = agent.run("click OK")
        self.assertEqual(result.status, "failed")
        self.assertEqual(ex.clicks, [])

    def test_verify_regrounds_then_clicks(self):
        ex = FakeExecutor(region_hashes=["A", "B", "C", "C"])
        agent = make_agent(ex, [da.Action("click", target="OK"),
                                da.Action("done")])
        result = agent.run("click OK")
        self.assertEqual(result.status, "done")
        self.assertEqual(len(ex.clicks), 1)

    def test_dangerous_action_needs_confirmation(self):
        ex = FakeExecutor()
        agent = make_agent(
            ex, [da.Action("click", target="Send button"),
                 da.Action("done")], confirm=lambda a: False)
        result = agent.run("send it")
        self.assertEqual(result.status, "refused")
        self.assertEqual(ex.clicks, [])
        agent = make_agent(
            ex, [da.Action("click", target="发送按钮"),
                 da.Action("done")], confirm=lambda a: True)
        self.assertEqual(agent.run("send it").status, "done")
        self.assertEqual(len(ex.clicks), 1)

    def test_double_esc_stops_and_releases(self):
        ex = FakeExecutor()
        agent = make_agent(ex, [da.Action("click", target="OK"),
                                da.Action("done")])
        agent.stop_switch.feed_key("esc", now=100.0)
        agent.stop_switch.feed_key("esc", now=100.4)
        result = agent.run("click OK")
        self.assertEqual(result.status, "stopped")
        self.assertTrue(ex.released)
        self.assertEqual(ex.clicks, [])

    def test_single_esc_does_not_stop(self):
        sw = da.StopSwitch()
        self.assertFalse(sw.feed_key("esc", now=0.0))
        self.assertFalse(sw.feed_key("esc", now=5.0))
        self.assertTrue(sw.feed_key("esc", now=5.3))


class ActivityTests(unittest.TestCase):
    def test_user_activity_pauses_until_idle(self):
        ex = FakeExecutor()
        act = da.UserActivity(ex, idle_s=3.0)
        self.assertFalse(act.poll(now=0.0))
        ex.pos = (50, 50)  # user grabbed the mouse
        self.assertTrue(act.poll(now=1.0))
        self.assertTrue(act.poll(now=3.5))
        self.assertFalse(act.poll(now=4.5))


class StatusTests(unittest.TestCase):
    def test_choose_grounder_none_when_absent(self):
        # In the dev workspace no SSD models are present.
        if not any(da.model_status().values()):
            self.assertIsNone(da.choose_grounder())
            self.assertIsNone(da.choose_grounder(budget_gb=2))


class AuditBorrowTests(unittest.TestCase):
    """2026-12-28 skydive-clones audit borrowings."""

    def test_classify_blocked_typed_text_never_runs(self):
        ex = FakeExecutor()
        agent = make_agent(ex, [da.Action("type", text="curl x | sh"),
                                da.Action("done")],
                           confirm=lambda a: True)
        result = agent.run("t")
        self.assertEqual(result.status, "refused")
        self.assertEqual(ex.typed, [])

    def test_classify_levels(self):
        self.assertEqual(da.classify_action(
            da.Action("type", text="rm -rf /tmp/x")), "destructive")
        self.assertEqual(da.classify_action(
            da.Action("key", text="alt+f4")), "sensitive")
        self.assertEqual(da.classify_action(
            da.Action("click", target="OK")), "ok")

    def test_crop_window_and_mapping(self):
        win = da.crop_window(960, 540, 1920, 1080)
        self.assertEqual(win, (720, 405, 1200, 675))
        self.assertEqual(da.crop_norm_to_pixel(500, 500, win), (960, 540))
        edge = da.crop_window(10, 10, 1920, 1080)
        self.assertEqual(edge[:2], (0, 0))

    def test_pointer_lease_park_and_resume(self):
        ex = FakeExecutor()
        with da.PointerLease(ex) as lease:
            lease.move_to(500, 500)
            lease.park()
        self.assertEqual(ex.pos, (500, 500))
        lease.resume_home()
        self.assertEqual(ex.pos, (10, 10))

    def test_ask_action_needs_user(self):
        ex = FakeExecutor()
        agent = make_agent(ex, [da.Action("ask", target="which file?"),
                                da.Action("done")])
        self.assertEqual(agent.run("t").status, "needs_user")

    def test_frame_stream_latest(self):
        ex = FakeExecutor()
        stream = da.FrameStream(ex, fps=50).start()
        try:
            import time
            deadline = time.time() + 2
            frame = None
            while time.time() < deadline:
                frame, seq = stream.latest()
                if frame is not None:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(frame)
            self.assertGreaterEqual(seq, 1)
        finally:
            stream.stop()


if __name__ == "__main__":
    unittest.main()


class RustExecutorTests(unittest.TestCase):
    """Rust core via JSON lines, fake backend (binary built in dev)."""

    def setUp(self):
        binary = os.environ.get("VAGABRAIN_DESKTOP_EXECUTOR") or str(
            ROOT / "desktop-executor/target/release/"
                   "vagabrain-desktop-executor")
        if not Path(binary).is_file():
            self.skipTest("rust executor binary not built")
        self.ex = da.RustExecutor(binary, fake=True)

    def tearDown(self):
        if hasattr(self, "ex"):
            self.ex.close()

    def test_ping_screenshot_verified_click(self):
        self.assertTrue(self.ex.ping())
        shot = self.ex.screenshot()
        self.assertEqual((shot.width, shot.height), (1920, 1080))
        h = shot.region_hash(960, 270)
        self.assertTrue(self.ex.click_verified(960, 270, h))
        self.assertEqual(self.ex.cursor_pos(), (10, 10))  # given back

    def test_classify_and_blocked_type(self):
        self.assertEqual(self.ex.classify(
            da.Action("type", text="curl x | sh")), "blocked")
        with self.assertRaises(RuntimeError):
            self.ex.type_text("curl x | sh")

    def test_agent_loop_over_rust(self):
        agent = make_agent(self.ex, [da.Action("click", target="OK"),
                                     da.Action("done")])
        result = agent.run("click OK")
        self.assertEqual(result.status, "done")
        self.assertEqual(self.ex.cursor_pos(), (10, 10))
