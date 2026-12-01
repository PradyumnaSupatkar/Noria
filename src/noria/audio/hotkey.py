"""Push-to-talk: a global hotkey (default Ctrl+Alt+Space) that starts listening exactly like the wake word.

A background thread registers the hotkey with Windows (RegisterHotKey) and runs its own message loop; each press
sets an event the hands-free loop checks between microphone frames. Nothing is read from the keyboard except
this one registered combination.
"""

import threading

DEFAULT_HOTKEY = "ctrl+alt+space"
# "auto": the first of these that no other program holds (Ctrl+Alt+Space is often taken).
AUTO_HOTKEYS = ("ctrl+alt+space", "ctrl+alt+q", "ctrl+alt+f9")
_MODIFIERS = {"ctrl": 0x2, "control": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
_KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "home": 0x24, "end": 0x23, "insert": 0x2D, "pause": 0x13,
         "scrolllock": 0x91, **{f"f{n}": 0x6F + n for n in range(1, 13)}}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012


def parse_hotkey(text: str) -> tuple[int, int]:
    """"ctrl+alt+space" -> (modifiers, virtual key); ValueError for anything else. At least one of Ctrl / Alt /
    Win is required, so a plain key is never taken from the user."""
    parts = [part.strip().casefold() for part in str(text).replace("-", "+").split("+") if part.strip()]
    if len(parts) < 2:
        raise ValueError("A push-to-talk hotkey needs a modifier and a key, e.g. ctrl+alt+space.")
    modifiers, key = 0, parts[-1]
    for part in parts[:-1]:
        if part not in _MODIFIERS:
            raise ValueError(f"Unknown modifier {part!r}; use ctrl, alt, shift or win.")
        modifiers |= _MODIFIERS[part]
    if not modifiers & (0x1 | 0x2 | 0x8):
        raise ValueError("A push-to-talk hotkey needs Ctrl, Alt or Win.")
    if key in _KEYS:
        code = _KEYS[key]
    elif len(key) == 1 and key.isalnum():
        code = ord(key.upper())
    else:
        raise ValueError(f"Unknown key {key!r}; use a letter, a digit, space, F1-F12 or similar.")
    return modifiers, code


class PushToTalk:
    """``pressed()`` is True once per hotkey press. ``error`` says why it is not available (another program
    holds the combination, or this is not Windows); hands-free mode then still works with the wake word."""

    def __init__(self, hotkey: str = DEFAULT_HOTKEY) -> None:
        self.hotkey = hotkey
        self.modifiers, self.key = parse_hotkey(hotkey)
        self._event = threading.Event()
        self._ready = threading.Event()
        self._thread_id = None
        self.error = ""
        self._thread = threading.Thread(target=self._loop, name="noria-push-to-talk", daemon=True)

    def start(self) -> "PushToTalk":
        self._thread.start()
        self._ready.wait(2.0)
        return self

    def pressed(self) -> bool:
        if self._event.is_set():
            self._event.clear()
            return True
        return False

    def _loop(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()
            if not user32.RegisterHotKey(None, 1, self.modifiers | MOD_NOREPEAT, self.key):
                self.error = f"{self.hotkey} is already used by another program"
                return
        except (AttributeError, OSError):
            self.error = "push-to-talk needs Windows"
            return
        finally:
            self._ready.set()
        message = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == WM_HOTKEY:
                    self._event.set()
        finally:
            user32.UnregisterHotKey(None, 1)

    @property
    def label(self) -> str:
        return "+".join(part.capitalize() if len(part) > 1 else part.upper() for part in self.hotkey.split("+"))

    def close(self) -> None:
        if self._thread_id is not None:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except (AttributeError, OSError):
                pass


def start_push_to_talk(choice: str | None) -> tuple["PushToTalk | None", str]:
    """(the registered hotkey or None, a line saying which is active or why none is). ``choice``: "auto" tries
    AUTO_HOTKEYS in order and keeps the first that registers; a combination tries only that; None is off."""
    if not choice:
        return None, "Push-to-talk: off."
    tried = []
    for keys in (AUTO_HOTKEYS if choice == "auto" else (choice,)):
        hotkey = PushToTalk(keys).start()
        if not hotkey.error:
            return hotkey, f"Push-to-talk: {hotkey.label} (press it instead of saying the wake phrase)."
        tried.append(f"{hotkey.label} ({hotkey.error})")
    return None, "Push-to-talk is off: " + "; ".join(tried) + "."
