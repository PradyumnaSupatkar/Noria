"""Win32 identity checks, a bounded UI Automation walk of one window, and one action at a time.

Imported by the isolated worker. Reads follow the redaction rules below. The only actions are
UI Automation patterns on one element identified by its runtime key (Invoke, Toggle,
SelectionItem, ExpandCollapse, Value.SetValue, Scroll, SetFocus); there are no screen
coordinates, mouse clicks, screenshots or text reads, and the risk rules live in the host
(aqua.agent.policy), which decides before the worker is asked.
"""

from collections import deque
import ctypes
from ctypes import wintypes
import os
import sys
from time import perf_counter
import unicodedata

MAX_ELEMENTS = 32
MAX_DEPTH = 8
SOFT_SECONDS = 3.5
LABEL_TYPES = frozenset({"Button", "CheckBox", "RadioButton", "Menu", "MenuBar",
                         "MenuItem", "Tab", "TabItem", "ToolBar", "TitleBar", "Window"})
PRUNED_TYPES = frozenset({"Edit", "Text"})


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
        )
        for function, args, result in signatures:
            function.argtypes, function.restype = args, result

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
    """Password status precedes *all* names; input/document values are never read.
    Elements hosted by another process than the window's own are skipped."""
    try:
        pid = int(element.CurrentProcessId)
        if pid != root_pid:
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
        return row, False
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
# (an edit field only its label, never its contents), and controls Aqua can act on get an opaque
# key and their safe state. Values are shown only for combo boxes, sliders and similar.
NAMED_TYPES = LABEL_TYPES | frozenset({"ComboBox", "ListItem", "Hyperlink", "TreeItem", "SplitButton", "Slider",
                                       "Spinner", "DataItem", "Group", "List", "Tree", "Header", "HeaderItem",
                                       "AppBar", "Edit"})
SAFE_VALUE_TYPES = frozenset({"ComboBox", "Slider", "Spinner", "ProgressBar"})
READ_ELEMENTS = 150
READ_DEPTH = 12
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
    """safe_control's row, plus a label for more control types and, for controls Aqua can act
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
    actions, state = control_state(element, ui, kind)
    if actions:
        try:
            row["key"] = _key(element)
            row["actions"] = actions
            row.update(state)
        except Exception:
            pass
    return row, descend


def _window_root(request, native, ui):
    """((native info, root element, ui), None), or (None, an error result)."""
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
    return (info, root, ui), None


def read_handle(request, *, native=None, ui=None):
    """The window's controls for read_window and the UI tools (see ui_control)."""
    try:
        found, error = _window_root(request, native, ui)
        if error is not None:
            return error
        info, root, ui = found
        controls, truncated = walk_controls(root, ui, info["pid"], perf_counter() + SOFT_SECONDS,
                                            describe=ui_control, limit=READ_ELEMENTS, max_depth=READ_DEPTH)
        return {"status": "ok", "controls": controls, "truncated": truncated}
    except BackendUnavailable:
        return {"status": "unavailable"}
    except Exception:
        return {"status": "error"}


def find_element(root, ui, root_pid, key, deadline):
    """The element with this runtime key, found the way read_handle walks (same process only,
    never inside password fields, edit fields or text)."""
    queue, visited = deque([(root, 0)]), 0
    while queue and visited < READ_ELEMENTS * 2 and perf_counter() < deadline:
        element, depth = queue.popleft()
        visited += 1
        try:
            if int(element.CurrentProcessId) != root_pid:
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
        info, root, ui = found
        element = find_element(root, ui, info["pid"], key, perf_counter() + SOFT_SECONDS)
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
            after = float(pattern.CurrentVerticalScrollPercent), float(pattern.CurrentHorizontalScrollPercent)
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
