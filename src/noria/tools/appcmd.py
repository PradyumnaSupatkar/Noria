"""app_command: one named command in a desktop app (ability 1c), through UI Automation first and the app's
documented keyboard shortcut second.

Electron and Chromium apps (VS Code, Claude, Discord, Spotify, Slack, Teams) show UI Automation only
their window frame until a screen-reader-style client asks their renderer for its accessible object;
the worker does that before every read (noria.desktop.backend.wake_chromium). Then a command clicks the
app's own control and checks the result. When an app still shows no controls, Noria presses the app's
documented shortcut from the fixed list below (never one the model invents) and says it could not check
the result unless a read shows it.
"""

from dataclasses import dataclass, field
import re

from noria.agent.context import ToolContext
from noria.agent.policy import clarify, deny
from noria.agent.registry import SAFE, Tool, ToolOutcome


@dataclass(frozen=True, slots=True)
class Command:
    click: tuple = ()           # control names to click, first one found
    keys: tuple = ()            # the app's documented shortcut, e.g. ("ctrl", "shift", "p")
    shows: tuple = ()           # what a read shows when it worked (lowercase parts of control names)
    text: bool = False          # takes text to type afterwards (a search)
    aliases: tuple = ()


@dataclass(frozen=True, slots=True)
class AppSpec:
    name: str                   # as installed, e.g. "Visual Studio Code"
    processes: frozenset
    words: tuple                # how people name it
    commands: dict = field(default_factory=dict)


APPS = (
    AppSpec("Claude", frozenset({"claude.exe"}), ("claude", "claude desktop", "the claude app"), {
        # No documented Windows shortcut for a new chat (sources disagree), so only its New button.
        "new chat": Command(click=("New chat", "New"), shows=("write your prompt",),
                            aliases=("new conversation", "start a new chat", "start a new conversation", "fresh chat")),
    }),
    AppSpec("Visual Studio Code", frozenset({"code.exe"}), ("vs code", "vscode", "visual studio code", "code editor"), {
        "command palette": Command(keys=("ctrl", "shift", "p"), shows=("command palette", "type the name of a command"),
                                   aliases=("commands",)),
        "quick open": Command(keys=("ctrl", "p"), shows=("search files by name", "quick open"),
                              aliases=("go to file", "open a file by name")),
        "go to line": Command(keys=("ctrl", "g"), shows=("go to line",)),
        "explorer": Command(keys=("ctrl", "shift", "e"), aliases=("file explorer view", "files view")),
        "search view": Command(keys=("ctrl", "shift", "f"), aliases=("search in files", "find in files")),
        "source control": Command(keys=("ctrl", "shift", "g"), aliases=("git view",)),
        "extensions": Command(keys=("ctrl", "shift", "x"), aliases=("extensions view",)),
        "toggle sidebar": Command(keys=("ctrl", "b"), aliases=("side bar", "sidebar")),
        "toggle panel": Command(keys=("ctrl", "j"), aliases=("bottom panel",)),
    }),
    AppSpec("Spotify", frozenset({"spotify.exe"}), ("spotify",), {
        "search": Command(click=("Search",), keys=("ctrl", "k"), text=True, aliases=("search for", "find")),
    }),
    AppSpec("Discord", frozenset({"discord.exe"}), ("discord",), {
        "quick switcher": Command(keys=("ctrl", "k"), text=True, aliases=("search", "find", "jump to", "switch to")),
    }),
    AppSpec("Slack", frozenset({"slack.exe"}), ("slack",), {
        "jump to": Command(keys=("ctrl", "k"), text=True, aliases=("switch to", "find", "search")),
    }),
    AppSpec("Microsoft Teams", frozenset({"ms-teams.exe", "teams.exe"}), ("teams", "microsoft teams"), {
        "search": Command(click=("Search",), keys=("ctrl", "e"), text=True, aliases=("find",)),
    }),
)
# The shortcuts press_shortcut also allows in each app (only the documented ones above).
APP_SHORTCUTS = {process: frozenset("+".join(command.keys) for command in app.commands.values() if command.keys)
                 for app in APPS for process in app.processes}


def find_app(name: str) -> AppSpec | None:
    text = " ".join(re.findall(r"[a-z0-9]+", str(name).casefold()))
    return next((app for app in APPS if text in app.words or text == app.name.casefold()
                 or any(re.search(rf"\b{re.escape(word)}\b", text) for word in app.words)), None)


def find_command(app: AppSpec, name: str) -> str | None:
    text = " ".join(re.findall(r"[a-z0-9]+", str(name).casefold()))
    for key, command in app.commands.items():
        if text == key or text in command.aliases:
            return key
    for key, command in app.commands.items():
        if re.search(rf"\b{re.escape(key)}\b", text) or any(re.search(rf"\b{re.escape(a)}\b", text)
                                                             for a in command.aliases):
            return key
    return None


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _check(args: dict, context: ToolContext):
    app = find_app(args.get("app", ""))
    if app is None:
        return deny(f"Noria has no commands for {args.get('app')}; use click or press_shortcut for it.")
    if find_command(app, args.get("command", "")) is None:
        return clarify(f"What should I do in {app.name}? I can: {', '.join(app.commands)}.")
    return None


def _rows(context: ToolContext, window) -> list | None:
    """The window's rows after a fresh read (None when it could not be read)."""
    from .ui import _read
    read = _read(context, window)
    return None if isinstance(read, str) else read.rows


