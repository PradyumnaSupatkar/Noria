"""Files and folders in the user's own places (ability 1b): find, list, open, create, rename, move,
copy, and delete to the Recycle Bin.

Tiers: finding, listing and opening are tier 0. Creating, renaming, moving and copying one item is
tier 1 and can be undone; replacing an existing file, or acting on more than five items, asks once.
Deleting asks twice (the item(s) and count, then "yes, delete it") and only ever moves items to the
Recycle Bin; "undo that" puts them back. Emptying the Recycle Bin is refused.

Every path is checked by noria.files.scope after resolving links, and every change is checked on
disk; replies say only what the disk shows. File and folder names stay on this PC: look_up never
sends them (they are recorded as observed), and memory keeps only what the user says to remember.
"""

from dataclasses import dataclass
from datetime import datetime
import json
import ntpath
import os
import re

from noria.agent.context import ToolContext
from noria.agent.policy import CONFIRM, Decision, ask, clarify, deny
from noria.agent.registry import DESTRUCTIVE, READ, SAFE, Tool, ToolOutcome, UndoRecord
from noria.files.disk import KINDS, FileError, split_name
from noria.files.scope import ScopeError

MAX_SHOWN = 10
ASK_OVER = 5            # More items than this asks once before a create, move or copy.
MAX_ITEMS = 50          # More than this at once is refused.
WHEN = ("today", "yesterday", "this week", "this month", "latest")
NOT_AVAILABLE = "File actions are not available in this session."
EMPTY_BIN = ("I never empty the Recycle Bin: that deletes files for good. You can empty it yourself if you are "
             "sure.")
_NOUN = {"pdf": "PDF", "photo": "photo", "video": "video", "music": "song", "document": "document",
         "word": "Word document", "spreadsheet": "spreadsheet", "presentation": "presentation", "text": "text file",
         "archive": "zip file", "installer": "installer", "folder": "folder"}

# "this file", "these files", "the selected ones": File Explorer's selection.
_SELECTION = re.compile(r"^(?:(?:this|these|the\s+selected|selected|the\s+highlighted)(?:\s+(?:files?|folders?|items?|"
                        r"ones?|pdfs?|photos?|pictures?|documents?))?|(?:the\s+)?selection)$", re.I)
_SELECTION_IN = re.compile(r"\b(?:this|these)\s+(?:files?|folders?|items?|pdfs?|photos?|pictures?|documents?)\b|"
                           r"\b(?:the\s+)?selected\s+(?:files?|folders?|items?|ones?)\b|\bwhat(?:'s|\s+is|\s+i\s+have)\s+"
                           r"selected\b", re.I)
# "it", "that file", "those": what the last file tool found or changed.
_THAT = re.compile(r"^(?:it|that|them|those|the\s+same(?:\s+(?:one|file|folder))?|that\s+(?:one|file|folder)|those\s+"
                   r"(?:ones|files|folders)|the\s+(?:file|folder|one))$", re.I)
_BIN = re.compile(r"\b(?:recycle\s*bin|trash(?:\s+can)?|wastebasket)\b", re.I)
_ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}


def _files(context: ToolContext):
    return getattr(context, "files", None)


def _join(items: list[str], word: str = "and") -> str:
    items = [item for item in items if item]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {word} " + items[-1]


def place_phrase(scope, folder: str, preposition: str = "in") -> str:
    """"in Documents", "on the Desktop", "in D:\\Books", "from Downloads"."""
    label = scope.where(folder)
    if label in {"Desktop", "D:"}:
        word = preposition if preposition in {"from", "to"} else "on"
        return f"{word} the Desktop" if label == "Desktop" else f"{word} D:"
    return f"{preposition} {label}"


def item_phrase(scope, path: str, preposition: str = "in") -> str:
    return f"{ntpath.basename(path)} {place_phrase(scope, ntpath.dirname(path), preposition)}"


def _when_text(timestamp: float, now: float) -> str:
    moment, today = datetime.fromtimestamp(timestamp), datetime.fromtimestamp(now).date()
    hour = moment.strftime("%I").lstrip("0") or "12"
    if moment.date() == today:
        return f"today {hour}:{moment:%M} {moment:%p}"
    if (today - moment.date()).days == 1:
        return f"yesterday {hour}:{moment:%M} {moment:%p}"
    return f"{moment.day} {moment:%b %Y}"


def _observe(context: ToolContext, *values) -> None:
    """File and folder names (and their stems) are private: look_up never sends them."""
    for value in values:
        if isinstance(value, str) and value.strip():
            name = ntpath.basename(value.strip().rstrip("\\")) or value
            context.observe(name, ntpath.splitext(name)[0], value)


# -- grounding: the user's own words fill what the model left out --------------------------------

_WHEN_WORDS = (("yesterday", re.compile(r"\byesterday\b", re.I)), ("today", re.compile(r"\btoday\b|\bthis\s+morning\b", re.I)),
               ("this week", re.compile(r"\bthis\s+week\b|\bpast\s+week\b|\blast\s+(?:few|couple\s+of)\s+days\b", re.I)),
               ("this month", re.compile(r"\bthis\s+month\b|\bpast\s+month\b", re.I)),
               ("latest", re.compile(r"\b(?:latest|newest|most\s+recent(?:ly)?|last\s+(?:file|one|thing|download)|"
                                     r"just\s+downloaded|downloaded\s+last)\b", re.I)))


def _said(value: str, words: str) -> bool:
    """Every word of ``value`` (a folder or type the model filled in) is in the user's words."""
    wanted = re.findall(r"[a-z0-9]+", str(value).casefold())
    have = set(re.findall(r"[a-z0-9]+", words.casefold()))
    have |= {word.rstrip("s") for word in have}
    return bool(wanted) and all(w in have or w.rstrip("s") in have for w in wanted)


