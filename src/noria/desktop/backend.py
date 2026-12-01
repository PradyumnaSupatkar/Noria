"""Win32 identity checks, a bounded UI Automation walk of one window, and one action at a time.

Imported by the isolated worker. Reads follow the redaction rules below. The only actions are
UI Automation patterns on one element identified by its runtime key (Invoke, Toggle,
SelectionItem, ExpandCollapse, Value.SetValue, Scroll, SetFocus); there are no screen
coordinates, mouse clicks, screenshots or text reads, and the risk rules live in the host
(noria.agent.policy), which decides before the worker is asked.
"""

from collections import deque
import ctypes
from ctypes import wintypes
import os
import sys
from time import perf_counter, sleep
import unicodedata

MAX_ELEMENTS = 32
MAX_DEPTH = 8
SOFT_SECONDS = 3.5
LABEL_TYPES = frozenset({"Button", "CheckBox", "RadioButton", "Menu", "MenuBar",
                         "MenuItem", "Tab", "TabItem", "ToolBar", "TitleBar", "Window"})
PRUNED_TYPES = frozenset({"Edit", "Text"})
# Never labelled from their AutomationId or tooltip either (contents could show there).
PRIVATE_TYPES = frozenset({"Edit", "Text", "Document"})


class BackendUnavailable(RuntimeError):
    pass


def clean_label(value, maximum=80):
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if unicodedata.category(ch) not in {"Cc", "Cf"})[:maximum]


class _FILETIME(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]


