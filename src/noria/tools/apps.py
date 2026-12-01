"""launch_app, close_app and force_quit_app."""

import re

from noria.agent.context import Launch, ToolContext
from noria.agent.policy import ask, clarify, deny
from noria.agent.registry import DISRUPTIVE, SAFE, Tool, ToolOutcome, UndoRecord
from noria.agent.selection import matched_groups

from .adapter import AppEntry, Window
from .app_index import ALIASES, executable_stem, normalize

LAUNCH_WAIT_SECONDS = 8.0
RUNNING_WAIT_SECONDS = 3.0
POLL_SECONDS = .2


def window_matches_app(window: Window, entry: AppEntry | str) -> bool:
    """Match a window to an app by process name or title words."""
    name = normalize(entry if isinstance(entry, str) else entry.name)
    stem = "" if isinstance(entry, str) else executable_stem(entry)
    process = window.process.rsplit(".", 1)[0].casefold()
    compact = name.replace(" ", "")
    if process and (process == stem or process == compact or (len(compact) >= 4 and compact in process)):
        return True
    title = " ".join(window.title.casefold().split())
    return bool(name) and (title == name or title.endswith(" - " + name) or title.startswith(name + " - "))


def _blocked(context: ToolContext, query: str, entry: AppEntry | None) -> bool:
    policy = context.policy
    if policy.blocked(name=query):
        return True
    if entry is None:
        return False
    return policy.blocked(name=entry.name, executable=entry.executable or entry.target,
                          app_id=entry.target if entry.kind == "appsfolder" else None)


def _check(args: dict, context: ToolContext):
    query = args["app"]
    match = context.apps.find(query)
    if _blocked(context, query, match.entry) or any(_blocked(context, "", e) for e in match.candidates):
        label = match.entry.name if match.entry is not None else query
        return deny(f"{label} is blocked by Noria's safety settings.")
    if match.kind == "ambiguous":
        names = [entry.name for entry in match.candidates]
        listed = ", ".join(names[:-1]) + " or " + names[-1]
        return clarify(f"Which one did you mean: {listed}?")
    entry = match.entry
    if (entry is not None and "input" in matched_groups(context.request) and not app_named(context.request, query, entry)
            and not any(window_matches_app(w, entry) for w in context.desktop.windows())):
        # A typing request that named no app: starting one to type into is the model's guess.
        return ask(f"Open {entry.name} to type into it? Say yes or no.")
    if (entry is not None and context.request and not _named_anywhere(context, query, entry)
            and not _commanded(context.request)):
        # "I'd like somewhere to jot down a few thoughts" -> Notepad: a wish, and an app the user
        # never named, so it is the model's idea; ask. ("could you bring up my coding environment?"
        # is a direct request and still opens its app.)
        return ask(f"Open {entry.name}? Say yes or no.")
    return None


def _named_anywhere(context: ToolContext, query: str, entry: AppEntry) -> bool:
    return any(app_named(said, query, entry) for said in (context.request, *context.earlier))


def _commanded(request: str) -> bool:
    from noria.agent.loop import direct_command
    return direct_command(request)


def app_named(request: str, query: str, entry: AppEntry) -> bool:
    """The request names the app (its name, the spoken name, the exe or an alias)."""
    tokens = re.sub(r"[^\w\s+#]", " ", request.casefold()).split()
    words = " " + " ".join(tokens) + " "
    # Speech recognition splits names ("note pad"): also match 2-3 request words written together.
    joined = {"".join(tokens[i:i + n]) for n in (2, 3) for i in range(len(tokens) - n + 1)}
    name = normalize(entry.name)
    names = {normalize(query), name, entry.name.casefold(), executable_stem(entry),
             *(alias for alias, target in ALIASES.items() if target == name)}
    return any(candidate and (f" {candidate} " in words or candidate.replace(" ", "") in joined)
               for candidate in names)