def grounded(args: dict, context: ToolContext) -> dict:
    """Arguments with the user's own words applied: "the file I downloaded today" -> when today, in
    Downloads; "the newest PDF" -> latest, pdf. A time, folder or type the user did not say is dropped
    (benchmark: the model added "today" or "Documents" on its own, and the real file was missed)."""
    request = (getattr(context, "request", "") or "").replace("\u2019", "'")
    said = " ".join([request, *getattr(context, "earlier", ())])
    args = dict(args)
    args.pop("when", None)
    for value, pattern in _WHEN_WORDS:
        if pattern.search(request):
            args["when"] = value
            break
    if args.get("folder") and not _said(args["folder"], said):
        args.pop("folder")  # A path too (benchmark: an unsaid "Documents\Taxes" hid the file in Downloads).
    if args.get("kind"):
        from noria.files.disk import KIND_WORDS
        kind_words = {word for word, kind in KIND_WORDS.items() if kind == args["kind"]} | {args["kind"]}
        if not any(re.search(rf"\b{re.escape(word)}\b", said, re.I) for word in kind_words):
            args.pop("kind")
    if not args.get("folder") and re.search(r"\bdownloaded\b", request, re.I):
        args["folder"] = "Downloads"
    if not args.get("folder"):
        tail = re.search(r"\b(?:in|inside|from)\s+(?:the\s+|my\s+)?(?P<f>[\w\\ -]{3,60}?)(?:\s+folder)?\s*[.!?]*$", request,
                         re.I)
        if tail and _files(context) is not None and _files(context).scope.place(tail.group("f")) is None and \
                not re.search(r"\b(?:downloads?|documents?|desktop|pictures|music|videos)\b", tail.group("f"), re.I):
            if isinstance(resolve_folder(tail.group("f"), context), str):
                args["folder"] = tail.group("f")  # "delete archive in noriasmoketest": that folder, found by name.
    if not args.get("folder"):
        source = re.search(r"\b(?:in|from|on)\s+(?:my\s+|the\s+)?(?P<place>d\s+drive|[a-z]+)(?:\s+folder)?\b", request,
                           re.I)
        files = _files(context)
        if source and files is not None and files.scope.place(source.group("place")) is not None:
            args["folder"] = source.group("place")
    if args.get("when") and args.get("when") not in WHEN:
        args.pop("when")
    return args


# -- resolving what the user means ---------------------------------------------------------------

@dataclass
class Resolved:
    paths: list
    replace: bool = False
    destination: str = ""


def _memo(context: ToolContext, key: str, compute):
    """The policy check and the run resolve the same arguments once (scanning can take seconds)."""
    memo = getattr(context, "file_memo", None)
    if memo is None:
        return compute()
    if key not in memo:
        memo[key] = compute()
    return memo[key]


def _key(tool: str, args: dict) -> str:
    return tool + json.dumps({k: v for k, v in args.items() if k != "request"}, sort_keys=True, default=str)


def front_explorer(context: ToolContext):
    """The front app window (Noria's own terminal aside) when it is File Explorer, else None."""
    desktop = context.desktop
    for window in desktop.windows():
        if window.minimized or desktop.is_terminal(window):
            continue
        return window if window.process.casefold() == "explorer.exe" else None
    return None


def _explorer_view(context: ToolContext):
    window = front_explorer(context)
    if window is None:
        return None
    try:
        return _files(context).shell.explorer_view(window.handle)
    except Exception:  # noqa: BLE001 - an Explorer that does not answer has no selection to use
        return None


def _checked(context: ToolContext, paths) -> list | Decision:
    scope, out = _files(context).scope, []
    for path in paths:
        try:
            out.append(scope.check(path))
        except ScopeError as exc:
            return deny(str(exc))
        except FileNotFoundError:
            return deny(f"{ntpath.basename(path)} is not there any more.")
    _observe(context, *out)
    return out


def _selected(context: ToolContext, verb: str) -> list | Decision:
    view = _explorer_view(context)
    if view is None:
        return clarify(f"Which file should I {verb}? Select it in File Explorer, or tell me its name.")
    if not view.get("paths"):
        return clarify(f"Nothing is selected in File Explorer. Which file should I {verb}?")
    return _checked(context, view["paths"])


def resolve_folder(text: str, context: ToolContext) -> str | Decision:
    """A folder the user named: a place ("Downloads"), a path ("D:\\Books", "Documents\\Taxes"), a
    folder inside a place ("Projects in Documents"), or a folder found by name."""
    files = _files(context)
    scope = files.scope
    raw = " ".join(str(text).split()).strip().strip("\"'")
    _observe(context, raw)
    place = scope.place(raw)
    if place is not None:
        return place.path
    if re.match(r"^[a-zA-Z]:", raw):
        try:
            path = scope.check(raw)
        except ScopeError as exc:
            return deny(str(exc))
        except FileNotFoundError:
            return deny(f"I couldn't find the folder {raw}.")
        return path if os.path.isdir(path) else deny(f"{ntpath.basename(path)} is a file, not a folder.")
    head, sep, rest = raw.replace("/", "\\").partition("\\")
    base = scope.place(head) if sep else None
    if base is not None and rest:
        try:
            path = scope.check(ntpath.join(base.path, rest.replace("/", "\\")))
        except ScopeError as exc:
            return deny(str(exc))
        except FileNotFoundError:
            return deny(f"I couldn't find the folder {raw}.")
        return path if os.path.isdir(path) else deny(f"{ntpath.basename(path)} is a file, not a folder.")
    folders, name = None, raw
    inner = re.match(r"^(?P<name>.+?)\s+(?:folder\s+)?(?:in|on|inside|under)\s+(?P<place>.+)$", raw, re.I)
    if inner:
        # "Archive in Documents\NoriaSmokeTest": the named folder inside that one (live: the parent opened).
        within = scope.place(inner.group("place"))
        within = within.path if within is not None else resolve_folder(inner.group("place"), context)
        if isinstance(within, str):
            child = re.sub(r"^(?:my|the)\s+|\s+(?:folder|directory)$", "", inner.group("name"), flags=re.I).strip()
            direct = ntpath.join(within, child)
            if child and os.path.isdir(direct) and scope.allowed(direct):
                return scope.check(direct)
            folders, name = [within], inner.group("name")
    name = re.sub(r"^(?:my|the)\s+|\s+(?:folder|directory)$", "", name, flags=re.I).strip()
    if not name:
        return clarify("Which folder do you mean?")
    matches = files.find(name=name, kind="folder", folders=folders, limit=12)
    if not matches:
        return deny(f"I couldn't find a folder called {name}.{_near(files, name, folders)}")
    picked = _pick(matches, context, "use", folder=True)
    return picked[0] if isinstance(picked, list) else picked


def _near(files, name: str, folders) -> str:
    """" Did you mean NoriaSmokeTest?" for a folder name that is close but not close enough."""
    from noria.files.disk import name_score
    close = sorted(((name_score(name, entry.name, folder=True), entry.name) for entry in files.scan(folders)
                    if entry.folder), reverse=True)[:1]
    return f" Did you mean {close[0][1]}?" if close and close[0][0] >= .5 else ""


def _count_inside(path: str, limit: int = 10000) -> int:
    count = 0
    for _folder, folders, names in os.walk(path):
        count += len(folders) + len(names)
        if count >= limit:
            break
    return count


def _chosen(context: ToolContext, paths: list[str]) -> str | None:
    """The user's answer to "Which one ...?": an ordinal, or a folder named in their words."""
    choices = [p for p in getattr(context, "file_choices", []) if p in paths]
    if len(choices) < 2:
        return None
    request = " " + " ".join(re.findall(r"[\w:]+", (context.request or "").casefold())) + " "
    for word, index in _ORDINALS.items():
        if f" {word} " in request and index < len(choices):
            return choices[index]
    if " last one " in request:
        return choices[-1]
    scope = _files(context).scope
    named = [p for p in choices if any(f" {w} " in request for w in
                                       re.findall(r"[\w:]+", scope.where(ntpath.dirname(p)).casefold()) if len(w) > 1)]
    return named[0] if len(named) == 1 else None


