"""No UI, real processes, network, or desktop APIs in backend tests: fake UIA elements only."""

from itertools import count
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from noria.desktop import backend
from noria.desktop.session import run_worker

_IDS = count(1)


class Invoke:
    def __init__(self, on_invoke=None):
        self.calls, self.on_invoke = 0, on_invoke

    def Invoke(self):
        self.calls += 1
        if self.on_invoke:
            self.on_invoke()


class Toggle:
    def __init__(self, state=0):
        self.CurrentToggleState, self.calls = state, 0

    def Toggle(self):
        self.calls += 1
        self.CurrentToggleState = 0 if self.CurrentToggleState == 1 else 1


class Selection:
    def __init__(self):
        self.CurrentIsSelected = False

    def Select(self):
        self.CurrentIsSelected = True


class Expand:
    def __init__(self, state=0):
        self.CurrentExpandCollapseState = state

    def Expand(self):
        self.CurrentExpandCollapseState = 1

    def Collapse(self):
        self.CurrentExpandCollapseState = 0


class Value:
    def __init__(self, value="", readonly=False, garble=False):
        self.CurrentValue, self.CurrentIsReadOnly, self.garble, self.reads = value, readonly, garble, 0

    def SetValue(self, text):
        self.CurrentValue = text[:-1] if self.garble else text


class Scroll:
    def __init__(self, percent=0.0, scrollable=True):
        self.CurrentVerticalScrollPercent, self.CurrentHorizontalScrollPercent = percent, -1.0
        self.CurrentVerticallyScrollable, self.CurrentHorizontallyScrollable = scrollable, False

    def Scroll(self, horizontal, vertical):
        if vertical == 3:
            self.CurrentVerticalScrollPercent = min(100.0, self.CurrentVerticalScrollPercent + 50)
        elif vertical == 0:
            self.CurrentVerticalScrollPercent = max(0.0, self.CurrentVerticalScrollPercent - 50)


class Element:
    def __init__(self, kind="Window", name="Fixture", children=(), *, password=False, visible=True, pid=10, handle=100,
                 enabled=True, patterns=None, labeled_by=None, focusable=False):
        self.kind, self._name, self.children = kind, name, list(children)
        self.CurrentProcessId, self.CurrentNativeWindowHandle = pid, handle
        self.CurrentIsPassword, self.CurrentIsOffscreen, self.CurrentIsEnabled = password, not visible, enabled
        self.CurrentLabeledBy, self.CurrentIsKeyboardFocusable = labeled_by, focusable
        self.CurrentHasKeyboardFocus = False
        self.patterns = dict(patterns or {})
        self.runtime = [42, next(_IDS)]
        self.name_reads = 0
        self.sibling = None
        for index, child in enumerate(self.children):
            child.sibling = self.children[index + 1] if index + 1 < len(self.children) else None

    @property
    def CurrentName(self):
        self.name_reads += 1
        if isinstance(self._name, BaseException):
            raise self._name
        return self._name

    def GetRuntimeId(self):
        return list(self.runtime)

    def SetFocus(self):
        self.CurrentHasKeyboardFocus = True

    @property
    def key(self):
        return ".".join(str(x) for x in self.runtime)


class Native:
    def __init__(self, entries=None):
        self.entries = entries or {100: {"handle": 100, "pid": 10, "created": 123, "image": r"C:\Fixture\Code.exe"}}

    def window_info(self, handle):
        return self.entries.get(handle)

    def process_info(self, pid):
        return next((row for row in self.entries.values() if row["pid"] == pid), None)


class UI:
    def __init__(self, root):
        self.root, self.binds = root, []

    def bind(self, handle):
        self.binds.append(handle)
        return self.root

    def control_type(self, element):
        return element.kind

    def first_child(self, element):
        return element.children[0] if element.children else None

    def next_sibling(self, element):
        return element.sibling

    def pattern(self, element, name):
        return element.patterns.get(name)


