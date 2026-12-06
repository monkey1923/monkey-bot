import unittest
from types import SimpleNamespace

from app.verified_actions import VerifiedAction, VerifiedActionRunner


class FakeObserver:
    def __init__(self, screens):
        self.screens = list(screens)
        self.calls = 0
    def observe(self, instance_id):
        self.calls += 1
        screen = self.screens.pop(0)
        match = SimpleNamespace(screen_id=screen) if screen else None
        return SimpleNamespace(match=match)


class FakeSession:
    def __init__(self):
        self.calls = []
    def tap(self, *args): self.calls.append(("tap", args))
    def swipe(self, *args): self.calls.append(("swipe", args))
    def keyevent(self, *args): self.calls.append(("keyevent", args))
    def text(self, *args): self.calls.append(("text", args))


class VerifiedActionTests(unittest.TestCase):
    def action(self, **kwargs):
        values = dict(action_id="open-menu", expected_screen_before="home",
                      expected_screen_after="menu", kind="tap", x=20, y=30)
        values.update(kwargs)
        return VerifiedAction(**values)

    def test_sends_input_only_after_precondition_matches(self):
        observer, session = FakeObserver(["unknown"]), FakeSession()
        result = VerifiedActionRunner(observer, session).run("nest-1", self.action())
        self.assertEqual(result.status, "precondition_failed")
        self.assertEqual(session.calls, [])
        self.assertEqual(observer.calls, 1)

    def test_verifies_expected_transition(self):
        observer, session = FakeObserver(["home", "menu"]), FakeSession()
        result = VerifiedActionRunner(observer, session).run("nest-1", self.action())
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.observed_before, "home")
        self.assertEqual(result.observed_after, "menu")
        self.assertEqual(session.calls, [("tap", ("nest-1", 20, 30))])

    def test_does_not_repeat_when_postcondition_fails(self):
        observer, session = FakeObserver(["home", "home"]), FakeSession()
        result = VerifiedActionRunner(observer, session).run("nest-1", self.action())
        self.assertEqual(result.status, "postcondition_failed")
        self.assertIn("Do not repeat automatically", result.detail)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(observer.calls, 2)

    def test_supports_swipe_keyevent_and_text(self):
        for action, expected in [
            (self.action(kind="swipe", x=1, y=2, x2=3, y2=4), "swipe"),
            (self.action(kind="keyevent", x=None, y=None, key="KEYCODE_BACK"), "keyevent"),
            (self.action(kind="text", x=None, y=None, value="test"), "text"),
        ]:
            observer, session = FakeObserver(["home", "menu"]), FakeSession()
            result = VerifiedActionRunner(observer, session).run("nest-1", action)
            self.assertEqual(result.status, "verified")
            self.assertEqual(session.calls[0][0], expected)

    def test_rejects_incomplete_action_definitions(self):
        with self.assertRaises(ValueError):
            self.action(x=None)
        with self.assertRaises(ValueError):
            self.action(expected_screen_after="")


if __name__ == "__main__":
    unittest.main()