def _pick(matches, context: ToolContext, verb: str, *, folder: bool = False) -> list | Decision:
    """One item from scored matches; several equally good ones -> ask with up to three choices."""
    top = matches[0][0]
    close = [entry for score, entry in matches if score >= top - 0.03]
    if len(close) == 1:
        return [close[0].path]
    chosen = _chosen(context, [entry.path for entry in close])
    if chosen is not None:
        return [chosen]
    scope = _files(context).scope
    context.file_choices = [entry.path for entry in close[:3]]
    options = [item_phrase(scope, entry.path) for entry in close[:3]]
    if len(set(options)) < len(options):  # Same name and folder: say when each was changed.
        options = [f"{option} (changed {_when_text(entry.modified, _files(context).clock())})"
                   for option, entry in zip(options, close[:3])]
    more = ", or another one" if len(close) > 3 else ""
    noun = "folder" if folder else "one"
    return clarify(f"Which {noun} should I {verb}: {_join(options, 'or')}{more}?")


def _not_found(stem: str, kind: str | None, folders, context: ToolContext) -> Decision:
    files = _files(context)
    what = (f"a {_NOUN.get(kind, 'file')} called {stem}" if stem else
            f"any {_NOUN.get(kind, 'file')}s" if kind else "anything")
    where = f" {place_phrase(files.scope, folders[0])}" if folders else ""
    deeper = " I searched as far as I could in the time; it may be deeper down." if files.truncated else ""
    return deny(f"I couldn't find {what}{where}.{deeper}")


def resolve_items(args: dict, context: ToolContext, verb: str, *, many: bool = True) -> list | Decision:
    """The item(s) a request means, checked against the scope; or a question / refusal."""
    files = _files(context)
    args = grounded(args, context)
    name = " ".join(str(args.get("name") or "").split())
    request = context.request or ""
    _observe(context, name)
    if _BIN.search(name) or (not name and _BIN.search(request) and verb == "delete"):
        return deny(EMPTY_BIN if verb == "delete" else "I don't work inside the Recycle Bin.")
    if _SELECTION.match(name) or (not name and _SELECTION_IN.search(request)):
        return _selected(context, verb)
    last = list(getattr(context, "file_last", []) or [])
    if _THAT.match(name) or (not name and not args.get("kind") and not args.get("when") and last
                             and re.search(r"\b(?:it|that|them|those)\b", request, re.I)):
        if not last:
            return clarify(f"Which file should I {verb}?")
        plural = re.search(r"\b(?:them|those|these|all)\b", f"{name} {request}", re.I)
        if len(last) > 1 and (not many or not plural):  # "move it" after a list of results: which one?
            checked = _checked(context, last[:3])
            if isinstance(checked, Decision):
                return checked
            return _pick([(1.0, files.entry(path)) for path in checked], context, verb)
        return _checked(context, last)
    folders = None
    if args.get("folder"):
        folder = resolve_folder(args["folder"], context)
        if isinstance(folder, Decision):
            return folder
        folders = [folder]
    if name and (re.match(r"^[a-zA-Z]:", name) or re.search(r"[\\/]", name)):
        return _checked(context, [_full_path(name, folders, files.scope)])
    stem, said_kind = split_name(name) if name else ("", None)
    kind = args.get("kind") or said_kind
    when = args.get("when")
    def says_folder(word: str) -> bool:
        """The user's words make this item a folder: "the folder named archive", "the archive folder" (not "to
        my documents folder", which is the destination)."""
        if not word:
            return False
        named = re.escape(word)
        return bool(re.search(rf"\bfolders?\s+(?:named|called)\s+(?:the\s+)?{named}\b|\b{named}\s+folder\b", request,
                              re.I))

    if not stem and said_kind and name and len(name.split()) <= 3:
        # "delete the archive": a word that names a type is a name when something is called that, or when the
        # user said it is a folder (live: "the folder named archive" looked for zip files).
        word = re.sub(r"^(?:the|my|a)\s+|\s+(?:folder|directory)$", "", name, flags=re.I)
        if says_folder(word) or files.find(name=word, folders=folders, limit=1):
            stem, kind = word, ("folder" if says_folder(word) else None)
    if stem and kind in (None, said_kind) and says_folder(stem):
        kind = "folder"
    if not stem and not kind:
        kind = _kind_in(request)  # "move all the pdfs in downloads": the type the user said.
    if not stem and kind and re.search(r"\b(?:all|every|each)\b", request, re.I):
        args["all"] = True
    if not stem:
        if not kind and not when:
            return clarify(f"Which file should I {verb}?")
        if folders is None and when != "latest" and many:
            return clarify(f"Which folder should I {verb} the {_NOUN.get(kind, 'file')}s from?")
        matches = files.find(kind=kind, when=when, folders=folders, limit=MAX_ITEMS + 1)
        if not matches:
            return _not_found("", kind, folders, context)
        if when == "latest":
            newest = max((entry for _score, entry in matches), key=lambda entry: entry.modified)
            return [newest.path]
        if not many:
            return [matches[0][1].path] if len(matches) == 1 else _pick(
                [(1.0, entry) for _score, entry in matches], context, verb)
        return [entry.path for _score, entry in matches]
    matches = files.find(name=stem, kind=kind, when=when, folders=folders, limit=MAX_ITEMS + 1)
    if not matches:
        return _not_found(stem, kind, folders, context)
    if args.get("all") and many:
        return [entry.path for _score, entry in matches]
    if when == "latest":
        top = matches[0][0]
        newest = max((entry for score, entry in matches if score >= top - 0.03), key=lambda entry: entry.modified)
        return [newest.path]
    return _pick(matches, context, verb)


def _full_path(text: str, folders, scope) -> str:
    """A path as said: "D:\\Books\\a.pdf", "Documents\\Taxes\\a.pdf", or a name inside ``folders``."""
    text = text.replace("/", "\\")
    if re.match(r"^[a-zA-Z]:", text):
        return text
    head, _sep, rest = text.partition("\\")
    place = scope.place(head)
    if place is not None and rest:
        return ntpath.join(place.path, rest)
    return ntpath.join(folders[0], text) if folders else text


def _kind_in(text: str) -> str | None:
    """The one file type the user's words name ("the pdfs", "my photos"), or None."""
    from noria.files.disk import KIND_WORDS
    found = {KIND_WORDS[word] for word in re.findall(r"[a-z0-9]+", text.casefold())
             if word in KIND_WORDS and KIND_WORDS[word] not in {"document", "folder"}}
    return found.pop() if len(found) == 1 else None