class Offline(unittest.TestCase):
    def setUp(self):
        for target in ("subprocess.Popen", "socket.create_connection", "socket.socket.connect", "socket.getaddrinfo"):
            manager = patch(target, side_effect=AssertionError("Unit tests must be offline and start nothing"))
            manager.start()
            self.addCleanup(manager.stop)

    def read(self, root, native=None):
        return backend.read_handle({"handle": 100}, native=native or Native(), ui=UI(root))

    def act(self, root, element_or_key, action, native=None, **options):
        key = element_or_key if isinstance(element_or_key, str) else element_or_key.key
        return backend.act_handle({"handle": 100, "key": key, "action": action, **options},
                                  native=native or Native(), ui=UI(root))


class ReadRedactionTests(Offline):
    def test_password_text_and_document_names_are_never_read_or_descended(self):
        secret = Element("Button", AssertionError("Password name must never be read"), password=True,
                         children=[Element("Button", "hidden descendant")], patterns={"Invoke": Invoke()})
        text = Element("Text", AssertionError("Document text must never be read"))
        edit = Element("Edit", "", children=[Element("Button", "input descendant")])
        root = Element(children=[secret, edit, text])
        result = self.read(root)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["controls"]), 4)
        self.assertEqual((secret.name_reads, text.name_reads), (0, 0))
        self.assertEqual(result["controls"][1]["redacted"], "password")
        self.assertNotIn("key", result["controls"][1])  # Nothing to act on in a password field.
        self.assertNotIn("descendant", json.dumps(result))

    def test_an_edit_field_shows_its_label_never_its_contents(self):
        labelled = Element("Edit", "Subject", patterns={"Value": Value("Quarterly salary numbers")}, focusable=True)
        echoing = Element("Edit", "Quarterly salary numbers", patterns={"Value": Value("Quarterly salary numbers")})
        by_label = Element("Edit", "", labeled_by=Element("Text", "To"), patterns={"Value": Value("boss@example.com")})
        result = self.read(Element(children=[labelled, echoing, by_label]))
        rows = result["controls"][1:]
        self.assertEqual([row.get("name") for row in rows], ["Subject", None, "To"])
        self.assertNotIn("salary", json.dumps(result))
        self.assertNotIn("boss@", json.dumps(result))
        self.assertEqual(rows[0]["actions"], ["set_value", "focus"])

    def test_unknown_password_status_is_fail_closed(self):
        child = Element("Button", AssertionError("Unknown privacy state"), password=None, patterns={"Invoke": Invoke()})
        result = self.read(Element(children=[child]))
        self.assertEqual(child.name_reads, 0)
        self.assertEqual(result["controls"][1]["redacted"], "unverified_password_status")
        self.assertNotIn("key", result["controls"][1])

    def test_document_custom_names_omitted_but_structural_children_visible(self):
        button = Element("Button", "Save")
        document = Element("Document", AssertionError("Document name forbidden"), children=[button])
        custom = Element("Custom", AssertionError("Custom name forbidden"), children=[document])
        result = self.read(Element(children=[custom]))
        self.assertEqual((custom.name_reads, document.name_reads), (0, 0))
        self.assertIn("Save", [row.get("name") for row in result["controls"]])

    def test_offscreen_labels_and_other_process_elements_are_not_read(self):
        invisible = Element("Button", AssertionError("Invisible labels omitted"), visible=False)
        alien = Element("Button", AssertionError("Another process"), pid=999)
        result = self.read(Element(children=[invisible, alien]))
        self.assertEqual((invisible.name_reads, alien.name_reads), (0, 0))
        self.assertEqual(len(result["controls"]), 2)

    def test_labels_are_cleaned_and_bounded(self):
        result = self.read(Element(children=[Element("Button", "Save\x1b[2J\u202e" + "x" * 1000)]))
        name = result["controls"][1]["name"]
        self.assertLessEqual(len(name), 80)
        self.assertNotIn("\x1b", name)
        self.assertNotIn("\u202e", name)

    def test_large_tree_and_depth_are_bounded(self):
        result = self.read(Element(children=[Element("Button", "x") for _ in range(300)]))
        self.assertLessEqual(len(result["controls"]), backend.READ_ELEMENTS)
        self.assertTrue(result["truncated"])
        root = Element()
        for _ in range(20):
            root = Element(children=[root])
        result = self.read(root)
        self.assertLessEqual(max(row["depth"] for row in result["controls"]), backend.READ_DEPTH)
        self.assertTrue(result["truncated"])
        controls, truncated = backend.walk_controls(root, UI(root), 10, -1)
        self.assertEqual(controls, [])
        self.assertTrue(truncated)

    def test_actions_keys_and_safe_state(self):
        box = Element("CheckBox", "Word wrap", patterns={"Toggle": Toggle(1)})
        menu = Element("MenuItem", "Format", patterns={"ExpandCollapse": Expand(0)})
        leaf = Element("MenuItem", "Font", patterns={"ExpandCollapse": Expand(3), "Invoke": Invoke()})
        combo = Element("ComboBox", "Size", patterns={"Value": Value("12", readonly=True), "ExpandCollapse": Expand(0)})
        pane = Element("List", "Files", patterns={"Scroll": Scroll(20.0)})
        rows = self.read(Element(children=[box, menu, leaf, combo, pane]))["controls"][1:]
        self.assertEqual((rows[0]["actions"], rows[0]["toggle"]), (["toggle"], "on"))
        self.assertEqual((rows[1]["actions"], rows[1]["expanded"]), (["expand"], False))
        self.assertEqual(rows[2]["actions"], ["invoke"])  # A leaf menu item has nothing to open.
        self.assertEqual((rows[3]["value"], rows[3]["actions"]), ("12", ["expand"]))
        self.assertEqual((rows[4]["actions"], rows[4]["scroll"]), (["scroll"], 20.0))
        self.assertEqual(rows[0]["key"], box.key)

    def test_stale_handle_pid_and_malformed_requests(self):
        for root in (Element(pid=20), Element(handle=101)):
            with self.subTest(pid=root.CurrentProcessId, handle=root.CurrentNativeWindowHandle):
                self.assertEqual(self.read(root)["status"], "stale_window")
        for request in ({"handle": "100"}, {"handle": 0}, {"handle": True}, {}, None):
            with self.subTest(request=request):
                self.assertEqual(backend.read_handle(request, native=Native(), ui=UI(Element()))["status"], "error")
        native = Native()
        native.entries.clear()
        self.assertEqual(self.read(Element(), native)["status"], "stale_window")


