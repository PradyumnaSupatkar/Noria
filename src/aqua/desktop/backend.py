"""Read-only Win32 identity checks and a bounded native UI Automation walk of one window.

Imported by the isolated worker. There are deliberately no UI input/control
patterns here: no Invoke, SetValue, focus, keys, clicks, screenshots, or text APIs.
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


def walk_controls(root, ui, root_pid, deadline):
    queue, controls, truncated = deque([(root, 0, None)]), [], False
    visited = 0
    while queue and visited < MAX_ELEMENTS:
        if perf_counter() >= deadline:
            return controls, True
        element, depth, parent = queue.popleft()
        visited += 1
        row, descend = safe_control(element, ui, root_pid, depth, parent)
        if row is None:
            continue
        index = len(controls)
        controls.append(row)
        truncated = truncated or bool(row.get("name_truncated"))
        if not descend:
            continue
        if depth >= MAX_DEPTH:
            truncated = True
            continue
        try:
            child = ui.first_child(element)
            while child:
                if len(queue) + visited >= MAX_ELEMENTS or perf_counter() >= deadline:
                    truncated = True
                    break
                queue.append((child, depth + 1, index))
                child = ui.next_sibling(child)
        except Exception:
            truncated = True
    return controls, truncated or bool(queue)


def inspect_handle(request, *, native=None, ui=None):
    """Read-only snapshot of any visible top-level window, for the action engine.

    Names only for label-type controls, never Edit/Document values or password
    fields, and child elements from other processes are skipped.
    """
    try:
        handle = request.get("handle") if type(request) is dict else None
        if type(handle) is not int or handle <= 0:
            return {"status": "error"}
        native = native or NativeWindows()
        info = native.window_info(handle)
        if info is None:
            return {"status": "stale_window"}
        ui = ui or UIAutomation()
        root = ui.bind(handle)
        if int(root.CurrentProcessId) != info["pid"] or int(root.CurrentNativeWindowHandle) != handle:
            return {"status": "stale_window"}
        controls, truncated = walk_controls(root, ui, info["pid"], perf_counter() + SOFT_SECONDS)
        return {"status": "ok", "controls": controls, "truncated": truncated}
    except BackendUnavailable:
        return {"status": "unavailable"}
    except Exception:
        return {"status": "error"}
