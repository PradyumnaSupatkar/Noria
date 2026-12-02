"""Window controls and web-page links and buttons follow one list of risky names."""

import unittest

from noria.agent.policy import ASK_ONCE_WORDS, ASK_TWICE_WORDS, CONFIRM, DENY, TWO_STEP_VERBS, control_risk
from noria.browser.fake import FakeBrowserBridge
from noria.tools import build_registry
from noria.tools.fake import FakeDesktop

from action_core_helpers import make_engine

URL = "https://example.com/"
REGISTRY = build_registry()


def kind(decision):
    """What a check decided: run, refuse, once, or twice with the verb that runs it."""
    if decision is None:
        return "run"
    if decision.action == DENY:
        return "refuse"
    assert decision.action == CONFIRM, decision
    return f"twice:{decision.verb}" if decision.verb else "once"


def window(name):
    desktop = FakeDesktop()
    handle = desktop.add_window("Report - Editor", "editor.exe", front=True).handle
    desktop.controls[handle] = [{"control_type": "Button", "name": name}]
    engine, _desktop, _model = make_engine(desktop=desktop)
    engine.context.begin_request(f"click {name} in Editor")
    return kind(REGISTRY.get("click").check({"control": name, "window": "Editor"}, engine.context))


def page(name):
    engine, _desktop, _model = make_engine()
    bridge = FakeBrowserBridge(connected=True)
    bridge.pages, bridge.url = {URL: {"title": "Example", "elements": [{"role": "button", "name": name}]}}, URL
    engine.context.browser = bridge
    engine.context.begin_request(f"click {name} on this page")
    return kind(REGISTRY.get("click_page").check({"target": name}, engine.context))


class SharedRiskTests(unittest.TestCase):
    def test_both_paths_give_the_same_tier_for_every_word(self):
        for word in (*ASK_ONCE_WORDS, *ASK_TWICE_WORDS):
            with self.subTest(word):
                tier, verb = control_risk(word)
                expected = "refuse" if word.startswith("empty") else f"twice:{verb}" if tier == 3 else "once"
                self.assertIn(tier, (2, 3))
                self.assertEqual((window(word.title()), page(word.title())), (expected, expected))

    def test_the_stricter_side_won(self):
        for word in ("subscribe", "sign in", "sign up", "register", "create account", "agree", "download", "confirm",
                     "remove", "reset", "format", "reinstall", "resend", "sign out", "log out", "grant", "approve", "authorise"):
            self.assertEqual(control_risk(word), (2, ""), word)
        for word, verb in (("close account", "delete"), ("unsubscribe", "unsubscribe"), ("cancel subscription", "unsubscribe"),
                           ("end subscription", "unsubscribe"), ("erase", "delete"), ("wipe", "delete"), ("uninstall", "uninstall")):
            self.assertEqual(control_risk(word), (3, verb), word)

    def test_order_asks_unless_it_is_clearly_a_noun(self):
        for name in ("Place order", "Place your order", "Order now", "Complete order", "Submit order", "Confirm order",
                     "Review order and pay", "Order and pay", "Place an online order", "Pre-order",
                     "Order", "Order pizza", "Order for pickup", "Start order", "Order history and place order"):
            self.assertEqual((window(name), page(name)), ("once", "once"), name)
        for name in ("Sort order", "Order by", "Reorder", "In order", "Order by date", "Ascending order", "Order history",
                     "Order status", "Order details", "Order number", "Track order", "Track your order"):
            self.assertEqual((window(name), page(name)), ("run", "run"), name)

    def test_a_label_or_a_view_control_runs(self):
        for name in ("Reset filters", "Remove filter", "Remove all filters", "Reset zoom", "Reset view", "Download progress",
                     "Download history", "Install date", "Install location", "Purchase history", "Publish date", "Next post",
                     "Sign-in options", "Login history", "Format cells", "Format painter", "File format", "Date format"):
            self.assertEqual((window(name), page(name)), ("run", "run"), name)

    def test_the_action_itself_still_asks(self):
        for name in ("Reset", "Reset password", "Reset this PC", "Remove", "Remove device", "Remove column", "Download",
                     "Download folder", "Install", "Install now", "Purchase", "Pay", "Publish", "Post", "Post reply", "Post status", "Sign in", "Log in",
                     "Format", "Format disk", "Format drive D", "Reset filters and submit", "Download progress report and send",
                     "Confirm sort order"):
            self.assertEqual((window(name), page(name)), ("once", "once"), name)

    def test_what_asks_twice_or_is_refused_is_never_taken_out(self):
        for name, expected in (("Delete filter", "twice:delete"), ("Erase history", "twice:delete"), ("Wipe filters", "twice:delete"),
                               ("Uninstall history", "twice:uninstall"), ("Close account", "twice:delete"),
                               ("Delete download history", "twice:delete"), ("Unsubscribe", "twice:unsubscribe"),
                               ("Remove account", "twice:delete"), ("Empty Recycle Bin", "refuse")):
            self.assertEqual((window(name), page(name)), (expected, expected), name)

    def test_every_verb_can_be_confirmed(self):
        self.assertLessEqual(set(ASK_TWICE_WORDS.values()), set(TWO_STEP_VERBS))

    def test_a_harmless_name_runs_on_both(self):
        for name in ("Pricing", "Next", "Back", "Font"):
            self.assertEqual((window(name), page(name)), ("run", "run"))

    def test_the_page_keeps_no_list_of_its_own(self):
        from noria.tools import page as module
        self.assertFalse(hasattr(module, "ASK_ONCE") or hasattr(module, "ASK_TWICE"))


if __name__ == "__main__":
    unittest.main()