class ActTests(Offline):
    def test_invoke_toggle_select_expand_by_key(self):
        invoke, toggle, select, expand = Invoke(), Toggle(0), Selection(), Expand(0)
        button = Element("Button", "Save", patterns={"Invoke": invoke})
        box = Element("CheckBox", "Wrap", patterns={"Toggle": toggle})
        tab = Element("TabItem", "View", patterns={"SelectionItem": select})
        menu = Element("MenuItem", "Format", patterns={"ExpandCollapse": expand})
        root = Element(children=[button, box, tab, menu])
        self.assertEqual(self.act(root, button, "invoke")["status"], "ok")
        self.assertEqual(invoke.calls, 1)
        self.assertEqual(self.act(root, box, "toggle", state="on")["state"]["toggle"], "on")
        self.assertEqual(self.act(root, box, "toggle", state="on")["state"]["toggle"], "on")  # Already on: unchanged.
        self.assertEqual(toggle.calls, 1)
        self.assertTrue(self.act(root, tab, "select")["state"]["selected"])
        self.assertTrue(self.act(root, menu, "expand")["state"]["expanded"])
        self.assertFalse(self.act(root, menu, "collapse")["state"]["expanded"])

    def test_set_value_reports_only_whether_it_matches(self):
        good = Element("Edit", "Subject", patterns={"Value": Value("")})
        bad = Element("Edit", "Body", patterns={"Value": Value("", garble=True)})
        locked = Element("Edit", "Total", patterns={"Value": Value("12", readonly=True)})
        root = Element(children=[good, bad, locked])
        result = self.act(root, good, "set_value", text="Lunch at noon")
        self.assertEqual((result["status"], result["value_matches"]), ("ok", True))
        self.assertNotIn("Lunch", json.dumps(result))
        self.assertFalse(self.act(root, bad, "set_value", text="Lunch at noon")["value_matches"])
        self.assertEqual(self.act(root, locked, "set_value", text="13")["status"], "unsupported")

    def test_password_unknown_status_disabled_and_missing_elements_are_refused(self):
        invoke = Invoke()
        password = Element("Edit", "Password", password=True, patterns={"Value": Value("")})
        unknown = Element("Button", "OK", password=None, patterns={"Invoke": invoke})
        disabled = Element("Button", "Apply", enabled=False, patterns={"Invoke": invoke})
        alien = Element("Button", "Other", pid=999, patterns={"Invoke": invoke})
        root = Element(children=[password, unknown, disabled, alien])
        self.assertEqual(self.act(root, password, "set_value", text="hunter2")["status"], "denied")
        self.assertEqual(password.patterns["Value"].CurrentValue, "")
        self.assertEqual(self.act(root, unknown, "invoke")["status"], "denied")
        self.assertEqual(self.act(root, disabled, "invoke")["status"], "disabled")
        self.assertEqual(self.act(root, alien, "invoke")["status"], "stale")
        self.assertEqual(self.act(root, "42.999999", "invoke")["status"], "stale")
        self.assertEqual(invoke.calls, 0)

    def test_unsupported_patterns_and_malformed_requests(self):
        label = Element("Button", "Plain")
        root = Element(children=[label])
        self.assertEqual(self.act(root, label, "invoke")["status"], "unsupported")
        for options in ({"action": "type"}, {"action": "set_value"}, {"action": "set_value", "text": "x" * 3000},
                        {"action": "scroll", "direction": "sideways"}, {"action": "toggle", "state": "maybe"}):
            with self.subTest(options=options):
                request = {"handle": 100, "key": label.key, **options}
                self.assertEqual(backend.act_handle(request, native=Native(), ui=UI(root))["status"], "error")

    def test_scroll_reports_whether_it_moved_and_focus(self):
        scroll = Scroll(0.0)
        pane = Element("List", "Files", patterns={"Scroll": scroll})
        field = Element("Edit", "Search", patterns={"Value": Value("")}, focusable=True)
        root = Element(children=[pane, field])
        self.assertTrue(self.act(root, pane, "scroll", direction="down")["moved"])
        self.assertTrue(self.act(root, pane, "scroll", direction="up")["moved"])
        self.assertFalse(self.act(root, pane, "scroll", direction="up")["moved"])  # Already at the top.
        self.assertTrue(self.act(root, field, "focus")["focused"])

    def test_a_button_that_closes_its_window_still_reports(self):
        root = Element(children=[])
        button = Element("Button", "OK", patterns={"Invoke": Invoke(on_invoke=lambda: root.children.clear())})
        root.children.append(button)
        self.assertEqual(self.act(root, button, "invoke")["status"], "ok")


