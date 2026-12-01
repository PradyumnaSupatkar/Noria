"""A throwaway file sandbox for tests and the benchmark: the user's places as folders inside one temporary
folder, a fake Recycle Bin and Explorer (FakeShell), and a fixed clock. Nothing outside it is touched.
"""

from datetime import datetime
import ntpath
import os

from .disk import Files
from .scope import DRIVE_PLACE, PLACE_LABELS, FileScope
from .shell import FakeShell

# The sandbox's "now": a fixed afternoon, so "today" and "yesterday" never depend on when a run starts.
FIXED_NOW = datetime(2026, 11, 20, 15, 0).timestamp()
DAY = 86400.0


def make_sandbox(root: str, *, desktop=None, now: float = FIXED_NOW) -> Files:
    """Files for a sandbox under ``root``: user/<Desktop|Documents|...>, D (the D: drive), and outside the
    scope Windows, user/AppData and bin (the fake Recycle Bin)."""
    places = {label: ntpath.join(root, "user", label) for label in PLACE_LABELS}
    places[DRIVE_PLACE] = ntpath.join(root, "D")
    forbidden = [ntpath.join(root, "Windows"), ntpath.join(root, "user", "AppData")]
    for folder in [*places.values(), *forbidden]:
        os.makedirs(folder, exist_ok=True)
    return Files(FileScope(places, forbidden), FakeShell(ntpath.join(root, "bin"), desktop),
                 clock=lambda: now, birth_time=False, scan_seconds=30.0)


def sandbox_path(files: Files, relative: str) -> str:
    """"Downloads/budget.xlsx" -> the sandbox path; "D:/Books/a.pdf" -> under the sandbox's D;
    "Windows/x" and "AppData/x" -> the refused folders."""
    relative = relative.replace("/", "\\")
    head, _sep, rest = relative.partition("\\")
    if head.upper() in {"D:", "D"}:
        place = files.scope.place("D:")
        return ntpath.join(place.path, rest)
    place = files.scope.place(head)
    if place is not None:
        return ntpath.join(place.path, rest) if rest else place.path
    root = ntpath.dirname(ntpath.dirname(files.scope.place("Documents").path))
    if head.casefold() == "appdata":
        return ntpath.join(root, "user", "AppData", rest)
    return ntpath.join(root, relative)


def populate(files: Files, items, *, now: float = FIXED_NOW) -> dict:
    """Create items: {"path": "Downloads/a.pdf", "text": "...", "folder": bool, "age_days": 0.1,
    "hidden": bool}. Returns {relative path: real path}."""
    made = {}
    for item in items:
        path = sandbox_path(files, item["path"])
        if item.get("folder"):
            os.makedirs(path, exist_ok=True)
        else:
            os.makedirs(ntpath.dirname(path), exist_ok=True)
            if os.path.exists(path):
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(path, 0x80)  # A hidden file is written again.
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(item.get("text", "x"))
        when = now - float(item.get("age_days", 3.0)) * DAY
        os.utime(path, (when, when))
        if item.get("hidden"):
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(path, 0x2)
        made[item["path"]] = path
    return made


def tree(files: Files) -> set[str]:
    """Every file and folder in the sandbox's places, as "Label\\relative" (for comparing before and after)."""
    found = set()
    for place in files.scope.places:
        for folder, folders, names in os.walk(place.path):
            for name in folders + names:
                full = ntpath.join(folder, name)
                if files.scope.place_of(full) is place:
                    found.add(files.scope.where(full))
    return found
