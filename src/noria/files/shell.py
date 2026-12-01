"""The Windows side of file actions: the Recycle Bin, File Explorer and default apps.

WindowsShell is the real one. FakeShell does the same inside a test folder and records what it did;
tests and the benchmark use it, so nothing on this PC is opened or recycled by them.

Recycling uses SHFileOperation with "allow undo", so Windows moves items to the Recycle Bin, and
asks the user itself if an item could only be deleted for good. Before that, a drive whose Recycle
Bin is turned off, or an item bigger than the bin, is refused. Each recycled item is found again in
the bin ($I / $R files of the user's own bin folder) so "undo that" can put it back exactly.
"""

import ntpath
import os

from .disk import FileError, Recycled

FO_DELETE = 3
FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO = 0x0004, 0x0010, 0x0040
FOF_NOERRORUI, FOF_WANTNUKEWARNING = 0x0400, 0x4000
SHCNE_CREATE, SHCNE_MKDIR, SHCNE_UPDATEDIR, SHCNF_PATHW = 0x2, 0x8, 0x1000, 0x5


class FakeShell:
    """Recycle Bin and Explorer for a test folder. ``bin_folder`` must be outside the scope's places
    and on the same drive. ``selection`` maps an Explorer window handle to the selected paths."""

    def __init__(self, bin_folder: str, desktop=None) -> None:
        self.bin, self.desktop = bin_folder, desktop
        os.makedirs(bin_folder, exist_ok=True)
        self.recycled: list[str] = []
        self.restored: list[str] = []
        self.opened: list[str] = []
        self.revealed: list[str] = []
        self.selection: dict[int, list[str]] = {}
        self.folders: dict[int, str] = {}       # Explorer window handle -> the folder it shows
        self._count = 0

    def recycle(self, paths) -> list[Recycled]:
        items = []
        for path in paths:
            self._count += 1
            token = ntpath.join(self.bin, f"{self._count:04d}-{ntpath.basename(path)}")
            folder = os.path.isdir(path)
            os.rename(path, token)
            self.recycled.append(path)
            items.append(Recycled(path, token, folder=folder))
        return items

    def restore(self, item: Recycled) -> None:
        os.rename(item.token, item.original)
        self.restored.append(item.original)

    def in_bin(self, item: Recycled) -> bool:
        return os.path.lexists(item.token)

    def open(self, path: str) -> None:
        self.opened.append(path)
        if self.desktop is not None:
            name = ntpath.basename(path.rstrip("\\")) or path
            if os.path.isdir(path):
                window = self.desktop.add_window(f"{name} - File Explorer", "explorer.exe")
                self.folders[window.handle] = path
            else:
                self.desktop.add_window(f"{name} - {_APPS.get(ntpath.splitext(name)[1].casefold(), 'App')}",
                                        "app.exe")

    def reveal(self, path: str) -> None:
        self.revealed.append(path)
        if self.desktop is not None:
            folder = ntpath.dirname(path)
            window = self.desktop.add_window(f"{ntpath.basename(folder)} - File Explorer", "explorer.exe")
            self.folders[window.handle], self.selection[window.handle] = folder, [path]

    def explorer_view(self, handle: int) -> dict | None:
        if handle not in self.selection and handle not in self.folders:
            return None
        return {"folder": self.folders.get(handle, ""), "paths": list(self.selection.get(handle, ()))}


_APPS = {".pdf": "PDF Reader", ".txt": "Notepad", ".md": "Notepad", ".docx": "Word", ".doc": "Word",
         ".xlsx": "Excel", ".csv": "Excel", ".pptx": "PowerPoint", ".jpg": "Photos", ".jpeg": "Photos", ".png": "Photos",
         ".mp4": "Media Player", ".mp3": "Media Player"}


