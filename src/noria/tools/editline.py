"""edit_line: add a few characters at the end of one line of a file, in VS Code (ability 1c, the line-62 demo).

"open VS Code, open D:\\Projects\\app, open main.c, add a semicolon at the end of line 62": VS Code opens the
folder and the file, Ctrl+G 62 goes to the line, End, the text is typed, Ctrl+S saves. The change is then
checked by reading the saved file from disk (inside the file scope of ability 1b): only what the disk
shows is reported. A line that already ends with the text is left alone. "Undo that" restores the file.
"""

import ntpath
import os
import re

from noria.agent.context import ToolContext
from noria.agent.policy import Decision, clarify, deny
from noria.agent.registry import SAFE, Tool, ToolOutcome, UndoRecord

MAX_BYTES = 2_000_000
WHAT = {"semicolon": ";", "semi colon": ";", "comma": ",", "colon": ":", "period": ".", "full stop": ".", "dot": ".",
        "closing bracket": ")", "closing parenthesis": ")", "closing brace": "}"}
WINDOW_SECONDS = 20.0
SAVE_SECONDS = 4.0


def _files(context):
    return getattr(context, "files", None)


def _plan(args: dict, context: ToolContext):
    """(path, original bytes, lines) or a Decision."""
    from .files import _observe, resolve_folder, resolve_items
    files = _files(context)
    if files is None:
        return deny("File actions are not available in this session.")
    name = " ".join(str(args.get("file") or "").split()).strip("\"'")
    if not name:
        return clarify("Which file should I change?")
    path = None
    if args.get("folder"):
        folder = resolve_folder(args["folder"], context)
        if isinstance(folder, Decision):
            return folder
        candidate = ntpath.join(folder, name)
        if os.path.isfile(candidate):
            path = candidate
        else:
            found = resolve_items({"name": name, "folder": args["folder"]}, context, "change", many=False)
            if isinstance(found, Decision):
                return found
            path = found[0]
    else:
        found = resolve_items({"name": name}, context, "change", many=False)
        if isinstance(found, Decision):
            return found
        path = found[0]
    try:
        path = files.scope.check(path)
    except Exception as exc:  # noqa: BLE001 - ScopeError or a missing file
        return deny(str(exc) or "That file is not there.")
    _observe(context, path)
    if os.path.isdir(path):
        return deny(f"{ntpath.basename(path)} is a folder, not a file.")
    if os.path.getsize(path) > MAX_BYTES:
        return deny(f"{ntpath.basename(path)} is too big for me to check after editing.")
    with open(path, "rb") as handle:
        data = handle.read()
    try:
        lines = data.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return deny(f"{ntpath.basename(path)} is not a text file I can check.")
    number = int(args["line"])
    if number < 1 or number > len(lines):
        return deny(f"{ntpath.basename(path)} has {len(lines)} lines, so there is no line {number}.")
    return path, data, lines


def _check(args: dict, context: ToolContext):
    text = str(args.get("add") or "")
    if not text or len(text) > 20 or "\n" in text or "\r" in text:
        return clarify("What should I add at the end of the line?")
    memo = getattr(context, "file_memo", {})
    key = "edit_line" + repr(sorted(args.items()))
    if key not in memo:
        memo[key] = _plan(args, context)
    plan = memo[key]
    return plan if isinstance(plan, Decision) else None


def _code_entry(context: ToolContext):
    try:
        match = context.apps.find("Visual Studio Code")
    except Exception:  # noqa: BLE001
        return None
    return match.entry if getattr(match, "kind", "") == "found" else None


def _eol(line: str) -> str:
    return line[len(line.rstrip("\r\n")):]


