"""What Noria may touch on disk: the user's Desktop, Documents, Downloads, Pictures, Music, Videos and D:\\.

Every path is resolved before it is checked (".." first, then junctions, symbolic links and short
8.3 names to the real target), so nothing can step outside through a link. A resolved path must be
inside one of those places, outside Windows, Program Files, ProgramData and every AppData folder,
and nothing on the way down from the place may be hidden or a system file. Text that names a
device, an alternate data stream, a network share or a raw "\\\\?\\" path is refused before anything
is resolved.
"""

from dataclasses import dataclass
import ntpath
import os
import re
import stat

PLACE_LABELS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")
PLACE_ORDER = {label: index for index, label in enumerate(PLACE_LABELS)}
# Windows known-folder IDs (they follow OneDrive and other redirections).
KNOWN_FOLDERS = {
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B", "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43", "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
}
DRIVE_PLACE = "D:"
HIDDEN = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 2)
SYSTEM = getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 4)
# Words people use for each place.
PLACE_WORDS = {
    "desktop": "Desktop", "documents": "Documents", "document": "Documents", "docs": "Documents",
    "my documents": "Documents", "downloads": "Downloads", "download": "Downloads", "pictures": "Pictures",
    "picture": "Pictures", "photos": "Pictures", "music": "Music", "videos": "Videos", "video": "Videos",
    "d": DRIVE_PLACE, "d:": DRIVE_PLACE, "d drive": DRIVE_PLACE, "drive d": DRIVE_PLACE, "d:\\": DRIVE_PLACE,
}
_DEVICE = re.compile(r"^(?:con|prn|aux|nul|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3]|conin\$|conout\$|clock\$)"
                     r"(?:\..*)?$", re.I)
_BAD_CHARS = re.compile(r'[\x00-\x1f<>"|?*]')


class ScopeError(Exception):
    """A path Noria must not touch; the message says why, in words for the user."""


@dataclass(frozen=True, slots=True)
class Place:
    label: str      # "Documents", or "D:" for the whole drive
    path: str       # resolved


def _key(path: str) -> str:
    return ntpath.normcase(path).rstrip("\\")


def inside(path: str, root: str) -> bool:
    """``path`` is ``root`` or below it (both already resolved)."""
    path, root = _key(path), _key(root)
    return path == root or path.startswith(root + "\\")


def _real(path: str) -> str:
    resolved = os.path.realpath(path)
    if resolved.startswith("\\\\?\\") and re.match(r"^[a-zA-Z]:\\", resolved[4:]):
        resolved = resolved[4:]
    return resolved


def known_folder(label: str) -> str | None:
    """The real location of one of the user's known folders (Desktop, Documents, ...)."""
    try:
        import ctypes
        import uuid

        class GUID(ctypes.Structure):
            _fields_ = [("data", ctypes.c_byte * 16)]

        guid = GUID()
        ctypes.memmove(ctypes.byref(guid), uuid.UUID(KNOWN_FOLDERS[label]).bytes_le, 16)
        pointer = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(pointer)) == 0:
            value = pointer.value
            ctypes.windll.ole32.CoTaskMemFree(pointer)
            return value
    except (AttributeError, OSError, ValueError):
        pass
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.join(home, label)


def refuse_odd(text: str) -> None:
    """Refuse text that names a device, a stream, a share or a raw path, before any resolving."""
    if not isinstance(text, str) or not text.strip():
        raise ScopeError("That is not a file or folder name.")
    if text.startswith(("\\\\", "//")):
        raise ScopeError("Network and device paths are outside the places I can use.")
    drive, rest = ntpath.splitdrive(text)
    if ":" in rest:
        raise ScopeError("That name has a colon in it, which Windows file names cannot have.")
    if _BAD_CHARS.search(rest):
        raise ScopeError("That name has characters Windows file names cannot have.")
    for part in re.split(r"[\\/]+", rest):
        if not part or part in {".", ".."}:
            continue
        if _DEVICE.match(part.strip()):
            raise ScopeError(f"{part} is a reserved Windows device name.")
        if part != part.rstrip(" ."):
            raise ScopeError("Windows file names cannot end with a space or a dot.")