class WindowsShell:
    def recycle(self, paths) -> list[Recycled]:
        import ctypes
        from ctypes import wintypes
        paths = list(paths)
        for drive in {ntpath.splitdrive(path)[0].upper() for path in paths}:
            problem = self._bin_problem(drive, [path for path in paths if ntpath.splitdrive(path)[0].upper() == drive])
            if problem:
                raise FileError(problem)
        before = {drive: self._bin_entries(drive) for drive in {ntpath.splitdrive(p)[0].upper() for p in paths}}
        folders = {path: os.path.isdir(path) for path in paths}

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

        source = ctypes.create_unicode_buffer("\0".join(paths) + "\0")
        operation = SHFILEOPSTRUCTW(None, FO_DELETE, ctypes.cast(source, wintypes.LPCWSTR), None,
                                    FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
                                    | FOF_WANTNUKEWARNING, False, None, None)
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
        if result != 0 or operation.fAnyOperationsAborted:
            if any(os.path.lexists(path) for path in paths):
                raise FileError("Windows did not move it to the Recycle Bin.")
        items = []
        for drive, old in before.items():
            for info in self._bin_entries(drive) - old:
                original = _original(info)
                if original is not None:
                    token = ntpath.join(ntpath.dirname(info), "$R" + ntpath.basename(info)[2:])
                    items.append(Recycled(original, token, info, folders.get(original, os.path.isdir(token))))
        found = {ntpath.normcase(item.original) for item in items}
        missing = [path for path in paths if ntpath.normcase(path) not in found]
        if missing:
            raise FileError(f"{ntpath.basename(missing[0])} left its folder, but I can't find it in the Recycle Bin.")
        return items

    def restore(self, item: Recycled) -> None:
        if not os.path.lexists(item.token):
            raise FileError(f"{ntpath.basename(item.original)} is no longer in the Recycle Bin.")
        parent = ntpath.dirname(item.original)
        if not os.path.isdir(parent):
            raise FileError(f"The folder {ntpath.basename(parent)} it came from is gone.")
        os.rename(item.token, item.original)
        try:
            os.remove(item.info)
        except OSError:
            pass
        _notify(SHCNE_MKDIR if item.folder else SHCNE_CREATE, item.original)
        _notify(SHCNE_UPDATEDIR, ntpath.dirname(item.token))

    def in_bin(self, item: Recycled) -> bool:
        return os.path.lexists(item.token)

    def open(self, path: str) -> None:
        os.startfile(path)  # The default app for a file; File Explorer for a folder.

    def reveal(self, path: str) -> None:
        """File Explorer at the item's folder, with the item selected."""
        import ctypes
        shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
        shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong]
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        ole32.CoInitialize(None)
        pidl = shell32.ILCreateFromPathW(path)
        if not pidl:
            raise FileError("Windows could not find it to show it.")
        try:
            if shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) != 0:
                raise FileError("File Explorer did not open.")
        finally:
            shell32.ILFree(pidl)

    def explorer_view(self, handle: int) -> dict | None:
        """{"folder", "paths"}: the folder and selected items of the File Explorer window ``handle``
        (its active tab), or None when it is not a File Explorer window. Read in the UIA worker."""
        from noria.desktop.session import run_worker
        result = run_worker({"operation": "explorer_selection", "handle": int(handle)})
        if not isinstance(result, dict) or result.get("status") != "ok":
            return None
        tabs = [tab for tab in result.get("tabs", ()) if isinstance(tab, dict)]
        if not tabs:
            return None
        title = str(result.get("title", ""))
        active = [tab for tab in tabs if title.startswith(str(tab.get("name", "")) + " - ")] or tabs[:1]
        return {"folder": str(active[0].get("folder", "")),
                "paths": [str(path) for path in active[0].get("paths", ()) if isinstance(path, str)]}

    # -- the Recycle Bin ---------------------------------------------------------------------------

    @staticmethod
    def _bin_entries(drive: str) -> set[str]:
        root, found = f"{drive}\\$Recycle.Bin", set()
        try:
            folders = [entry.path for entry in os.scandir(root) if entry.is_dir(follow_symlinks=False)]
        except OSError:
            return found
        for folder in folders:
            try:
                found |= {entry.path for entry in os.scandir(folder) if entry.name.startswith("$I")}
            except OSError:
                continue  # Another user's bin.
        return found

    @staticmethod
    def _bin_problem(drive: str, paths) -> str | None:
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") != 3:  # DRIVE_FIXED
            return f"{drive} has no Recycle Bin, so I won't delete anything there."
        settings = _bin_settings(drive)
        if settings.get("NukeOnDelete"):
            return (f"Your Recycle Bin is set to delete files on {drive} right away, so I won't delete there. "
                    "You can change that in the Recycle Bin's properties.")
        capacity = settings.get("MaxCapacity")
        if isinstance(capacity, int) and capacity > 0:
            from .disk import _size
            total = sum(_size(path) for path in paths)
            if total > capacity * 1024 * 1024:
                return "That is too big for the Recycle Bin, so it would be deleted for good. I won't do that."
        return None


def _bin_settings(drive: str) -> dict:
    """The Recycle Bin settings Windows keeps for one drive (read only)."""
    import ctypes
    import winreg
    buffer = ctypes.create_unicode_buffer(64)
    values = {}
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(drive + "\\", buffer, 64):
        return values
    guid = buffer.value[buffer.value.find("{"):buffer.value.find("}") + 1]
    key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume" + "\\" + guid
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            for name in ("NukeOnDelete", "MaxCapacity"):
                try:
                    values[name] = winreg.QueryValueEx(handle, name)[0]
                except OSError:
                    pass
    except OSError:
        pass
    return values


def _original(info: str) -> str | None:
    """The original path recorded in a Recycle Bin $I file (Windows 10/11 or Vista-8 format)."""
    try:
        with open(info, "rb") as handle:
            data = handle.read(8192)
    except OSError:
        return None
    if len(data) < 28:
        return None
    version = int.from_bytes(data[:8], "little")
    if version == 2:
        length = int.from_bytes(data[24:28], "little")
        raw = data[28:28 + 2 * length]
    elif version == 1:
        raw = data[24:24 + 520]
    else:
        return None
    return raw.decode("utf-16-le", "replace").split("\0")[0] or None


def _notify(event: int, path: str) -> None:
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(event, SHCNF_PATHW, ctypes.c_wchar_p(path), None)
    except (AttributeError, OSError):
        pass