def _run(args: dict, context: ToolContext) -> ToolOutcome:
    from .ui import bring_forward
    plan = context.file_memo.get("edit_line" + repr(sorted(args.items()))) or _plan(args, context)
    if isinstance(plan, Decision):
        return ToolOutcome("failed", plan.reason or plan.question)
    path, original, lines = plan
    name, number, add = ntpath.basename(path), int(args["line"]), str(args["add"])
    body = lines[number - 1].rstrip("\r\n")
    already = body.rstrip().endswith(add)
    entry = _code_entry(context)
    if entry is None:
        return ToolOutcome("failed", "Visual Studio Code is not installed, so I can't open the file in it.")
    folder = ntpath.dirname(path)
    if args.get("folder"):
        from .files import resolve_folder
        chosen = resolve_folder(args["folder"], context)
        folder = chosen if isinstance(chosen, str) else folder
    desktop = context.desktop
    before = {window.handle: window.title for window in desktop.windows()}
    try:
        desktop.open_in_editor(entry, [folder, path])
    except (OSError, NotImplementedError):
        return ToolOutcome("failed", "Windows did not open VS Code.")
    window, waited = None, 0.0
    while waited < WINDOW_SECONDS and window is None:
        window = next((w for w in desktop.windows() if w.process.casefold() == "code.exe"
                       and name.casefold() in w.title.casefold() and before.get(w.handle) != w.title
                       or (w.process.casefold() == "code.exe" and w.title.casefold().lstrip("● ").startswith(
                           name.casefold() + " "))), None)
        if window is None:
            desktop.sleep(.5)
            waited += .5
    if window is None:
        return ToolOutcome("failed", f"VS Code did not show {name} in time, so nothing was changed.",
                           done="opened VS Code")
    opened = f"opened {name} in VS Code"
    if already:
        return ToolOutcome("ok", f"Line {number} of {name} already ends with {add!r}, so I changed nothing.",
                           done=f"{opened}; line {number} already ends with {add}")
    if window.title.lstrip().startswith("●"):
        return ToolOutcome("failed", f"{name} has unsaved changes in VS Code, so I didn't edit or save it.",
                           done=opened)
    window = bring_forward(context, window)
    if isinstance(window, str):
        return ToolOutcome("failed", window, done=opened)
    desktop.sleep(.8)  # The editor takes focus after the window appears.
    steps = ((("ctrl", "g"), None), (None, str(number)), (("enter",), None), (("end",), None), (None, add),
             (("ctrl", "s"), None))
    for keys, text in steps:
        if keys is not None:
            sent = desktop.press_keys(window.handle, keys)
        else:
            sent = desktop.type_text(window.handle, text) == len(text)
        if not sent:
            return ToolOutcome("failed", f"VS Code left the front while I was editing {name}; check the file before "
                               "saving it.", done=opened, data={"partial_effect": True})
        desktop.sleep(.35)
    expected = list(lines)
    expected[number - 1] = body + add + _eol(lines[number - 1])
    want = "".join(expected).encode("utf-8")
    now, waited = original, 0.0
    while waited < SAVE_SECONDS:
        with open(path, "rb") as handle:
            now = handle.read()
        if now != original:
            break
        desktop.sleep(.25)
        waited += .25

    def undo() -> str:
        with open(path, "rb") as handle:
            if handle.read() != now:
                raise RuntimeError("the file changed again since")
        with open(path, "wb") as handle:
            handle.write(original)
        return f"put {name} back as it was"

    if now == want:
        return ToolOutcome("ok", f"Added {add!r} at the end of line {number} of {name} and saved it; the file on disk "
                           f"now has it, and nothing else changed.", done=f"added {add} at the end of line {number} of "
                           f"{name} and saved it", undo=UndoRecord(f"the edit to line {number} of {name}", undo))
    if now == original:
        return ToolOutcome("failed", f"VS Code did not save the change: {name} on disk is unchanged.", done=opened,
                           data={"partial_effect": True})
    return ToolOutcome("failed", f"{name} changed on disk, but not exactly as asked (line {number} is not just the "
                       "old line with the addition). Say 'undo that' to put the file back.", done=opened,
                       undo=UndoRecord(f"the edit to {name}", undo), data={"partial_effect": True})


edit_line = Tool(
    name="edit_line", group="files", tier=SAFE,
    description=("Add a few characters (e.g. a semicolon) at the end of one line of a text file, in VS Code, then "
                 "save and check it on disk. E.g. 'add a semicolon at the end of line 62 of main.c'."),
    parameters={"type": "object", "properties": {
        "file": {"type": "string", "minLength": 1, "maxLength": 260},
        "line": {"type": "integer", "minimum": 1, "maximum": 1000000},
        "add": {"type": "string", "minLength": 1, "maxLength": 20, "description": "the characters to add, e.g. ;"},
        "folder": {"type": "string", "maxLength": 260, "description": "the project folder, if said"}},
        "required": ["file", "line", "add"]},
    run=_run, check=_check,
    describe=lambda args: f"add {args.get('add')} at the end of line {args.get('line')} of {args.get('file')}")


_ROUTE = re.compile(
    r"^\W*(?:(?:please|then)\s+)?(?:open\s+(?:vs\s?code|visual\s+studio\s+code|code)\s*,?\s*(?:and\s+|then\s+)*)?"
    r"(?:open\s+(?:the\s+)?(?:folder\s+|project\s+)?(?P<folder>(?:[a-z]:[\\/]|documents[\\/]|desktop[\\/])[^,]+?)\s*,?\s*"
    r"(?:and\s+|then\s+)*)?"
    r"(?:open\s+(?:the\s+file\s+)?(?P<file>[^,\s]+(?:\.[a-z0-9]+))\s*,?\s*(?:and\s+|then\s+)*)?"
    r"add\s+(?:a\s+|an\s+)?(?P<what>semi\s?colon|comma|colon|period|full\s+stop|dot|closing\s+(?:bracket|parenthesis|"
    r"brace)|\"[^\"]{1,20}\"|'[^']{1,20}')\s+(?:at|to)\s+the\s+end\s+of\s+line\s+(?P<line>\d{1,6})"
    r"(?:\s+(?:of|in)\s+(?P<file2>[^,\s]+\.[a-z0-9]+))?\s*[.!]*$", re.I)


def edit_route(text: str) -> dict | None:
    """edit_line arguments for "open VS Code, open D:\\Projects\\x, open main.c, add a semicolon at the end of
    line 62" (or "add a comma at the end of line 3 of notes.txt"), else None."""
    match = _ROUTE.match(" ".join(text.replace("\u2019", "'").split()))
    if match is None or not (match.group("file") or match.group("file2")):
        return None
    what = match.group("what").casefold()
    add = what[1:-1] if what[:1] in {"'", '"'} else WHAT.get(" ".join(what.split()), WHAT.get(what.replace(" ", "")))
    if not add:
        return None
    args = {"file": match.group("file") or match.group("file2"), "line": int(match.group("line")), "add": add}
    if match.group("folder"):
        args["folder"] = match.group("folder").strip()
    return args
