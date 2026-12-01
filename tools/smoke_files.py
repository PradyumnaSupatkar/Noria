"""Manual live smoke test of file actions (ability 1b) on this PC, only inside Documents\\NoriaSmokeTest.

NOT part of the offline suite. It uses the real file backend (the user's scope, the real Recycle Bin
and File Explorer) and the real engine with its policy and two-step confirmation; a scripted stand-in
for the model chooses each tool call, so no model is needed. Nothing outside Documents\\NoriaSmokeTest is
created, renamed, moved or deleted. The delete goes to the Recycle Bin and "undo that" restores it.

Steps: create a folder and a file, rename the file, move it into the folder, find it by a misspelled
name, delete it (Recycle Bin, both confirmations), undo the delete; also checks that a bare "yes" at
step two cancels, that a path outside the scope and Empty Recycle Bin are refused, and that File
Explorer can show the folder.

  python tools/smoke_files.py            # asks before starting
  python tools/smoke_files.py --yes      # no question
"""

import argparse
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from noria.agent.context import ToolContext  # noqa: E402
from noria.agent.loop import AgentEngine  # noqa: E402
from noria.agent.policy import Policy  # noqa: E402
from noria.brain.conversation import Conversation  # noqa: E402
from noria.brain.ollama import ChatEvent, GenerationSettings  # noqa: E402
from noria.files.disk import Files  # noqa: E402
from noria.files.scope import FileScope  # noqa: E402
from noria.files.shell import WindowsShell  # noqa: E402
from noria.tools import build_registry  # noqa: E402
from noria.tools.app_index import AppIndex  # noqa: E402

BASE = "NoriaSmokeTest"


class Script:
    """The model's place: each request gets the next scripted tool call, then a short reply."""

    def __init__(self) -> None:
        self.rounds: list = []

    def stream_chat(self, messages, *, model, settings, tools=None):
        item = self.rounds.pop(0) if self.rounds else "Done."
        if isinstance(item, str):
            return iter([ChatEvent(item), ChatEvent(done=True)])
        return iter([ChatEvent(done=True, tool_calls=(item,))])


def call(tool, /, **arguments):
    return {"function": {"name": tool, "arguments": {"request": "asked", **arguments}}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="start without asking")
    args = parser.parse_args(argv)
    scope = FileScope.for_user()
    documents = scope.place("Documents")
    base = Path(documents.path) / BASE
    if not args.yes:
        answer = input(f"This creates, renames, moves and deletes (to the Recycle Bin) test files only inside {base}. "
                       "Continue? [y/N] ")
        if answer.strip().casefold() not in {"y", "yes"}:
            print("Nothing was done.")
            return 1
    base.mkdir(exist_ok=True)
    from noria.tools.win32 import Win32Desktop
    desktop = Win32Desktop()
    script = Script()
    context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries), policy=Policy())
    context.files = Files(scope, WindowsShell())
    engine = AgentEngine(script, model="scripted", settings=GenerationSettings(),
                         registry=build_registry(lookup=False, memory=False), context=context,
                         conversation=Conversation())
    stamp = time.strftime("%H%M%S")
    note, renamed, folder = f"smoke note {stamp}.txt", f"smoke renamed {stamp}.txt", f"Archive {stamp}"
    results = []

    def check(label, passed, detail=""):
        results.append(passed)
        print(f"[{'PASS' if passed else 'FAIL'}] {label}{': ' + detail if detail else ''}", flush=True)

    def say(text, *rounds):
        script.rounds = list(rounds)
        result = engine.respond(text)
        print(f"    you: {text}\n    noria: {result.text}", flush=True)
        return result

    where = f"Documents\\{BASE}"
    say(f"make a folder called {folder} in {where}", call("create_folder", name=folder, folder=where), "Done.")
    check("create a folder", (base / folder).is_dir())
    say(f"create a file called {note} in {where} that says hello from noria",
        call("create_file", name=note, folder=where, text="hello from noria"), "Done.")
    check("create a file with text", (base / note).is_file()
          and (base / note).read_text(encoding="utf-8") == "hello from noria")
    say(f"rename {note} to {renamed}", call("rename_file", name=note, folder=where, new_name=renamed), "Done.")
    check("rename it", (base / renamed).is_file() and not (base / note).exists())
    say(f"move {renamed} into the {folder} folder", call("move_file", name=renamed, folder=where,
                                                         to=f"{where}\\{folder}"), "Done.")
    moved = base / folder / renamed
    check("move it into the folder", moved.is_file() and not (base / renamed).exists())
    typo = renamed.replace("renamed", "renamd").removesuffix(".txt")
    result = say(f"find {typo}", call("find_files", name=typo, folder=where), "Found it.")
    found = [op for op in result.task.operations if op.tool == "find_files"]
    check("find it by a misspelled name", bool(found) and found[0].status == "ok"
          and renamed in str(found[0].message) + str(context.file_last))

    # Delete: step one names it, a bare yes at step two cancels.
    result = say(f"delete {renamed}", call("delete_file", name=renamed, folder=f"{where}\\{folder}"))
    check("delete asks first, naming the file", result.outcome == "confirm" and renamed in result.text, result.text)
    result = say("yes")
    check("step two asks for 'yes, delete it'", "yes, delete it" in result.text, result.text)
    result = say("yes")
    check("a bare yes at step two cancels", moved.is_file() and "Cancelled" in result.text, result.text)
    # Again, with both confirmations.
    say(f"delete {renamed}", call("delete_file", name=renamed, folder=f"{where}\\{folder}"))
    say("yes")
    result = say("yes, delete it", "Moved it to the Recycle Bin.")
    check("deleted to the Recycle Bin after both confirmations", not moved.exists()
          and any(op.status == "ok" for op in result.task.operations if op.tool == "delete_file"), result.text)
    # The shell found the item again among the Recycle Bin's own files; undo restores exactly that one.
    record = context.undo.peek()
    check("it is in the Recycle Bin, ready for undo", record is not None and renamed in record.description,
          record.description if record else "no undo record")
    result = say("undo that", call("undo_last"), "Put it back.")
    check("undo puts it back from the Recycle Bin", moved.is_file()
          and moved.read_text(encoding="utf-8") == "hello from noria", result.text)

    # Refusals.
    result = say("open C:\\Windows\\win.ini", call("open_file", name="C:\\Windows\\win.ini"), "Okay.")
    check("a Windows file is refused", any(op.status == "denied" for op in result.task.operations), result.text)
    result = say("empty the recycle bin", call("delete_file", name="Recycle Bin"), "Okay.")
    check("Empty Recycle Bin is refused", "never empty the Recycle Bin" in result.text, result.text)

    # File Explorer shows the file selected (brought to the front); "this file" then means that selection.
    result = say(f"show me where {renamed} is", call("open_folder", name=renamed, folder=f"{where}\\{folder}"),
                 "There it is.")
    check("File Explorer shows the file selected", any(op.status == "ok" for op in result.task.operations
                                                       if op.tool == "open_folder"), result.text)
    time.sleep(1.5)  # Explorer selects the item a moment after its window appears.
    result = say("delete this file", call("delete_file", name="this file"))
    check("'this file' is File Explorer's selection", result.outcome == "confirm" and renamed in result.text,
          result.text)
    result = say("no")
    check("no keeps it", moved.is_file() and engine.pending is None, result.text)

    passed = sum(results)
    print(f"\n{passed} of {len(results)} checks passed. Test files are in {base}; close the File Explorer window "
          "and delete that folder when you are done.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