def _accessible(rows) -> bool:
    """More than the window frame: Minimize, Maximize, Close and the title are all a closed app shows."""
    return rows is not None and sum(1 for row in rows if row.get("key")) > 4


def _shows(rows, phrases) -> str:
    for row in rows or ():
        name = str(row.get("name") or "").casefold()
        if name and any(phrase in name for phrase in phrases):
            return row["name"]
    return ""


def _run(args: dict, context: ToolContext) -> ToolOutcome:
    from .ui import bring_forward, click, ready_window
    app = find_app(args["app"])
    key = find_command(app, args["command"])
    command = app.commands[key]
    window = ready_window({"window": app.name}, context, open_missing=True)
    if isinstance(window, str):
        return ToolOutcome("failed", window)
    if window.process.casefold() not in app.processes:
        return ToolOutcome("failed", f"The {app.name} window could not be found.")
    rows = _rows(context, window)
    done, how = "", ""
    if command.click and _accessible(rows):
        names = {str(row.get("name") or "").casefold(): row["name"] for row in rows if row.get("key")}
        target = next((names[name.casefold()] for name in command.click if name.casefold() in names), None)
        if target is not None:
            outcome = click.run({"control": target, "window": app.name, "request": "asked"}, context)
            if outcome.status in {"ok", "unverified"}:
                done, how = outcome.done or f"clicked {target} in {app.name}", f"clicked {target}"
    if not done and command.keys:
        window = bring_forward(context, window)
        if isinstance(window, str):
            return ToolOutcome("failed", window)
        if not context.desktop.press_keys(window.handle, command.keys):
            return ToolOutcome("failed", f"{app.name} was not in front, so the shortcut was not pressed.")
        shown = "+".join(part.capitalize() if len(part) > 1 else part.upper() for part in command.keys)
        done, how = f"pressed {shown} in {app.name}", f"pressed {shown}"
    if not done:
        reason = ("it does not show its controls to Windows accessibility" if not _accessible(rows)
                  else f"I couldn't find its {key} control")
        return ToolOutcome("failed", f"I couldn't do {key} in {app.name}: {reason}, and it has no documented "
                           "shortcut for it.")
    text = " ".join(str(args.get("text") or "").split())
    typed = ""
    if command.text and text:
        context.desktop.sleep(.4)
        front = context.desktop.foreground()
        if front is None or front.handle != window.handle:
            return ToolOutcome("unverified", f"{_cap(how)} in {app.name}, but it was no longer in front, so "
                               f"{text!r} was not typed.", done=done)
        count = context.desktop.type_text(window.handle, text)
        typed = f" and typed {text}" if count == len(text) else ""
        if not typed:
            return ToolOutcome("failed", f"{_cap(how)} in {app.name}, but the text did not all arrive.",
                               done=done, data={"partial_effect": count > 0})
    context.desktop.sleep(.5)
    after = _rows(context, window)
    seen = _shows(after, command.shows) if command.shows else ""
    if command.text and text and _accessible(after):
        seen = seen or _shows(after, (text.casefold(),))
    if seen:
        return ToolOutcome("ok", f"{_cap(how)}{typed} in {app.name}; it now shows {seen}.",
                           done=done + typed, data={"window": window.title})
    if not _accessible(after):
        return ToolOutcome("unverified", f"{_cap(how)}{typed} in {app.name}. {app.name} does not show its "
                           "controls to Windows accessibility, so I can't check the result.",
                           done=f"{done}{typed}, but {app.name} doesn't show its controls, so I can't check the result")
    return ToolOutcome("unverified", f"{_cap(how)}{typed} in {app.name}, but I can't see the result in its "
                       "window.", done=done + typed)


app_command = Tool(
    name="app_command", group="appcmd", tier=SAFE,
    description=("Do one named command in a desktop app: Claude (new chat); VS Code (command palette, quick open, "
                 "go to line, explorer, search view, source control, extensions, toggle sidebar, toggle panel); "
                 "Spotify, Teams (search, with text); Discord, Slack (quick switcher / jump to, with text). Opens "
                 "the app first if needed."),
    parameters={"type": "object", "properties": {
        "app": {"type": "string", "minLength": 1, "maxLength": 60},
        "command": {"type": "string", "minLength": 1, "maxLength": 60},
        "text": {"type": "string", "maxLength": 200, "description": "what to search for, when the command searches"}},
        "required": ["app", "command"]},
    run=_run, check=_check, private_args=("text",),
    describe=lambda args: f"{args.get('command')} in {args.get('app')}")


# "start a new chat in claude", "in vs code open the command palette", "open spotify and search lofi".
def app_route(text: str) -> dict | None:
    """app_command arguments when the words name a known app and one of its commands, else None."""
    folded = " ".join(re.findall(r"[a-z0-9']+", text.casefold()))
    for app in APPS:
        if not any(re.search(rf"\b{re.escape(word)}\b", folded) for word in app.words):
            continue
        key = find_command(app, folded)
        if key is None:
            return None
        args = {"app": app.name, "command": key}
        if app.commands[key].text:
            names = "|".join(map(re.escape, app.words))
            match = re.search(r"\b(?:search|find|look\s+up|jump\s+to|switch\s+to)\s+(?:(?:" + names + r")\s+)?"
                              r"(?:for\s+)?(?P<q>.+?)(?:\s+(?:in|on)\s+(?:" + names + r"))?\s*$", folded)
            if match and match.group("q").strip() not in app.words:
                args["text"] = match.group("q").strip()
        return args
    return None
