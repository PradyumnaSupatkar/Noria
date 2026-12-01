"""File and folder operations inside the scope, each checked on disk afterwards.

Nothing here deletes anything for good: removing goes to the Recycle Bin through the shell, and an
overwrite first sends the old item there. A change is reported only when the disk shows it.
"""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
import ntpath
import os
import re
import shutil
import time

from .scope import HIDDEN, SYSTEM, FileScope, ScopeError, inside

MAX_DEPTH = 10
MAX_SCANNED = 80_000
SCAN_SECONDS = 4.0
MATCH_AT = 0.74         # A name this close (typos allowed) counts as a match.
SKIP_FOLDERS = frozenset({"node_modules", "__pycache__", "site-packages", "appdata", "windowsapps",
                          "system volume information", "venv", "env", "bower_components", "dist-packages"})

# What people call a type of file -> its extensions.
KINDS = {
    "pdf": (".pdf",),
    "photo": (".jpg", ".jpeg", ".png", ".gif", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff", ".dng", ".cr2",
              ".nef", ".arw"),
    "video": (".mp4", ".mov", ".mkv", ".avi", ".wmv", ".webm", ".m4v", ".flv", ".3gp"),
    "music": (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma", ".opus"),
    "document": (".doc", ".docx", ".odt", ".rtf", ".txt", ".pdf", ".md", ".pages"),
    "word": (".doc", ".docx"),
    "spreadsheet": (".xls", ".xlsx", ".xlsm", ".csv", ".ods"),
    "presentation": (".ppt", ".pptx", ".odp", ".key"),
    "text": (".txt", ".md", ".log"),
    "archive": (".zip", ".7z", ".rar", ".tar", ".gz"),
    "installer": (".exe", ".msi"),
    "folder": (),
}
KIND_WORDS = {
    "pdf": "pdf", "pdfs": "pdf", "photo": "photo", "photos": "photo", "picture": "photo", "pictures": "photo",
    "image": "photo", "images": "photo", "pic": "photo", "pics": "photo", "screenshot": "photo",
    "screenshots": "photo", "jpg": "photo", "jpeg": "photo", "png": "photo", "video": "video", "videos": "video",
    "movie": "video", "movies": "video", "clip": "video", "clips": "video", "mp4": "video", "song": "music",
    "songs": "music", "music": "music", "audio": "music", "mp3": "music", "mp3s": "music", "track": "music",
    "tracks": "music", "document": "document", "documents": "document", "doc": "document", "docs": "document",
    "word": "word", "docx": "word", "excel": "spreadsheet", "spreadsheet": "spreadsheet",
    "spreadsheets": "spreadsheet", "sheet": "spreadsheet", "sheets": "spreadsheet", "xlsx": "spreadsheet",
    "csv": "spreadsheet", "powerpoint": "presentation", "presentation": "presentation",
    "presentations": "presentation", "slides": "presentation", "pptx": "presentation", "text": "text",
    "txt": "text", "zip": "archive", "zips": "archive", "archive": "archive", "archives": "archive",
    "installer": "installer", "installers": "installer", "exe": "installer", "folder": "folder", "folders": "folder",
}
# Words in a spoken name that are not part of it ("the budget file", "my tax folder").
_NAME_FILLER = frozenset({"the", "a", "an", "my", "file", "files", "called", "named", "this", "that", "one", "of",
                          "i", "just", "downloaded", "saved", "today", "yesterday", "latest", "newest", "recent",
                          "recently", "most", "last", "from", "in", "on", "all", "every", "each", "any"})


@dataclass(frozen=True, slots=True)
class Entry:
    path: str
    name: str
    folder: bool
    size: int
    modified: float     # newest of modified / created (a download keeps its creation time)

    @property
    def extension(self) -> str:
        return "" if self.folder else ntpath.splitext(self.name)[1].casefold()


@dataclass(frozen=True, slots=True)
class Recycled:
    """One item sent to the Recycle Bin: where it was, and how the shell finds it there."""
    original: str
    token: str
    info: str = ""
    folder: bool = False


class FileError(Exception):
    """An operation did not happen; the message says why, for the user."""


def words(text: str) -> list[str]:
    """Lowercase words of a name: "Budget_2024 (final).xlsx" -> budget, 2024, final, xlsx;
    "TaxReturn" -> tax, return."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text))
    return re.findall(r"[^\W_]+", text.casefold())


def kind_of(text: str) -> str | None:
    folded = " ".join(words(text))
    if folded in KINDS:
        return folded
    return KIND_WORDS.get(folded)


def split_name(name: str) -> tuple[str, str | None]:
    """A spoken name and the type it names: "the budget pdf" -> ("budget", "pdf"); "photos" -> ("", "photo");
    "notes.txt" stays a full name."""
    text = " ".join(str(name).split())
    if re.search(r"\.[A-Za-z0-9]{1,5}$", text):
        return text, None
    parts = [word for word in re.split(r"\s+", text) if word.casefold() not in _NAME_FILLER]
    kind = None
    while parts and KIND_WORDS.get(parts[-1].casefold()):
        kind = kind or KIND_WORDS[parts[-1].casefold()]
        parts.pop()
    if not parts and kind is None:
        return "", None
    return " ".join(parts), kind


def name_score(query: str, name: str, *, folder: bool = False) -> float:
    """How well a spoken name matches a file or folder name, 0 to 1; typos are allowed."""
    wanted = [word for word in words(query) if word not in _NAME_FILLER]
    if not wanted:
        return 0.0
    full = name.casefold()
    if query.strip().casefold() == full:
        return 1.0
    stem = name if folder or "." not in query and "." not in name else ntpath.splitext(name)[0]
    if "." in query.strip(". "):
        stem = name  # "notes.txt": the extension is part of what was said.
    have = words(stem)
    if not have:
        return 0.0
    if wanted == have:
        return 0.98
    joined_wanted, joined_have = "".join(wanted), "".join(have)
    if joined_wanted == joined_have:
        return 0.96
    scores = []
    for word in wanted:
        best = 0.0
        for candidate in have:
            if candidate == word:
                best = 1.0
                break
            if candidate.startswith(word) and len(word) >= 3:
                best = max(best, 0.9)
            elif len(word) >= 4 and len(candidate) >= 4:
                best = max(best, SequenceMatcher(None, word, candidate).ratio() * 0.95)
        scores.append(best)
    every = min(scores)
    average = sum(scores) / len(scores)
    covered = len([s for s in scores if s >= MATCH_AT]) / max(len(have), 1)
    whole = SequenceMatcher(None, joined_wanted, joined_have).ratio() * 0.93
    return max(min(every, average * (0.9 + 0.1 * min(covered, 1.0))), whole if len(joined_wanted) >= 4 else 0.0)


def since_for(when: str | None, now: float) -> tuple[float | None, float | None]:
    """(from, until) timestamps for "today", "yesterday", "this week", "this month"; Nones otherwise."""
    if not when:
        return None, None
    local = datetime.fromtimestamp(now)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if when == "today":
        return midnight.timestamp(), None
    if when == "yesterday":
        return (midnight - timedelta(days=1)).timestamp(), midnight.timestamp()
    if when == "this week":
        return (midnight - timedelta(days=6)).timestamp(), None
    if when == "this month":
        return (midnight - timedelta(days=30)).timestamp(), None
    return None, None


class Files:
    """Read and change files inside ``scope``; ``shell`` does the Windows parts (Recycle Bin,
    Explorer, default apps). ``birth_time``: count a file's creation time as recent activity."""

    def __init__(self, scope: FileScope, shell, *, clock=time.time, birth_time: bool = True,
                 scan_seconds: float = SCAN_SECONDS, max_scanned: int = MAX_SCANNED) -> None:
        self.scope, self.shell, self.clock = scope, shell, clock
        self.birth_time = birth_time
        self.scan_seconds, self.max_scanned = scan_seconds, max_scanned
        self.truncated = False

    # -- reading ----------------------------------------------------------------------------------

    def entry(self, path: str) -> Entry:
        info = os.stat(path)
        modified = info.st_mtime
        if self.birth_time:
            modified = max(modified, getattr(info, "st_birthtime", info.st_ctime))
        return Entry(path, ntpath.basename(path.rstrip("\\")) or path, os.path.isdir(path), info.st_size, modified)

    def listing(self, folder: str, limit: int = 400) -> list[Entry]:
        """Visible items of one folder: no hidden or system items, no links."""
        folder = self.scope.check(folder)
        if not os.path.isdir(folder):
            raise FileError(f"{self.scope.where(folder)} is a file, not a folder.")
        return list(self._items(folder))[:limit]

    def _items(self, folder: str):
        try:
            scanner = os.scandir(folder)
        except OSError:
            return
        with scanner:
            for item in scanner:
                if item.name.startswith(("$", "~$")) or item.name.casefold() == "desktop.ini":
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                    if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                        continue
                except OSError:
                    continue
                if getattr(info, "st_file_attributes", 0) & (HIDDEN | SYSTEM):
                    continue
                modified = info.st_mtime
                if self.birth_time:
                    modified = max(modified, getattr(info, "st_birthtime", info.st_ctime))
                yield Entry(item.path, item.name, item.is_dir(follow_symlinks=False), info.st_size, modified)

    def scan(self, folders=None):
        """Items under ``folders`` (default: every place), breadth first, within a time and count budget.
        Links are never followed, and hidden, system and tool folders are skipped."""
        roots = [self.scope.check(folder) for folder in folders] if folders else [p.path for p in self.scope.places]
        roots.sort(key=lambda path: 1 if self.scope.place_of(path) and self.scope.place_of(path).label == "D:" else 0)
        deadline = time.monotonic() + self.scan_seconds
        self.truncated, scanned, seen = False, 0, set()
        queue = deque((root, 0) for root in roots)
        while queue:
            folder, depth = queue.popleft()
            key = ntpath.normcase(folder)
            if key in seen or any(inside(folder, bad) for bad in self.scope.forbidden):
                continue
            seen.add(key)
            for item in self._items(folder):
                scanned += 1
                if scanned > self.max_scanned or time.monotonic() > deadline:
                    self.truncated = True
                    return
                if item.folder and (item.name.startswith(".") or item.name.casefold() in SKIP_FOLDERS):
                    continue
                yield item
                if item.folder and depth + 1 < MAX_DEPTH:
                    queue.append((item.path, depth + 1))

    def find(self, *, name: str = "", kind: str | None = None, when: str | None = None, folders=None,
             limit: int = 40) -> list[tuple[float, Entry]]:
        """Matches as (score, entry), best first, then newest. ``when``: today | yesterday | this week |
        this month | latest (newest first, no cut-off)."""
        start, until = since_for(when, self.clock())
        extensions = KINDS.get(kind or "", ())
        found = []
        for item in self.scan(folders):
            if kind == "folder" and not item.folder:
                continue
            if extensions and (item.folder or item.extension not in extensions):
                continue
            if start is not None and (item.modified < start or (until is not None and item.modified >= until)):
                continue
            if (start is not None or when == "latest") and item.folder and kind != "folder":
                continue  # "the file I downloaded today" means files.
            score = name_score(name, item.name, folder=item.folder) if name else 1.0
            if score >= MATCH_AT:
                found.append((score, item))
        found.sort(key=lambda pair: (-round(pair[0], 2), -pair[1].modified, pair[1].path.casefold()))
        return found[:limit]

    # -- changing ---------------------------------------------------------------------------------

    def _target(self, folder: str, name: str) -> str:
        if not name or name in {".", ".."} or re.search(r"[\\/]", name):
            raise FileError("That is not a valid name.")
        return self.scope.check(ntpath.join(self.scope.check(folder), name), exists=False)

    def make_folder(self, parent: str, name: str) -> Entry:
        path = self._target(parent, name)
        if os.path.lexists(path):
            raise FileError(f"{name} already exists in {self.scope.where(parent)}.")
        os.mkdir(path)
        if not os.path.isdir(path):
            raise FileError(f"Windows did not create the folder {name}.")
        return self.entry(path)

    def make_file(self, parent: str, name: str, text: str = "", *, replace: bool = False) -> tuple[Entry, list]:
        path = self._target(parent, name)
        replaced = []
        if os.path.lexists(path):
            if not replace or os.path.isdir(path):
                raise FileError(f"{name} already exists in {self.scope.where(parent)}.")
            replaced = self.recycle([path])
        with open(path, "x", encoding="utf-8", newline="") as handle:
            handle.write(text)
        with open(path, encoding="utf-8", newline="") as handle:
            if handle.read() != text:
                raise FileError(f"{name} was created, but its text did not come out as asked.")
        return self.entry(path), replaced

    def rename(self, path: str, new_name: str, *, replace: bool = False) -> tuple[Entry, list]:
        path = self.scope.check(path)
        self._not_a_place(path)
        if not ntpath.splitext(new_name)[1] and not os.path.isdir(path):
            new_name += ntpath.splitext(path)[1]  # "rename it to budget 2024" keeps ".xlsx".
        target = self._target(ntpath.dirname(path), new_name)
        return self._relocate(path, target, replace=replace, copy=False)

    def move(self, path: str, folder: str, *, replace: bool = False) -> tuple[Entry, list]:
        path = self.scope.check(path)
        self._not_a_place(path)
        folder = self.scope.check(folder)
        if inside(folder, path):
            raise FileError("A folder cannot go inside itself.")
        target = self._target(folder, ntpath.basename(path))
        if ntpath.normcase(target) == ntpath.normcase(path):
            raise FileError(f"{ntpath.basename(path)} is already in {self.scope.where(folder)}.")
        return self._relocate(path, target, replace=replace, copy=False)

    def copy(self, path: str, folder: str, *, replace: bool = False) -> tuple[Entry, list]:
        path = self.scope.check(path)
        folder = self.scope.check(folder)
        if os.path.isdir(path) and inside(folder, path):
            raise FileError("A folder cannot be copied inside itself.")
        target = self._target(folder, ntpath.basename(path))
        if ntpath.normcase(target) == ntpath.normcase(path):
            stem, ext = ntpath.splitext(ntpath.basename(path)) if not os.path.isdir(path) else (ntpath.basename(path), "")
            target = self._target(folder, self.free_name(folder, f"{stem} - Copy", ext))
        return self._relocate(path, target, replace=replace, copy=True)

    def free_name(self, folder: str, stem: str, ext: str) -> str:
        name, number = f"{stem}{ext}", 2
        while os.path.lexists(ntpath.join(folder, name)):
            name, number = f"{stem} ({number}){ext}", number + 1
        return name

    def would_replace(self, target: str) -> bool:
        return os.path.lexists(target)

    def _not_a_place(self, path: str) -> None:
        if self.scope.is_place(path):
            raise FileError(f"{self.scope.where(path)} is one of your main folders; I leave it where it is.")

    def _relocate(self, path: str, target: str, *, replace: bool, copy: bool) -> tuple[Entry, list]:
        same = ntpath.normcase(target) == ntpath.normcase(path)  # A rename that only changes case.
        replaced = []
        if os.path.lexists(target) and not same:
            if not replace:
                raise FileError(f"{ntpath.basename(target)} already exists in "
                                f"{self.scope.where(ntpath.dirname(target))}.")
            replaced = self.recycle([target])
        folder = os.path.isdir(path)
        size = _size(path)
        if copy:
            if folder:
                shutil.copytree(path, target, symlinks=True)
            else:
                shutil.copy2(path, target)
            if not os.path.lexists(target) or _size(target) != size:
                raise FileError(f"The copy of {ntpath.basename(path)} did not come out complete.")
        else:
            try:
                os.rename(path, target)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 17:  # 17: a different drive; copy, check, then remove.
                    raise
                if folder:
                    shutil.copytree(path, target, symlinks=True)
                else:
                    shutil.copy2(path, target)
                if _size(target) != size:
                    raise FileError(f"{ntpath.basename(path)} did not arrive complete, so it was left where it was.")
                shutil.rmtree(path) if folder else os.remove(path)
            if not os.path.lexists(target) or (os.path.lexists(path) and not same):
                raise FileError(f"Windows did not move {ntpath.basename(path)}.")
        return self.entry(target), replaced

    def recycle(self, paths) -> list[Recycled]:
        """Send items to the Recycle Bin (never a permanent delete) and check each one left."""
        checked = []
        for path in paths:
            path = self.scope.check(path)
            self._not_a_place(path)
            checked.append(path)
        items = self.shell.recycle(checked)
        left = [path for path in checked if os.path.lexists(path)]
        if left:
            raise FileError(f"Windows did not move {ntpath.basename(left[0])} to the Recycle Bin.")
        return items

    def restore(self, item: Recycled) -> str:
        if os.path.lexists(item.original):
            raise FileError(f"Something named {ntpath.basename(item.original)} is already back in "
                            f"{self.scope.where(ntpath.dirname(item.original))}.")
        self.shell.restore(item)
        if not os.path.lexists(item.original):
            raise FileError(f"{ntpath.basename(item.original)} did not come back from the Recycle Bin.")
        return item.original

    def remove_new(self, path: str) -> list[Recycled]:
        """Undo of a create or copy: the new item goes to the Recycle Bin, never away for good."""
        return self.recycle([path])


def _size(path: str) -> int:
    if not os.path.isdir(path):
        return os.path.getsize(path)
    total = 0
    for folder, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


__all__ = ["Entry", "FileError", "Files", "KINDS", "KIND_WORDS", "Recycled", "ScopeError", "kind_of", "name_score",
           "split_name", "words"]