def _describe_items(scope, paths: list[str], preposition: str = "from") -> str:
    """"budget.xlsx from Documents"; "3 items from Downloads: a.pdf, b.pdf and c.pdf"."""
    if len(paths) == 1:
        if os.path.isdir(paths[0]):
            inside = _count_inside(paths[0])
            return (f"the folder {item_phrase(scope, paths[0], preposition)} "
                    f"({'empty' if not inside else str(inside) + (' item' if inside == 1 else ' items') + ' inside'})")
        return item_phrase(scope, paths[0], preposition)
    folders = {ntpath.normcase(ntpath.dirname(path)) for path in paths}
    where = f" {place_phrase(scope, ntpath.dirname(paths[0]), preposition)}" if len(folders) == 1 else ""
    names = [ntpath.basename(path) for path in paths[:3]]
    if len(paths) > 3:
        names.append(f"{len(paths) - 3} more")
    return f"{len(paths)} items{where}: {_join(names)}"


# -- reading tools ------------------------------------------------------------------------------

def _find_files(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    args = grounded(args, context)
    _observe(context, args.get("name") or "", args.get("folder") or "")
    stem, said_kind = split_name(args.get("name") or "")
    kind, when = args.get("kind") or said_kind, args.get("when")
    if _SELECTION.match(" ".join(str(args.get("name") or "").split())):
        view = _explorer_view(context)
        if view is None:
            return ToolOutcome("failed", "File Explorer is not in front, so there is no selection to read.")
        paths = view.get("paths", [])
        _observe(context, *paths)
        context.file_last = list(paths)
        items = [{"name": ntpath.basename(p), "in": files.scope.where(ntpath.dirname(p))} for p in paths[:MAX_SHOWN]]
        return ToolOutcome("ok" if paths else "empty", f"{len(paths)} item(s) selected in File Explorer.",
                           data={"selected": len(paths), "items": items})
    folders = None
    if args.get("folder"):
        folder = resolve_folder(args["folder"], context)
        if isinstance(folder, Decision):
            return ToolOutcome("failed", folder.reason or folder.question)
        folders = [folder]
    if not (stem or kind or when or folders):
        return ToolOutcome("failed", "Say what to look for: a name, a type (PDFs, photos), or when (today).")
    matches = files.find(name=stem, kind=kind, when=when, folders=folders, limit=200)
    if when == "latest" or (when and not stem):
        matches.sort(key=lambda pair: -pair[1].modified)
    plural = lambda n: "" if n == 1 else "s"  # noqa: E731
    where = f" {place_phrase(files.scope, folders[0])}" if folders else ""
    if not matches:
        what = (f"{_NOUN.get(kind, 'file')}s" if kind else "items") + (f" matching {stem}" if stem else "")
        deeper = " (the search stopped early; it may be deeper down)" if files.truncated else ""
        return ToolOutcome("empty", f"No {what}{where}{' from ' + when if when and when != 'latest' else ''}{deeper}.")
    shown = [entry for _score, entry in matches[:1 if when == "latest" else MAX_SHOWN]]
    now = files.clock()
    _observe(context, *(entry.path for entry in shown))
    context.file_last = [entry.path for entry in shown]
    context.file_choices = [entry.path for entry in shown[:3]]
    items = [{"name": entry.name, "in": files.scope.where(ntpath.dirname(entry.path)),
              "type": "folder" if entry.folder else (entry.extension.lstrip(".") or "file"),
              "changed": _when_text(entry.modified, now)} for entry in shown]
    total = len(matches)
    what = (f"{_NOUN.get(kind, 'file')}{plural(total)}" if kind else f"item{plural(total)}") + (
        f" matching {stem}" if stem else "")
    message = (f"Found {total} {what}{where}" + (f"; the first {len(shown)} are in items" if total > len(shown) else "")
               + (" (the search stopped early)" if files.truncated else "") + ". Names stay on this PC.")
    return ToolOutcome("ok", message, data={"found": total, "items": items})


find_files = Tool(
    name="find_files", group="files", tier=READ,
    description=("Find files or folders on this PC (Desktop, Documents, Downloads, Pictures, Music, Videos, D:) "
                 "by name (typos are fine), type (kind: pdf, photo, video...) and/or when they were saved (today, "
                 "latest...). Use for 'where did I put the lease', 'which spreadsheets did I save this week'."),
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "maxLength": 200, "description": "part of the file or folder name, as said"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "when": {"type": "string", "enum": list(WHEN)},
        "folder": {"type": "string", "maxLength": 260, "description": "where to look, e.g. Pictures"}}},
    run=_find_files)


def _list_folder(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    folder = args.get("folder")
    if not folder:
        view = _explorer_view(context)
        folder = view.get("folder") if view else None
        if not folder:
            return ToolOutcome("failed", "Say which folder to list, e.g. Downloads.")
    path = resolve_folder(folder, context)
    if isinstance(path, Decision):
        return ToolOutcome("failed", path.reason or path.question)
    try:
        items = files.listing(path)
    except (ScopeError, FileError) as exc:
        return ToolOutcome("failed", str(exc))
    where = files.scope.where(path)
    if not items:
        return ToolOutcome("empty", f"{where} is empty.")
    items.sort(key=lambda entry: (not entry.folder, entry.name.casefold()))
    now = files.clock()
    shown = items[:30]
    _observe(context, *(entry.path for entry in shown))
    context.file_last = []
    folders = sum(entry.folder for entry in items)
    message = (f"{where} has {folders} folder(s) and {len(items) - folders} file(s)"
               + (f"; the first {len(shown)} are in items" if len(items) > len(shown) else "") + ".")
    return ToolOutcome("ok", message, data={"folder": where, "items": [
        {"name": entry.name, "type": "folder" if entry.folder else (entry.extension.lstrip(".") or "file"),
         "changed": _when_text(entry.modified, now)} for entry in shown]})


list_folder = Tool(
    name="list_folder", group="files", tier=READ,
    description="List what is in one folder, e.g. 'show the contents of my Pictures'.",
    parameters={"type": "object", "properties": {
        "folder": {"type": "string", "maxLength": 260, "description": "e.g. Pictures, Music\\Albums"}}},
    run=_list_folder)


def _wait_window(context: ToolContext, before: dict, matches, seconds: float = 4.0):
    desktop, waited = context.desktop, 0.0
    while True:
        for window in desktop.windows():
            if matches(window) and before.get(window.handle) != window.title:
                return window
        if waited >= seconds:
            return None
        desktop.sleep(.25)
        waited += .25


def _forward(context: ToolContext, window) -> bool:
    from .ui import bring_forward
    try:
        return not isinstance(bring_forward(context, window), str)
    except Exception:  # noqa: BLE001 - it opened; only bringing it forward failed
        return False


def _open_check(args: dict, context: ToolContext):
    if _files(context) is None:
        return None
    found = _memo(context, _key("open_file", args), lambda: resolve_items(args, context, "open", many=False))
    return found if isinstance(found, Decision) else None


def _open_file(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    found = _memo(context, _key("open_file", args), lambda: resolve_items(args, context, "open", many=False))
    if isinstance(found, Decision):
        return ToolOutcome("failed", found.reason or found.question)
    path = found[0]
    name = ntpath.basename(path)
    before = {w.handle: w.title for w in context.desktop.windows()}
    try:
        files.shell.open(path)
    except (OSError, FileError) as exc:
        return ToolOutcome("failed", f"Windows could not open {name} ({exc.__class__.__name__}).")
    context.file_last = [path]
    stem = ntpath.splitext(name)[0].casefold() if not os.path.isdir(path) else name.casefold()
    window = _wait_window(context, before, lambda w: stem[:40] in w.title.casefold())
    where = place_phrase(files.scope, ntpath.dirname(path), "from")
    if window is None:
        return ToolOutcome("unverified", f"Asked Windows to open {name} {where}; its window has not appeared yet.",
                           done=f"asked Windows to open {name}")
    _forward(context, window)
    return ToolOutcome("ok", f"Opened {name} {where}.", done=f"opened {name}", data={"window": window.title})


open_file = Tool(
    name="open_file", group="files", tier=READ,
    description="Open a file with its default app (or a folder in File Explorer), found by name, type or 'this file'.",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "maxLength": 200, "description": "the file as said, e.g. lease, the holiday video, this file"},
        "folder": {"type": "string", "maxLength": 260, "description": "where it is, if said"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "when": {"type": "string", "enum": list(WHEN)}}},
    run=_open_file, check=_open_check)