class WorkerTests(Offline):
    def test_worker_timeout_kills_only_fixed_worker_and_does_not_expose_stderr(self):
        process = Mock(returncode=0)
        process.communicate.side_effect = [subprocess.TimeoutExpired("worker", 5), (b"", None)]
        with patch("noria.desktop.session.subprocess.Popen", return_value=process) as spawn:
            result = run_worker({"operation": "read_handle", "handle": 100})
        self.assertEqual(result, {"status": "timeout"})
        self.assertEqual(spawn.call_args.args[0][-2:], ["-m", "noria.desktop.worker"])
        self.assertFalse(spawn.call_args.kwargs["shell"])
        self.assertEqual(spawn.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(process.communicate.call_args_list[0].kwargs["timeout"], 5)
        process.kill.assert_called_once_with()

    def test_native_visibility_excludes_minimized_cloaked_or_unknown_windows(self):
        for visible, iconic, cloaked, status, expected in (
            (True, False, 0, 0, True), (False, False, 0, 0, False),
            (True, True, 0, 0, False), (True, False, 1, 0, False),
            (True, False, 2, 0, False), (True, False, 4, 0, False),
            (True, False, 0, -1, False),
        ):
            with self.subTest(visible=visible, iconic=iconic, cloaked=cloaked, status=status):
                native = object.__new__(backend.NativeWindows)
                native.user = Mock()
                native.user.IsWindow.return_value = True
                native.user.IsWindowVisible.return_value = visible
                native.user.IsIconic.return_value = iconic
                native.dwm = Mock()

                def attribute(handle, key, pointer, size):
                    self.assertEqual(key, 14)
                    pointer._obj.value = cloaked
                    return status

                native.dwm.DwmGetWindowAttribute.side_effect = attribute
                self.assertIs(native.is_observable(100), expected)
                if not expected:
                    native.process_info = Mock()
                    self.assertIsNone(native.window_info(100))
                    native.process_info.assert_not_called()

    def test_visibility_fails_closed_on_dwm_error(self):
        native = object.__new__(backend.NativeWindows)
        native.user = Mock()
        native.user.IsWindow.return_value = True
        native.user.IsWindowVisible.return_value = True
        native.user.IsIconic.return_value = False
        native.dwm = Mock()
        native.dwm.DwmGetWindowAttribute.side_effect = OSError("not available")
        self.assertFalse(native.is_observable(100))

    def test_keyboard_interrupt_kills_and_reaps_only_worker_with_bounded_wait(self):
        for final in ((b"", None), subprocess.TimeoutExpired("worker", .5)):
            with self.subTest(final=final):
                process = Mock(returncode=0)
                process.poll.return_value = None
                process.communicate.side_effect = [KeyboardInterrupt(), final]
                with patch("noria.desktop.session.subprocess.Popen", return_value=process), self.assertRaises(KeyboardInterrupt):
                    run_worker({"operation": "read_handle", "handle": 100})
                process.kill.assert_called_once_with()
                self.assertEqual(process.communicate.call_args_list[1].kwargs, {"timeout": .5})
                process.stdin.close.assert_called_once_with()
                process.stdout.close.assert_called_once_with()

    def test_worker_valid_json_and_oversized_output_handled(self):
        from noria.desktop.session import MAX_OUTPUT_BYTES
        for output, expected in ((b'{"status":"ok","controls":[],"truncated":false}', "ok"),
                                 (b"x" * (MAX_OUTPUT_BYTES + 1), "error"), (b"not-json", "error")):
            with self.subTest(expected=expected):
                process = Mock(returncode=0)
                process.communicate.return_value = (output, None)
                with patch("noria.desktop.session.subprocess.Popen", return_value=process):
                    self.assertEqual(run_worker({"operation": "read_handle", "handle": 100})["status"], expected)

    def test_worker_runs_only_its_two_fixed_operations(self):
        from noria.desktop import worker
        snapshot = {"status": "ok", "controls": [], "truncated": False}
        acted = {"status": "ok", "state": {}}
        for request, expected in (({"operation": "read_handle", "handle": 100}, snapshot),
                                  ({"operation": "act_handle", "handle": 100, "key": "1.2", "action": "invoke"}, acted),
                                  ({"operation": "inspect_handle", "handle": 100}, {"status": "error"}),
                                  ({"operation": "set_control_text", "text": "typed"}, {"status": "error"}),
                                  ({"operation": "list_windows", "scope": ["notepad"]}, {"status": "error"}),
                                  ([], {"status": "error"})):
            with self.subTest(request=request):
                stdin, stdout = Mock(), Mock()
                stdin.buffer.read.return_value = json.dumps(request).encode("utf-8")
                with patch("noria.desktop.backend.read_handle", return_value=snapshot) as read, \
                        patch("noria.desktop.backend.act_handle", return_value=acted) as act, \
                        patch.object(worker.sys, "stdin", stdin), patch.object(worker.sys, "stdout", stdout):
                    worker.main()
                self.assertEqual(json.loads(stdout.buffer.write.call_args.args[0]), expected)
                self.assertEqual(read.called, isinstance(request, dict) and request.get("operation") == "read_handle")
                self.assertEqual(act.called, isinstance(request, dict) and request.get("operation") == "act_handle")


if __name__ == "__main__":
    unittest.main()