def sounds_like(context: ToolContext, app: str, *, running_only: bool = False) -> str:
    """" Did you mean Brave?" when a misheard name sounds like an open (or installed) app; "" otherwise."""
    from noria.chat.speech import app_names
    from noria.speech.postprocess import resolve_app_name
    names, running = app_names(context)
    _best, alike = resolve_app_name(app, running if running_only else names, running=running)
    alike = [name for name in alike if name.casefold() != app.casefold()]
    return f" Did you mean {alike[0]}?" if alike else ""


def _run(args: dict, context: ToolContext) -> ToolOutcome:
    match = context.apps.find(args["app"])
    if match.entry is None:
        return ToolOutcome("failed", f"No installed app called {args['app']} was found."
                           + sounds_like(context, args["app"]))
    entry, desktop = match.entry, context.desktop
    existing = desktop.windows()
    before = {w.handle for w in existing}
    # Already open: bring that window forward instead of starting another copy,
    # so "write ... into Notepad" lands in the window the user means.
    for window in existing:
        if window_matches_app(window, entry) and desktop.focus(window.handle):
            context.launches.append(Launch(entry.name, window.handle))
            return ToolOutcome("ok", f"{entry.name} was already open; brought it to the front.",
                               done=f"brought {entry.name} to the front", data={"app": entry.name, "window": window.title})
    try:
        desktop.launch(entry)
    except OSError:
        return ToolOutcome("failed", f"Windows could not start {entry.name}.")
    window = None
    # An already-running app usually just comes to the front, so wait less for it.
    running = any(window_matches_app(w, entry) for w in existing)
    deadline = desktop.monotonic() + (RUNNING_WAIT_SECONDS if running else LAUNCH_WAIT_SECONDS)
    while window is None:
        for candidate in desktop.windows():
            new = candidate.handle not in before
            if window_matches_app(candidate, entry) and (new or candidate.foreground):
                window = candidate
                break
        if window is None:
            if desktop.monotonic() >= deadline:
                break
            desktop.sleep(POLL_SECONDS)
    if window is None:
        context.launches.append(Launch(entry.name, None))
        return ToolOutcome("unverified", f"Started {entry.name}, but its window has not appeared yet.",
                           done=f"started {entry.name}", data={"app": entry.name})
    new_window = window.handle not in before
    if new_window:
        desktop.wait_ready(window.handle)
    context.launches.append(Launch(entry.name, window.handle))
    undo = None
    if new_window:
        handle, name = window.handle, entry.name

        def close() -> str:
            desktop.close_window(handle)
            return f"closed {name}"
        undo = UndoRecord(f"opening {name}", close)
    message = f"Opened {entry.name}." if new_window else f"{entry.name} was already open; brought it to the front."
    return ToolOutcome("ok", message, done=f"opened {entry.name}",
                       data={"app": entry.name, "window": window.title}, undo=undo)