def _open_folder_check(args: dict, context: ToolContext):
    if _files(context) is None:
        return None
    if args.get("name"):
        found = _memo(context, _key("open_folder", args), lambda: resolve_items(args, context, "show", many=False))
    elif args.get("folder"):
        found = _memo(context, _key("open_folder", args), lambda: resolve_folder(args["folder"], context))
    else:
        return clarify("Which folder should I open?")
    return found if isinstance(found, Decision) else None


def _open_folder(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    reveal = bool(args.get("name"))
    if reveal:
        found = _memo(context, _key("open_folder", args), lambda: resolve_items(args, context, "show", many=False))
    else:
        found = _memo(context, _key("open_folder", args), lambda: resolve_folder(args.get("folder", ""), context))
    if isinstance(found, Decision):
        return ToolOutcome("failed", found.reason or found.question)
    path = found[0] if isinstance(found, list) else found
    folder = ntpath.dirname(path) if reveal else path
    label = files.scope.where(folder)
    title = (ntpath.basename(folder.rstrip("\\")) or folder).casefold()
    explorer = lambda w: w.process.casefold() == "explorer.exe" and (  # noqa: E731
        w.title.casefold() == title or w.title.casefold().startswith(title + " - "))
    if not reveal:
        open_window = next((w for w in context.desktop.windows() if explorer(w)), None)
        if open_window is not None and _forward(context, open_window):
            return ToolOutcome("ok", f"Brought {label} to the front in File Explorer.", done=f"showed {label}",
                               data={"window": open_window.title})
    before = {w.handle: w.title for w in context.desktop.windows()}
    try:
        files.shell.reveal(path) if reveal else files.shell.open(folder)
    except (OSError, FileError) as exc:
        return ToolOutcome("failed", f"File Explorer did not open ({exc.__class__.__name__}).")
    if reveal:
        context.file_last = [path]
    window = _wait_window(context, before, explorer)
    what = f"{ntpath.basename(path)} in {label}" if reveal else label
    if window is None:
        return ToolOutcome("unverified", f"Asked File Explorer to show {what}; its window has not appeared yet.",
                           done=f"asked File Explorer to show {what}")
    _forward(context, window)
    return ToolOutcome("ok", f"Showed {what} in File Explorer.", done=f"showed {what} in File Explorer",
                       data={"window": window.title})


open_folder = Tool(
    name="open_folder", group="files", tier=READ,
    description=("Open a folder in File Explorer (folder), or show where a file is with it selected (name). "
                 "E.g. 'bring up my Music folder', 'reveal where the lease is'."),
    parameters={"type": "object", "properties": {
        "folder": {"type": "string", "maxLength": 260, "description": "the folder to open, e.g. Music"},
        "name": {"type": "string", "maxLength": 200, "description": "a file to show selected in its folder"}}},
    run=_open_folder, check=_open_folder_check)


# -- changing tools ------------------------------------------------------------------------------

def _undo_run(steps):
    """An UndoRecord body: run each reversal (newest first) and say what was put back."""
    def run() -> str:
        phrases = []
        for step in reversed(steps):
            phrases.append(step())
        return _join([phrase for phrase in phrases if phrase])
    return run


def _restore_step(files, item):
    def step() -> str:
        files.restore(item)
        return f"put {ntpath.basename(item.original)} back {place_phrase(files.scope, ntpath.dirname(item.original))}"
    return step


def _parent_for_new(args: dict, context: ToolContext, what: str) -> str | Decision:
    if args.get("folder"):
        return resolve_folder(args["folder"], context)
    view = _explorer_view(context)
    if view and view.get("folder") and _files(context).scope.allowed(view["folder"]):
        return _files(context).scope.check(view["folder"])
    return clarify(f"Where should I create {what}: on the Desktop, in Documents, or somewhere else?")


def _clean_name(name: str) -> str:
    return " ".join(str(name or "").split()).strip().strip("\"'")


def _create_folder_plan(args: dict, context: ToolContext):
    name = _clean_name(args.get("name"))
    _observe(context, name)
    if not name:
        return clarify("What should I call the new folder?")
    parent = _parent_for_new(args, context, f"the folder {name}")
    if isinstance(parent, Decision):
        return parent
    files = _files(context)
    try:
        target = files.scope.check(ntpath.join(parent, name), exists=False)
    except ScopeError as exc:
        return deny(str(exc))
    if os.path.lexists(target):
        return deny(f"There is already something called {name} {place_phrase(files.scope, parent)}.")
    return Resolved([parent], destination=name)


def _create_folder_check(args: dict, context: ToolContext):
    if _files(context) is None:
        return None
    plan = _memo(context, _key("create_folder", args), lambda: _create_folder_plan(args, context))
    return plan if isinstance(plan, Decision) else None


def _create_folder(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    plan = _memo(context, _key("create_folder", args), lambda: _create_folder_plan(args, context))
    if isinstance(plan, Decision):
        return ToolOutcome("failed", plan.reason or plan.question)
    parent, name = plan.paths[0], plan.destination
    try:
        entry = files.make_folder(parent, name)
    except (ScopeError, FileError, OSError) as exc:
        return ToolOutcome("failed", _why(exc, f"Windows did not create the folder {name}"))
    where = place_phrase(files.scope, parent)
    context.file_last = [entry.path]
    undo = UndoRecord(f"creating the folder {name}", _undo_run([_remove_step(files, entry.path)]))
    return ToolOutcome("ok", f"Created the folder {name} {where}.", done=f"created the folder {name} {where}",
                       undo=undo)


def _remove_step(files, path):
    def step() -> str:
        files.remove_new(path)
        return f"moved {ntpath.basename(path)} to the Recycle Bin"
    return step


def _why(exc: Exception, fallback: str) -> str:
    if isinstance(exc, (ScopeError, FileError)):
        return str(exc)
    if isinstance(exc, PermissionError):
        return f"{fallback}: Windows says it is in use or not allowed."
    if isinstance(exc, FileNotFoundError):
        return f"{fallback}: it is not there any more."
    return f"{fallback}."


create_folder = Tool(
    name="create_folder", group="files", tier=SAFE,
    description="Create a new folder, e.g. 'make a folder called Recipes in Music'.",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 200},
        "folder": {"type": "string", "maxLength": 260, "description": "where to create it, e.g. Music"}},
        "required": ["name"]},
    run=_create_folder, check=_create_folder_check,
    describe=lambda args: f"create the folder {args.get('name', '')}".strip())