class NativeWindows:
    def __init__(self):
        if os.name != "nt":
            raise BackendUnavailable("Windows UI Automation requires Windows.")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self.dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        except OSError as exc:
            raise BackendUnavailable("Window visibility cannot be verified.") from exc
        signatures = (
            (self.user.IsWindow, [wintypes.HWND], wintypes.BOOL),
            (self.user.IsWindowVisible, [wintypes.HWND], wintypes.BOOL),
            (self.user.IsIconic, [wintypes.HWND], wintypes.BOOL),
            (self.dwm.DwmGetWindowAttribute, [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p,
                                            wintypes.DWORD], wintypes.LONG),
            (self.user.GetWindowThreadProcessId, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            (self.kernel.OpenProcess, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            (self.kernel.CloseHandle, [wintypes.HANDLE], wintypes.BOOL),
            (self.kernel.QueryFullProcessImageNameW, [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            (self.kernel.GetProcessTimes, [wintypes.HANDLE, *[ctypes.POINTER(_FILETIME)] * 4], wintypes.BOOL),
            (self.user.GetWindow, [wintypes.HWND, wintypes.UINT], wintypes.HWND),
            (self.user.GetClassNameW, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        )
        for function, args, result in signatures:
            function.argtypes, function.restype = args, result
        self.callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes, self.user.EnumWindows.restype = [self.callback_type, wintypes.LPARAM], wintypes.BOOL

    def owned_popups(self, handle, pids):
        """Visible popups of the window (menus, flyouts): top-level windows it owns, or popup-class
        windows of its processes. At most four, never the window itself."""
        found = []

        def visit(other, _parameter):
            other = int(other)
            if other == handle or len(found) >= MAX_POPUPS or not self.is_observable(other):
                return True
            pid = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(other, ctypes.byref(pid))
            if pid.value not in pids:
                return True
            name = ctypes.create_unicode_buffer(128)
            self.user.GetClassNameW(other, name, 128)
            owner = int(self.user.GetWindow(other, 4) or 0)  # GW_OWNER
            if owner == handle or "popup" in name.value.casefold() or name.value == "#32768":
                found.append(other)
            return True

        try:
            self.user.EnumWindows(self.callback_type(visit), 0)
        except (OSError, ValueError, TypeError):
            return []
        return found

    def is_observable(self, handle):
        """Fail closed for minimized, cloaked/other-desktop, or unknown windows."""
        try:
            if (not self.user.IsWindow(handle) or not self.user.IsWindowVisible(handle)
                    or self.user.IsIconic(handle)):
                return False
            cloaked = wintypes.DWORD()
            status = self.dwm.DwmGetWindowAttribute(handle, 14, ctypes.byref(cloaked),
                                                    ctypes.sizeof(cloaked))  # DWMWA_CLOAKED
            return status == 0 and cloaked.value == 0
        except (OSError, ValueError, TypeError):
            return False

    def process_info(self, pid):
        process = self.kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION only.
        if not process:
            return None
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if not self.kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                return None
            creation, exit_time, kernel_time, user_time = (_FILETIME() for _ in range(4))
            if not self.kernel.GetProcessTimes(process, ctypes.byref(creation), ctypes.byref(exit_time),
                                               ctypes.byref(kernel_time), ctypes.byref(user_time)):
                return None
            return {"pid": int(pid), "created": (int(creation.high) << 32) | int(creation.low),
                    "image": buffer.value}
        finally:
            self.kernel.CloseHandle(process)

    def window_info(self, handle):
        if not self.is_observable(handle):
            return None
        pid = wintypes.DWORD()
        self.user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        info = self.process_info(pid.value)
        if info is not None:
            info["handle"] = int(handle)
        return info


class UIAutomation:
    def __init__(self):
        try:
            # Lazy MTA initialization happens only in the isolated, windowless worker.
            sys.coinit_flags = 0  # COINIT_MULTITHREADED before either COM library loads.
            from pywinauto.uia_defines import IUIA
            self.api = IUIA()
            self.walker = self.api.iuia.ControlViewWalker
        except (ImportError, OSError) as exc:
            raise BackendUnavailable("Install the approved desktop dependency.") from exc

    def bind(self, handle):
        return self.api.iuia.ElementFromHandle(handle)

    def control_type(self, element):
        return self.api.known_control_type_ids.get(element.CurrentControlType, "Unknown")

    def first_child(self, element):
        return self.walker.GetFirstChildElement(element)

    def next_sibling(self, element):
        return self.walker.GetNextSiblingElement(element)

    def pattern(self, element, name):
        """The element's UIA pattern interface (Invoke, Toggle, Value, ...), or None."""
        try:
            from pywinauto.uia_defines import get_elem_interface
            return get_elem_interface(element, name)
        except Exception:
            return None


def _property(element, name):
    try:
        value = getattr(element, name)
        return bool(value) if type(value) is bool or (type(value) is int and value in (0, 1)) else None
    except Exception:
        return None


def safe_control(element, ui, root_pid, depth, parent_index):
    """Password status precedes *all* names; input/document values are never read. Elements of
    other processes than the window's own (``root_pid``, or a set with the app it hosts) are
    skipped. An offscreen or hidden element shows no name, but its children are still walked
    (a menu's popup reports itself offscreen while its items are on screen)."""
    allowed = root_pid if isinstance(root_pid, (set, frozenset)) else {root_pid}
    try:
        pid = int(element.CurrentProcessId)
        if pid not in allowed:
            return None, False
        password = _property(element, "CurrentIsPassword")
        kind = ui.control_type(element)
    except Exception:
        return None, False
    row = {"control_type": kind, "depth": depth, "parent_index": parent_index,
           "password": password, "enabled": _property(element, "CurrentIsEnabled"),
           "visible": None}
    offscreen = _property(element, "CurrentIsOffscreen")
    row["visible"] = None if offscreen is None else not offscreen
    if password is not False:
        row["redacted"] = "password" if password else "unverified_password_status"
        return row, False
    if row["visible"] is not True:
        row["redacted"] = "offscreen" if row["visible"] is False else "unavailable"
        return row, kind not in PRUNED_TYPES
    if kind in LABEL_TYPES:
        try:
            name = element.CurrentName
            row["name"] = clean_label(name)
            row["name_truncated"] = isinstance(name, str) and len(name) > 80
        except Exception:
            row["redacted"] = "unavailable"
    else:
        row["redacted"] = "text_input" if kind == "Edit" else "document_text" if kind == "Text" else "content_name"
    return row, kind not in PRUNED_TYPES




def walk_controls(root, ui, root_pid, deadline, *, describe=safe_control, limit=MAX_ELEMENTS, max_depth=MAX_DEPTH):
    queue, controls, truncated = deque([(root, 0, None)]), [], False
    visited = 0
    while queue and visited < limit:
        if perf_counter() >= deadline:
            return controls, True
        element, depth, parent = queue.popleft()
        visited += 1
        row, descend = describe(element, ui, root_pid, depth, parent)
        if row is None:
            continue
        index = len(controls)
        controls.append(row)
        truncated = truncated or bool(row.get("name_truncated"))
        if not descend:
            continue
        if depth >= max_depth:
            truncated = True
            continue
        try:
            child = ui.first_child(element)
            while child:
                if len(queue) + visited >= limit or perf_counter() >= deadline:
                    truncated = True
                    break
                queue.append((child, depth + 1, index))
                child = ui.next_sibling(child)
        except Exception:
            truncated = True
    return controls, truncated or bool(queue)


# -- UI control (read_window, click, set_field, scroll) -------------------------------------------
# Every rule of safe_control applies first; on top of it, these control types may show their name
# (an edit field only its label, never its contents), and controls Noria can act on get an opaque
# key and their safe state. Values are shown only for combo boxes, sliders and similar.
NAMED_TYPES = LABEL_TYPES | frozenset({"ComboBox", "ListItem", "Hyperlink", "TreeItem", "SplitButton", "Slider",
                                       "Spinner", "DataItem", "Group", "List", "Tree", "Header", "HeaderItem",
                                       "AppBar", "Edit"})
SAFE_VALUE_TYPES = frozenset({"ComboBox", "Slider", "Spinner", "ProgressBar"})
READ_ELEMENTS = 300
READ_DEPTH = 16
MAX_POPUPS = 4
POPUP_ELEMENTS = 80
# A frame window (ApplicationFrameHost) hosts the app's content in a CoreWindow of another process.
HOSTED_CLASSES = frozenset({"Windows.UI.Core.CoreWindow"})
MAX_SET_TEXT = 2000
ACTIONS = frozenset({"invoke", "toggle", "select", "expand", "collapse", "set_value", "scroll", "focus"})
_TOGGLE = {0: "off", 1: "on", 2: "mixed"}
# UIA ScrollAmount: 0 large decrement, 2 no amount, 3 large increment.
_SCROLL = {"down": (2, 3), "up": (2, 0), "right": (3, 2), "left": (0, 2)}


def _key(element) -> str:
    values = tuple(int(x) for x in element.GetRuntimeId())
    if not values or len(values) > 32:
        raise ValueError("Invalid runtime identity.")
    return ".".join(str(x) for x in values)


def _same_text(value, text) -> bool:
    def normal(v):
        return " ".join(str(v).replace("\r\n", "\n").replace("\r", "\n").split())
    return isinstance(value, str) and normal(value) == normal(text)


def _value(element, ui):
    pattern = ui.pattern(element, "Value")
    try:
        return None if pattern is None else str(pattern.CurrentValue)
    except Exception:
        return None


def _edit_label(element, ui) -> str:
    """An edit field's label: its LabeledBy element's name, else its own name unless that name is
    (or holds) the field's contents. The contents are compared here and never returned."""
    try:
        labeled = element.CurrentLabeledBy
        name = labeled.CurrentName if labeled else ""
        if isinstance(name, str) and name.strip():
            return name
    except Exception:
        pass
    try:
        name = element.CurrentName
    except Exception:
        return ""
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        return ""
    value = _value(element, ui)
    if value is not None and value.strip():
        folded, held = name.strip().casefold(), value.strip().casefold()
        if folded == held or (len(held) >= 3 and held in folded) or (len(folded) >= 3 and folded in held):
            return ""
    return name


def control_state(element, ui, kind: str) -> tuple[list[str], dict]:
    """(actions, safe state) from the element's UIA patterns; each pattern read on its own."""
    actions, state = [], {}

    def invoke(_p):
        actions.append("invoke")

    def toggle(p):
        actions.append("toggle")
        state["toggle"] = _TOGGLE.get(int(p.CurrentToggleState), "mixed")

    def select(p):
        actions.append("select")
        state["selected"] = bool(p.CurrentIsSelected)

    def expand(p):
        value = int(p.CurrentExpandCollapseState)
        if value != 3:  # 3: a leaf node, nothing to open
            actions.append("expand")
            state["expanded"] = value in (1, 2)

    def value(p):
        if not bool(p.CurrentIsReadOnly):
            actions.append("set_value")
        if kind in SAFE_VALUE_TYPES:
            state["value"] = clean_label(str(p.CurrentValue), 80)

    def scroll(p):
        if bool(p.CurrentVerticallyScrollable) or bool(p.CurrentHorizontallyScrollable):
            actions.append("scroll")
            state["scroll"] = round(float(p.CurrentVerticalScrollPercent), 1)

    for name, use in (("Invoke", invoke), ("Toggle", toggle), ("SelectionItem", select),
                      ("ExpandCollapse", expand), ("Value", value), ("Scroll", scroll)):
        pattern = ui.pattern(element, name)
        if pattern is None:
            continue
        try:
            use(pattern)
        except Exception:
            pass
    if _property(element, "CurrentIsKeyboardFocusable") and kind in {"Edit", "ComboBox", "Document"}:
        actions.append("focus")
    return actions, state


def ui_control(element, ui, root_pid, depth, parent_index):
    """safe_control's row, plus a label for more control types and, for controls Noria can act
    on, a key, the actions and the safe state. Nothing more is read from a password field,
    an element of unknown password status, or anything hidden or offscreen."""
    row, descend = safe_control(element, ui, root_pid, depth, parent_index)
    if row is None or row.get("password") is not False or row.get("visible") is not True:
        return row, descend
    kind = row["control_type"]
    if "name" not in row and kind in NAMED_TYPES:
        try:
            name = _edit_label(element, ui) if kind == "Edit" else element.CurrentName
        except Exception:
            name = ""
        if isinstance(name, str) and name.strip():
            row.pop("redacted", None)
            row["name"] = clean_label(name)
            row["name_truncated"] = len(name) > 80
    if not row.get("name") and kind not in PRIVATE_TYPES:
        # No name: what the app calls the control (AutomationId) and its tooltip, for labelling.
        for field, prop in (("automation_id", "CurrentAutomationId"), ("help", "CurrentHelpText")):
            try:
                value = getattr(element, prop)
            except Exception:
                value = ""
            if isinstance(value, str) and value.strip():
                row[field] = clean_label(value, 80)
    actions, state = control_state(element, ui, kind)
    if actions:
        try:
            row["key"] = _key(element)
            row["actions"] = actions
            row.update(state)
        except Exception:
            pass
    return row, descend


CHROMIUM_RENDERER = "Chrome_RenderWidgetHostHWND"
WAKE_SECONDS = 0.8


def chromium_renderers(handle: int) -> list[int]:
    """The renderer child windows of a Chromium or Electron window (Chrome, Brave, VS Code, Claude,
    Discord, Spotify, Slack, Teams), whose page content UI Automation sees only once woken."""
    user32, found = ctypes.windll.user32, []
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(child, _param):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(child, name, 64)
        if name.value == CHROMIUM_RENDERER and len(found) < 4:
            found.append(int(child))
        return True

    user32.EnumChildWindows(wintypes.HWND(handle), callback(visit), 0)
    return found


def wake_chromium(handle: int) -> bool:
    """Ask each renderer for its accessible object, as screen readers do: Chromium then builds its
    accessibility tree, so UI Automation sees the app's real controls (live: VS Code and Claude
    showed only Minimize, Maximize and Close before, 225 and 171 controls after). No system setting
    changes. True when a renderer answered."""

    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    iid = GUID(0x618736E0, 0x3C3D, 0x11CF, (ctypes.c_ubyte * 8)(0x81, 0x0C, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71))
    answered = False
    for renderer in chromium_renderers(handle):
        pointer = ctypes.c_void_p()
        try:
            result = ctypes.windll.oleacc.AccessibleObjectFromWindow(
                wintypes.HWND(renderer), wintypes.DWORD(0xFFFFFFFC), ctypes.byref(iid), ctypes.byref(pointer))
        except OSError:
            continue
        if result == 0 and pointer.value:
            answered = True
            table = ctypes.cast(ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(pointer)  # Release
    return answered


def _window_root(request, native, ui):
    """((native info, root element, ui, allowed pids, popup roots), None), or (None, an error result)."""
    handle = request.get("handle") if type(request) is dict else None
    if type(handle) is not int or handle <= 0:
        return None, {"status": "error"}
    native = native or NativeWindows()
    info = native.window_info(handle)
    if info is None:
        return None, {"status": "stale_window"}
    ui = ui or UIAutomation()
    root = ui.bind(handle)
    if int(root.CurrentProcessId) != info["pid"] or int(root.CurrentNativeWindowHandle) != handle:
        return None, {"status": "stale_window"}
    if request.get("wake", True) and type(native) is NativeWindows:
        try:
            if wake_chromium(handle) and _content_count(root, ui) <= 1:
                sleep(WAKE_SECONDS)  # The first time, Chromium builds its tree a moment later.
        except Exception:  # noqa: BLE001 - a window that is not Chromium, or one that does not answer
            pass
    pids = {info["pid"]} | _hosted_pids(root, ui)
    popups = []
    for popup in getattr(native, "owned_popups", lambda _h, _p: [])(handle, pids):
        try:
            element = ui.bind(popup)
            if int(element.CurrentProcessId) in pids:
                popups.append(element)
        except Exception:
            continue
    return (info, root, ui, frozenset(pids), popups), None


def _content_count(root, ui) -> int:
    """How many children the window's top element has (a sleeping Chromium window shows only its frame)."""
    count = 0
    try:
        child = ui.first_child(root)
        while child and count < 5:
            count += 1
            child = ui.next_sibling(child)
    except Exception:
        pass
    return count


def _hosted_pids(root, ui) -> set:
    """The process of the app a frame window hosts (Settings in ApplicationFrameHost)."""
    pids = set()
    try:
        child = ui.first_child(root)
        while child:
            try:
                if ui.control_type(child) == "Window" and getattr(child, "CurrentClassName", "") in HOSTED_CLASSES:
                    pids.add(int(child.CurrentProcessId))
            except Exception:
                pass
            child = ui.next_sibling(child)
    except Exception:
        pass
    return pids


def read_handle(request, *, native=None, ui=None):
    """The window's controls for read_window and the UI tools (see ui_control): open popups of the
    window first (a menu or flyout just opened), then the window, including the content of an app
    it hosts."""
    try:
        found, error = _window_root(request, native, ui)
        if error is not None:
            return error
        info, root, ui, pids, popups = found
        deadline = perf_counter() + SOFT_SECONDS
        controls, truncated = [], False
        for popup in popups:
            rows, cut = walk_controls(popup, ui, pids, deadline, describe=ui_control, limit=POPUP_ELEMENTS,
                                      max_depth=READ_DEPTH)
            offset = len(controls)
            for row in rows:
                row["popup"] = True
                if row.get("parent_index") is not None:
                    row["parent_index"] += offset
            controls += rows
            truncated = truncated or cut
        offset = len(controls)
        rows, cut = walk_controls(root, ui, pids, deadline, describe=ui_control,
                                  limit=max(READ_ELEMENTS - offset, 40), max_depth=READ_DEPTH)
        for row in rows:
            if row.get("parent_index") is not None:
                row["parent_index"] += offset
        return {"status": "ok", "controls": controls + rows, "truncated": truncated or cut}
    except BackendUnavailable:
        return {"status": "unavailable"}
    except Exception:
        return {"status": "error"}


def find_element(root, ui, root_pid, key, deadline):
    """The element with this runtime key, found the way read_handle walks (the window's processes
    only, never inside password fields, edit fields or text). ``root`` may be a list of roots
    (open popups, then the window)."""
    allowed = root_pid if isinstance(root_pid, (set, frozenset)) else {root_pid}
    queue, visited = deque([(element, 0) for element in (root if isinstance(root, list) else [root])]), 0
    while queue and visited < READ_ELEMENTS * 2 and perf_counter() < deadline:
        element, depth = queue.popleft()
        visited += 1
        try:
            if int(element.CurrentProcessId) not in allowed:
                continue
            if _key(element) == key:
                return element
            if _property(element, "CurrentIsPassword") is not False or ui.control_type(element) in PRUNED_TYPES:
                continue
        except Exception:
            continue
        if depth >= READ_DEPTH:
            continue
        try:
            child = ui.first_child(element)
            while child:
                queue.append((child, depth + 1))
                child = ui.next_sibling(child)
        except Exception:
            continue
    return None


_PATTERN_FOR = {"invoke": "Invoke", "toggle": "Toggle", "select": "SelectionItem", "expand": "ExpandCollapse",
                "collapse": "ExpandCollapse", "set_value": "Value", "scroll": "Scroll"}


def act_handle(request, *, native=None, ui=None):
    """One action on one element of the window, then its state. A password field (or unknown
    password status) is never acted on; set_value reports only whether the value now matches."""
    try:
        if type(request) is not dict:
            return {"status": "error"}
        key, action = request.get("key"), request.get("action")
        if type(key) is not str or not key or len(key) > 400 or action not in ACTIONS:
            return {"status": "error"}
        text = request.get("text")
        if action == "set_value" and (type(text) is not str or len(text) > MAX_SET_TEXT):
            return {"status": "error"}
        direction = request.get("direction", "down")
        if action == "scroll" and direction not in _SCROLL:
            return {"status": "error"}
        want = request.get("state")
        if want not in (None, "on", "off"):
            return {"status": "error"}
        found, error = _window_root(request, native, ui)
        if error is not None:
            return error
        info, root, ui, pids, popups = found
        element = find_element([*popups, root], ui, pids, key, perf_counter() + SOFT_SECONDS)
        if element is None:
            return {"status": "stale"}
        if _property(element, "CurrentIsPassword") is not False:
            return {"status": "denied"}
        if _property(element, "CurrentIsEnabled") is False:
            return {"status": "disabled"}
        kind = ui.control_type(element)
        if _property(element, "CurrentIsOffscreen") is not False and action != "scroll":
            item = ui.pattern(element, "ScrollItem")
            try:
                if item is not None:
                    item.ScrollIntoView()
            except Exception:
                pass
            if _property(element, "CurrentIsOffscreen") is not False:
                return {"status": "offscreen"}
        result = {"status": "ok"}
        name = _PATTERN_FOR.get(action)
        pattern = ui.pattern(element, name) if name else None
        if name and pattern is None:
            return {"status": "unsupported"}
        if action == "invoke":
            pattern.Invoke()
        elif action == "toggle":
            for _ in range(3):
                if want is not None and _TOGGLE.get(int(pattern.CurrentToggleState)) == want:
                    break
                pattern.Toggle()
                if want is None:
                    break
        elif action == "select":
            pattern.Select()
        elif action == "expand":
            pattern.Expand()
        elif action == "collapse":
            pattern.Collapse()
        elif action == "set_value":
            if bool(pattern.CurrentIsReadOnly):
                return {"status": "unsupported"}
            pattern.SetValue(text)
            result["value_matches"] = _same_text(_value(element, ui), text)
        elif action == "scroll":
            before = float(pattern.CurrentVerticalScrollPercent), float(pattern.CurrentHorizontalScrollPercent)
            pattern.Scroll(*_SCROLL[direction])
            after = before
            for _ in range(6):  # Apps update the position a little later (WinUI scrolls animate).
                after = float(pattern.CurrentVerticalScrollPercent), float(pattern.CurrentHorizontalScrollPercent)
                if after != before:
                    break
                sleep(.1)
            result["moved"] = after != before
        else:  # focus
            element.SetFocus()
            result["focused"] = _property(element, "CurrentHasKeyboardFocus") is True
        try:
            result["state"] = control_state(element, ui, kind)[1]
        except Exception:
            result["state"] = {}  # The element may be gone (e.g. a button that closed its window).
        return result
    except BackendUnavailable:
        return {"status": "unavailable"}
    except Exception:
        return {"status": "error"}


MAX_SELECTED = 100


def explorer_selection(request):
    """The folder and selected items of each tab of one File Explorer window (Shell.Application).
    Paths only; nothing inside the files is read."""
    handle = request.get("handle") if type(request) is dict else None
    if type(handle) is not int or handle <= 0:
        return {"status": "error"}
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    try:
        tabs = []
        title = ctypes.create_unicode_buffer(512)
        ctypes.windll.user32.GetWindowTextW(handle, title, 512)
        for window in win32com.client.Dispatch("Shell.Application").Windows():
            try:
                if int(window.HWND) != handle:
                    continue
                document = window.Document
                selected = [str(item.Path) for item in document.SelectedItems()]
                tabs.append({"name": clean_label(str(window.LocationName), 200),
                             "folder": str(document.Folder.Self.Path),
                             "paths": selected[:MAX_SELECTED], "count": len(selected)})
            except Exception:  # noqa: BLE001 - a tab that is not a folder view (Home, a web view)
                continue
        return {"status": "ok", "title": clean_label(title.value, 200), "tabs": tabs}
    finally:
        pythoncom.CoUninitialize()