CLOSE_WAIT_SECONDS = 2.0
# Browsers shut every tab and process down first (live: "close brave" was reported as maybe asking to save,
# then closed a moment later).
BROWSER_CLOSE_SECONDS = 8.0
BROWSER_PROCESSES = frozenset({"brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "vivaldi.exe"})
MAX_CLOSE = 5
# Windows shell and system processes are never force-quit. ApplicationFrameHost
# hosts every Store app window, so killing it would close all of them.
PROTECTED_PROCESSES = frozenset({
    "explorer.exe", "applicationframehost.exe", "dwm.exe", "csrss.exe", "winlogon.exe", "lsass.exe",
    "services.exe", "svchost.exe", "smss.exe", "wininit.exe", "system", "sihost.exe", "fontdrvhost.exe",
    "shellexperiencehost.exe", "startmenuexperiencehost.exe", "searchhost.exe", "textinputhost.exe",
    "ctfmon.exe", "lockapp.exe", "logonui.exe", "securityhealthsystray.exe",
})


def app_windows(context: ToolContext, app: str) -> list[Window]:
    """Open windows of an app, by its spoken name or its installed entry (exe name)."""
    entry = context.apps.find(app).entry
    return [w for w in context.desktop.windows()
            if window_matches_app(w, app) or (entry is not None and window_matches_app(w, entry))]


def _app_label(windows: list[Window], app: str) -> str:
    from .windows import label
    return label(windows[0]) if windows else app


def _check_close(args: dict, context: ToolContext):
    windows = app_windows(context, args["app"])
    if any(context.desktop.is_terminal(w) for w in windows):
        return deny("Noria does not close terminals or the window it is running in.")
    return None


def _close(args: dict, context: ToolContext) -> ToolOutcome:
    desktop, windows = context.desktop, app_windows(context, args["app"])[:MAX_CLOSE]
    if not windows:
        return ToolOutcome("failed", f"{args['app']} is not open." + sounds_like(context, args["app"], running_only=True))
    name = _app_label(windows, args["app"])
    for window in windows:
        try:
            desktop.close_window(window.handle)
        except OSError:
            pass  # Already gone.
    handles = {w.handle for w in windows}
    wait = BROWSER_CLOSE_SECONDS if any(w.process.casefold() in BROWSER_PROCESSES for w in windows) \
        else CLOSE_WAIT_SECONDS
    deadline = desktop.monotonic() + wait
    while True:
        left = [w for w in desktop.windows() if w.handle in handles]
        if not left or desktop.monotonic() >= deadline:
            break
        desktop.sleep(.2)
    if left:
        return ToolOutcome("unverified", f"Asked {name} to close, but it is still open; it may be asking to save.",
                           done=f"asked {name} to close", data={"app": name})
    return ToolOutcome("ok", f"Closed {name}.", done=f"closed {name}", data={"app": name})


def _check_force(args: dict, context: ToolContext):
    windows = app_windows(context, args["app"])
    if any(context.desktop.is_terminal(w) for w in windows):
        return deny("Noria does not force-quit terminals or the window it is running in.")
    if any(w.process in PROTECTED_PROCESSES for w in windows):
        return deny("That is part of Windows, so Noria will not force-quit it.")
    return None


def _force(args: dict, context: ToolContext) -> ToolOutcome:
    windows = app_windows(context, args["app"])
    if not windows:
        return ToolOutcome("failed", f"{args['app']} is not open.")
    name = _app_label(windows, args["app"])
    failed = 0
    for pid in dict.fromkeys(w.pid for w in windows if w.pid):
        try:
            context.desktop.terminate(pid)
        except OSError:
            failed += 1
    if failed:
        return ToolOutcome("failed", f"Windows did not let Noria force-quit {name}.", data={"app": name})
    return ToolOutcome("ok", f"Force-quit {name}.", done=f"force-quit {name}", data={"app": name})


close_app = Tool(
    name="close_app", group="apps", tier=SAFE,
    description="Close an open app's windows normally (it may ask to save).",
    parameters={"type": "object", "properties": {
        "app": {"type": "string", "description": "App name, e.g. Notepad", "minLength": 1, "maxLength": 100}},
        "required": ["app"]},
    run=_close, check=_check_close, describe=lambda args: f"close {args['app']}")

force_quit_app = Tool(
    name="force_quit_app", group="apps", tier=DISRUPTIVE,
    description="Force-quit a frozen app; unsaved work is lost. Only when the user asks to force it or kill it.",
    parameters={"type": "object", "properties": {
        "app": {"type": "string", "description": "App name, e.g. Notepad", "minLength": 1, "maxLength": 100}},
        "required": ["app"]},
    run=_force, check=_check_force, describe=lambda args: f"force quit {args['app']}",
    confirm=lambda args: f"Force quit {args['app']}? Unsaved work will be lost. Say yes or no.")


launch_app = Tool(
    name="launch_app", group="apps",
    description="Open (start) an installed app by name, e.g. Notepad, Spotify, Calculator, VS Code. Not for typing.",
    parameters={"type": "object", "properties": {
        "app": {"type": "string", "description": "App name as the user said it", "minLength": 1, "maxLength": 100}},
        "required": ["app"]},
    run=_run, tier=SAFE, check=_check, describe=lambda args: f"open {args['app']}",
)