def _create_file_plan(args: dict, context: ToolContext):
    name = _clean_name(args.get("name"))
    _observe(context, name)
    if not name:
        return clarify("What should I call the new file?")
    if not ntpath.splitext(name)[1]:
        name += ".txt"
    text = args.get("text") or ""
    if text:
        from .input import quoted_in, vague_payload
        if vague_payload(text) and not quoted_in(text, context.request, context.earlier):
            return clarify(f"What should {name} say?")
    parent = _parent_for_new(args, context, name)
    if isinstance(parent, Decision):
        return parent
    files = _files(context)
    try:
        target = files.scope.check(ntpath.join(parent, name), exists=False)
    except ScopeError as exc:
        return deny(str(exc))
    if os.path.isdir(target):
        return deny(f"There is already a folder called {name} {place_phrase(files.scope, parent)}.")
    return Resolved([parent], replace=os.path.lexists(target), destination=name)


def _create_file_check(args: dict, context: ToolContext):
    if _files(context) is None:
        return None
    plan = _memo(context, _key("create_file", args), lambda: _create_file_plan(args, context))
    if isinstance(plan, Decision):
        return plan
    if plan.replace:
        where = place_phrase(_files(context).scope, plan.paths[0])
        return ask(f"{plan.destination} already exists {where}. Replace it? The old one goes to the Recycle Bin. "
                   "Yes or no.")
    return None


def _create_file(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    plan = _memo(context, _key("create_file", args), lambda: _create_file_plan(args, context))
    if isinstance(plan, Decision):
        return ToolOutcome("failed", plan.reason or plan.question)
    parent, name = plan.paths[0], plan.destination
    try:
        entry, replaced = files.make_file(parent, name, args.get("text") or "", replace=plan.replace)
    except (ScopeError, FileError, OSError) as exc:
        return ToolOutcome("failed", _why(exc, f"Windows did not create {name}"))
    where = place_phrase(files.scope, parent)
    context.file_last = [entry.path]
    steps = [_restore_step(files, item) for item in replaced] + [_remove_step(files, entry.path)]
    undo = UndoRecord(f"creating {name}", _undo_run(steps))
    replaced_note = " The old one is in the Recycle Bin." if replaced else ""
    return ToolOutcome("ok", f"Created {name} {where}{' with the text' if args.get('text') else ''}.{replaced_note}",
                       done=f"created {name} {where}", undo=undo)


create_file = Tool(
    name="create_file", group="files", tier=SAFE,
    description="Create a new file (empty, or with the given text), e.g. 'create a file called packing.txt in Pictures'.",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 200, "description": "file name; .txt if none"},
        "folder": {"type": "string", "maxLength": 260, "description": "where to create it, e.g. Pictures"},
        "text": {"type": "string", "maxLength": 4000, "description": "the text to put in it, exactly as the user said"}},
        "required": ["name"]},
    run=_create_file, check=_create_file_check, private_args=("text",),
    describe=lambda args: f"create {args.get('name', 'the file')}")


def _rename_plan(args: dict, context: ToolContext):
    new_name = _clean_name(args.get("new_name"))
    _observe(context, new_name)
    if not new_name:
        return clarify("What should the new name be?")
    if re.search(r"[\\/]", new_name):
        return deny("A new name cannot contain a folder; to put it somewhere else, ask me to move it.")
    found = resolve_items(args, context, "rename", many=False)
    if isinstance(found, Decision):
        return found
    files = _files(context)
    path = found[0]
    if files.scope.is_place(path):
        return deny(f"{files.scope.where(path)} is one of your main folders; I leave its name alone.")
    final = new_name if ntpath.splitext(new_name)[1] or os.path.isdir(path) else new_name + ntpath.splitext(path)[1]
    try:
        target = files.scope.check(ntpath.join(ntpath.dirname(path), final), exists=False)
    except ScopeError as exc:
        return deny(str(exc))
    if ntpath.basename(path) == final:
        return deny(f"It is already called {final}.")
    same = ntpath.normcase(target) == ntpath.normcase(path)
    if os.path.isdir(target) and not same:
        return deny(f"There is already a folder called {final} there.")
    return Resolved([path], replace=os.path.lexists(target) and not same, destination=final)


def _rename_check(args: dict, context: ToolContext):
    if _files(context) is None:
        return None
    plan = _memo(context, _key("rename_file", args), lambda: _rename_plan(args, context))
    if isinstance(plan, Decision):
        return plan
    if plan.replace:
        where = place_phrase(_files(context).scope, ntpath.dirname(plan.paths[0]))
        return ask(f"{plan.destination} already exists {where}. Replace it with {ntpath.basename(plan.paths[0])}? "
                   "The old one goes to the Recycle Bin. Yes or no.")
    return None