class FileScope:
    """The allowed places and the refused ones. ``places`` maps a label to a folder; ``forbidden``
    lists folders refused even when inside a place (Windows, Program Files, ProgramData, AppData)."""

    def __init__(self, places: dict, forbidden=(), *, attributes=None) -> None:
        self.places = [Place(label, _real(path)) for label, path in places.items() if path]
        # Most specific first, so a path in D:\OneDrive\Desktop is "Desktop", not "D:".
        self.places.sort(key=lambda place: -len(_key(place.path)))
        self.forbidden = tuple(_real(path) for path in forbidden if path)
        self._attributes = attributes or _attributes

    @classmethod
    def for_user(cls) -> "FileScope":
        places = {label: known_folder(label) for label in PLACE_LABELS}
        if os.path.isdir("D:\\"):
            places[DRIVE_PLACE] = "D:\\"
        env = os.environ
        forbidden = [env.get("SystemRoot"), env.get("WINDIR"), env.get("ProgramFiles"), env.get("ProgramFiles(x86)"),
                     env.get("ProgramW6432"), env.get("ProgramData"), env.get("ALLUSERSPROFILE"), env.get("APPDATA"),
                     env.get("LOCALAPPDATA"), "C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)",
                     "C:\\ProgramData"]
        if env.get("USERPROFILE"):
            forbidden.append(os.path.join(env["USERPROFILE"], "AppData"))
        return cls(places, [path for path in dict.fromkeys(forbidden) if path])

    # -- names ------------------------------------------------------------------------------------

    def place(self, words: str) -> Place | None:
        """The place a word names ("downloads", "my documents", "the D drive"), or None."""
        text = " ".join(re.sub(r"[^\w:\\ ]", " ", str(words).casefold()).split())
        text = re.sub(r"^(?:my|the)\s+", "", text)
        text = re.sub(r"\s+(?:folder|directory)$", "", text)
        label = PLACE_WORDS.get(text) or next((p.label for p in self.places if p.label.casefold() == text), None)
        return next((place for place in self.places if place.label == label), None)

    def place_of(self, path: str) -> Place | None:
        return next((place for place in self.places if inside(path, place.path)), None)

    def where(self, path: str) -> str:
        """A short spoken location: "Downloads", "Documents\\Taxes", "D:\\Books"."""
        place = self.place_of(path)
        if place is None:
            return path
        rest = path[len(place.path.rstrip("\\")):].strip("\\")
        if place.label == DRIVE_PLACE:
            return "D:\\" + rest if rest else "D:"
        return place.label + ("\\" + rest if rest else "")

    def is_place(self, path: str) -> bool:
        return any(_key(path) == _key(place.path) for place in self.places)

    # -- the check --------------------------------------------------------------------------------

    def check(self, path: str, *, exists: bool = True) -> str:
        """The resolved path, or ScopeError saying why it may not be touched."""
        refuse_odd(path)
        if not ntpath.isabs(path):
            raise ScopeError("I need to know which folder that is in.")
        literal = ntpath.abspath(path)  # ".." is resolved here, before any link.
        resolved = _real(literal)
        for candidate in (literal, resolved):
            for folder in self.forbidden:
                if inside(candidate, folder):
                    raise ScopeError("That is a Windows, program or app-settings folder; I don't touch files there.")
        place = self.place_of(resolved)
        if place is None:
            labels = [p.label for p in sorted(self.places, key=lambda p: PLACE_ORDER.get(p.label, 99))]
            raise ScopeError("That is outside the places I can use: your " + ", ".join(labels[:-1])
                             + (" and " if labels[:-1] else "") + labels[-1] + "." if labels else
                             "That is outside the places I can use.")
        current = place.path.rstrip("\\")
        below = resolved[len(current):].strip("\\").split("\\")
        if any(part.casefold() == "appdata" for part in below):
            raise ScopeError("AppData holds app settings; I don't touch files there.")
        for part in below:
            if not part:
                continue
            current = current + "\\" + part
            attributes = self._attributes(current)
            if attributes is None:
                break  # Not there yet (a new name); nothing below it exists either.
            if attributes & (HIDDEN | SYSTEM):
                raise ScopeError("That is a hidden or system file; I leave those alone.")
        if exists and self._attributes(resolved) is None:
            raise FileNotFoundError(resolved)
        return resolved

    def allowed(self, path: str) -> bool:
        try:
            self.check(path, exists=False)
        except (ScopeError, OSError):
            return False
        return True


def _attributes(path: str) -> int | None:
    try:
        return getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return None