def _rename(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    plan = _memo(context, _key("rename_file", args), lambda: _rename_plan(args, context))
    if isinstance(plan, Decision):
        return ToolOutcome("failed", plan.reason or plan.question)
    path, old = plan.paths[0], ntpath.basename(plan.paths[0])
    try:
        entry, replaced = files.rename(path, plan.destination, replace=plan.replace)
    except (ScopeError, FileError, OSError) as exc:
        return ToolOutcome("failed", _why(exc, f"Windows did not rename {old}"))
    context.file_last = [entry.path]

    def back() -> str:
        files.rename(entry.path, old)
        return f"renamed {entry.name} back to {old}"
    undo = UndoRecord(f"renaming {old} to {entry.name}",
                      _undo_run([_restore_step(files, item) for item in replaced] + [back]))
    note = " The old one is in the Recycle Bin." if replaced else ""
    return ToolOutcome("ok", f"Renamed {old} to {entry.name} {place_phrase(files.scope, ntpath.dirname(entry.path))}."
                       + note, done=f"renamed {old} to {entry.name}", undo=undo)


rename_file = Tool(
    name="rename_file", group="files", tier=SAFE,
    description="Rename a file or folder, e.g. 'rename lease to old lease' (the extension stays unless given).",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "maxLength": 200, "description": "the item as said, or 'this file'"},
        "new_name": {"type": "string", "minLength": 1, "maxLength": 200},
        "folder": {"type": "string", "maxLength": 260, "description": "where it is, if said"}},
        "required": ["new_name"]},
    run=_rename, check=_rename_check,
    describe=lambda args: f"rename {args.get('name') or 'it'} to {args.get('new_name', '')}")


def _transfer_plan(tool: str, verb: str, args: dict, context: ToolContext):
    files = _files(context)
    if not args.get("to"):
        return clarify(f"Where should I {verb} it?")
    if _BIN.search(str(args.get("to"))):
        return deny("To put something in the Recycle Bin, ask me to delete it.")
    found = resolve_items(args, context, verb, many=True)
    if isinstance(found, Decision):
        return found
    if len(found) > MAX_ITEMS:
        return deny(f"That is {len(found)} items, too many at once. Try a smaller group.")
    destination = resolve_folder(args["to"], context)
    if isinstance(destination, Decision):
        return destination
    replace = []
    for path in found:
        target = ntpath.join(destination, ntpath.basename(path))
        if ntpath.normcase(target) != ntpath.normcase(path) and os.path.lexists(target):
            replace.append(ntpath.basename(path))
    return Resolved(found, replace=bool(replace), destination=destination), replace


def _transfer_check(tool: str, verb: str):
    def check(args: dict, context: ToolContext):
        if _files(context) is None:
            return None
        plan = _memo(context, _key(tool, args), lambda: _transfer_plan(tool, verb, args, context))
        if isinstance(plan, Decision):
            return plan
        plan, replaced = plan
        scope = _files(context).scope
        where = place_phrase(scope, plan.destination, "to")
        what = _describe_items(scope, plan.paths)
        if replaced:
            names = _join(replaced[:3] + ([f"{len(replaced) - 3} more"] if len(replaced) > 3 else []))
            return ask(f"{verb.capitalize()} {what} {where}? That replaces {names} there; the old "
                       f"{'one goes' if len(replaced) == 1 else 'ones go'} to the Recycle Bin. Yes or no.",
                       detail="\n".join(plan.paths))
        if len(plan.paths) > ASK_OVER:
            return ask(f"{verb.capitalize()} {what} {where}? Yes or no.", detail="\n".join(plan.paths))
        return None
    return check


def _transfer(tool: str, verb: str, past: str):
    def run(args: dict, context: ToolContext) -> ToolOutcome:
        files = _files(context)
        if files is None:
            return ToolOutcome("failed", NOT_AVAILABLE)
        plan = _memo(context, _key(tool, args), lambda: _transfer_plan(tool, verb, args, context))
        if isinstance(plan, Decision):
            return ToolOutcome("failed", plan.reason or plan.question)
        plan, _replaced = plan
        done, steps, problem = [], [], ""
        for path in plan.paths:
            try:
                if verb == "move":
                    entry, replaced = files.move(path, plan.destination, replace=plan.replace)
                    back = _move_back_step(files, entry.path, ntpath.dirname(path))
                else:
                    entry, replaced = files.copy(path, plan.destination, replace=plan.replace)
                    back = _remove_step(files, entry.path)
                # Undo runs these newest first: the new item leaves, then the replaced one returns.
                steps += [_restore_step(files, item) for item in replaced] + [back]
                done.append(entry.path)
            except (ScopeError, FileError, OSError) as exc:
                problem = _why(exc, f"Windows did not {verb} {ntpath.basename(path)}")
                break
        scope = files.scope
        where = place_phrase(scope, plan.destination, "to")
        context.file_last = list(done)
        if not done:
            return ToolOutcome("failed", problem)
        names = _describe_items(scope, plan.paths[:len(done)])
        undo = UndoRecord(f"the {verb} of {names}", _undo_run(steps))
        if problem:
            return ToolOutcome("failed", f"{past.capitalize()} {names} {where}, then stopped: {problem}",
                               done=f"{past} {names} {where}", undo=undo, data={"partial_effect": True})
        return ToolOutcome("ok", f"{past.capitalize()} {names} {where}.", done=f"{past} {names} {where}", undo=undo)
    return run


def _move_back_step(files, path: str, folder: str):
    def step() -> str:
        files.move(path, folder)
        return f"moved {ntpath.basename(path)} back {place_phrase(files.scope, folder, 'to')}"
    return step


_TRANSFER_PARAMETERS = {"type": "object", "properties": {
    "name": {"type": "string", "maxLength": 200, "description": "the item as said, 'this file' or 'these files'"},
    "to": {"type": "string", "minLength": 1, "maxLength": 260, "description": "destination folder, e.g. Pictures"},
    "folder": {"type": "string", "maxLength": 260, "description": "where the item is now, if said"},
    "kind": {"type": "string", "enum": list(KINDS)},
    "when": {"type": "string", "enum": list(WHEN)},
    "all": {"type": "boolean", "description": "true: every match (e.g. every video in Pictures)"}},
    "required": ["to"]}

move_file = Tool(
    name="move_file", group="files", tier=SAFE,
    description="Move files or folders to another folder, e.g. 'move the lease to Pictures'.",
    parameters=_TRANSFER_PARAMETERS, run=_transfer("move_file", "move", "moved"),
    check=_transfer_check("move_file", "move"),
    describe=lambda args: f"move {args.get('name') or 'them'} to {args.get('to', '')}")

copy_file = Tool(
    name="copy_file", group="files", tier=SAFE,
    description="Copy files or folders to another folder, e.g. 'copy this week's videos to D:\\Archive'.",
    parameters=_TRANSFER_PARAMETERS, run=_transfer("copy_file", "copy", "copied"),
    check=_transfer_check("copy_file", "copy"),
    describe=lambda args: f"copy {args.get('name') or 'them'} to {args.get('to', '')}")


def _delete_plan(args: dict, context: ToolContext):
    found = resolve_items(args, context, "delete", many=True)
    if isinstance(found, Decision):
        return found
    if len(found) > MAX_ITEMS:
        return deny(f"That is {len(found)} items, too many to delete at once. Try a smaller group.")
    scope = _files(context).scope
    for path in found:
        if scope.is_place(path):
            return deny(f"{scope.where(path)} is one of your main folders; I won't delete it.")
    return found


def _delete_check(args: dict, context: ToolContext):
    if _files(context) is None:
        return deny(NOT_AVAILABLE)
    found = _memo(context, _key("delete_file", args), lambda: _delete_plan(args, context))
    if isinstance(found, Decision):
        return found
    what = _describe_items(_files(context).scope, found)
    # Two steps: the item(s) and count, then the explicit "yes, delete it" (policy.ask_twice's flow).
    return Decision(CONFIRM, question=f"Delete {what}? Yes or no.", detail="\n".join(found), verb="delete",
                    second=f"This moves {what} to the Recycle Bin. Say 'yes, delete it' to confirm.")


def _delete(args: dict, context: ToolContext) -> ToolOutcome:
    files = _files(context)
    if files is None:
        return ToolOutcome("failed", NOT_AVAILABLE)
    found = _memo(context, _key("delete_file", args), lambda: _delete_plan(args, context))
    if isinstance(found, Decision):
        return ToolOutcome("failed", found.reason or found.question)
    what = _describe_items(files.scope, found)
    try:
        items = files.recycle(found)
    except (ScopeError, FileError, OSError) as exc:
        left = [path for path in found if not os.path.lexists(path)]
        return ToolOutcome("failed", _why(exc, "Windows did not move it to the Recycle Bin"),
                           data={"partial_effect": bool(left)})
    context.file_last = []
    undo = UndoRecord(f"deleting {what}", _undo_run([_restore_step(files, item) for item in items]))
    return ToolOutcome("ok", f"Moved {what} to the Recycle Bin. 'Undo that' puts it back.",
                       done=f"moved {what} to the Recycle Bin", undo=undo)


delete_file = Tool(
    name="delete_file", group="files", tier=DESTRUCTIVE,
    description=("Delete files or folders by moving them to the Recycle Bin (never permanently; Noria asks twice). "
                 "E.g. 'delete the old lease', 'delete every video in Pictures'."),
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "maxLength": 200, "description": "the item as said, 'this file' or 'these files'"},
        "folder": {"type": "string", "maxLength": 260, "description": "where it is, if said"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "when": {"type": "string", "enum": list(WHEN)},
        "all": {"type": "boolean", "description": "true: every match (e.g. every video in Pictures)"}}},
    run=_delete, check=_delete_check,
    describe=lambda args: f"delete {args.get('name') or 'them'}")


FILE_TOOLS = (find_files, list_folder, open_file, open_folder, create_folder, create_file, rename_file, move_file,
              copy_file, delete_file)


# "delete these files", "open this file", "move these files to Documents", "rename this file to taxes":
# File Explorer's selection, run by the host (benchmark: the model asked which files instead).
_SELECTION_ROUTE = re.compile(
    r"^\W*(?:(?:hey\s+)?noria\W+)?(?:please\s+)?(?P<verb>delete|remove|trash|open|move|copy|rename)\s+(?:the\s+)?"
    r"(?:this|these|selected)\s+(?:files?|folders?|items?|pdfs?|photos?|pictures?|documents?)"
    r"(?:\s+(?:to|into)\s+(?P<to>.+?))?\W*$", re.I)


def selection_route(text: str) -> tuple[str, dict] | None:
    """(tool, args) for a command on File Explorer's selection whose words say everything, else None."""
    match = _SELECTION_ROUTE.match(" ".join(text.replace("\u2019", "'").split()))
    if match is None:
        return None
    verb, to = match.group("verb").casefold(), (match.group("to") or "").strip(" .\"'")
    name = {"open": "this file"}.get(verb, "these files")
    if verb in {"delete", "remove", "trash"}:
        return "delete_file", {"name": name}
    if verb == "open" and not to:
        return "open_file", {"name": name}
    if verb in {"move", "copy"} and to:
        return f"{verb}_file", {"name": name, "to": to}
    if verb == "rename" and to:
        return "rename_file", {"name": "this file", "new_name": to}
    return None


# "receipt.pdf downloads -> documents": a move said with an arrow (benchmark: the model opened the file).
_ARROW_PLACE = r"(?:desktop|documents|downloads|pictures|music|videos|[a-z]:[\\/][^,>]*)"
_ARROW_ROUTE = re.compile(rf"^\W*(?:move\s+)?(?P<name>[\w .()&'-]{{1,80}}?)\s+(?:from\s+|in\s+)?(?P<folder>{_ARROW_PLACE})\s*"
                          rf"(?:->|=>|→)\s*(?P<to>{_ARROW_PLACE})\W*$", re.I)


def arrow_route(text: str) -> tuple[str, dict] | None:
    """move_file arguments for "<name> <place> -> <place>", else None; the policy still asks before replacing."""
    match = _ARROW_ROUTE.match(" ".join(text.split()))
    return None if match is None else ("move_file", {key: match.group(key).strip() for key in ("name", "folder", "to")})


# "open Archive in Documents\NoriaSmokeTest", "open notes.txt in D:\Projects": the item inside that folder, never the
# folder itself as well (live: the parent opened, then the item).
_OPEN_IN = re.compile(r"^\W*(?:please\s+)?open\s+(?:the\s+)?(?P<name>[\w .()&'-]{1,80}?)(?:\s+folder)?\s+(?:in|inside|from)\s+"
                      r"(?:the\s+|my\s+)?(?P<within>(?:[a-z]:[\\/]|(?:documents|desktop|downloads|pictures|music|videos)"
                      r"[\\/])[^,]*?)\s*[.!]*$", re.I)


def open_in_route(text: str) -> tuple[str, dict] | None:
    match = _OPEN_IN.match(" ".join(text.replace("\u2019", "'").split()))
    if match is None:
        return None
    name, within = match.group("name").strip(), match.group("within").strip()
    if re.search(r"\.[a-z0-9]{1,5}$", name, re.I):
        return "open_file", {"name": name, "folder": within}
    return "open_folder", {"folder": f"{name} in {within}"}


# "open Downloads folder", "open my documents", "show me the pictures folder": one of the user's places, opened by
# the host without a model round (live: 10.5 s, most of it the first model request).
_OPEN_PLACE = re.compile(r"^\W*(?:please\s+)?(?:open|show(?:\s+me)?)\s+(?:up\s+)?(?:my\s+|the\s+)?(?:(?P<named>downloads|documents)"
                         r"(?:\s+folder)?|(?P<other>desktop|pictures|music|videos|downloads|documents)\s+folder)\W*$", re.I)


def open_place_route(text: str) -> tuple[str, dict] | None:
    match = _OPEN_PLACE.match(" ".join(text.replace("\u2019", "'").split()))
    if match is None:
        return None
    return "open_folder", {"folder": (match.group("named") or match.group("other")).capitalize()}
