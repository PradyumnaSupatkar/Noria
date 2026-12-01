"""Manual live smoke test of ability 1c on this PC: desktop apps, a harmless website, and the line-62 edit.

NOT part of the offline suite. Real Windows desktop, real UI Automation, the real engine with its policy (no
model: these requests are host-routed, and the web steps go through the policy directly).

- VS Code: a temporary project in Documents\\NoriaSmokeTest\\demo1c (main.c, 70 lines). "open VS Code, open
  <folder>, open main.c, add a semicolon at the end of line 62" -> checked on disk; the same request again
  changes nothing; "in vs code open the command palette" (then Escape). The project's VS Code window is closed
  at the end (the file is saved).
- Claude desktop: "start a new chat in claude".
- Spotify: "open spotify and search lofi" -> said honestly when it is not installed.
- Web: Brave with a throwaway profile (in the system temp folder) and the unpacked extension, on a private
  bridge pipe (NORIA_BRIDGE_CHANNEL), so the user's own browsers are never touched: example.com is read, a
  link the words name is clicked, a link they don't name is refused.

Run it from a terminal that is not inside VS Code (VS Code windows count as Noria's own window otherwise).

  python tools/smoke_apps_web.py --yes
"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

CHANNEL = "smoke1c"
os.environ["NORIA_BRIDGE_CHANNEL"] = CHANNEL  # Before the bridge is imported: only this test's Brave uses it.

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from noria.agent.context import ToolContext  # noqa: E402
from noria.agent.loop import AgentEngine  # noqa: E402
from noria.agent.policy import RUN, Policy  # noqa: E402
from noria.brain.conversation import Conversation  # noqa: E402
from noria.brain.ollama import ChatEvent, GenerationSettings  # noqa: E402
from noria.files.disk import Files  # noqa: E402
from noria.files.scope import FileScope  # noqa: E402
from noria.files.shell import WindowsShell  # noqa: E402
from noria.tools import build_registry  # noqa: E402
from noria.tools.app_index import AppIndex  # noqa: E402

BRAVE = r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"


class NoModel:
    """These requests are host-routed; if one ever reached the model, it would only get this answer."""

    def stream_chat(self, *_args, **_kwargs):
        return iter([ChatEvent("(the model was not used)"), ChatEvent(done=True)])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="start without asking")
    parser.add_argument("--no-web", action="store_true", help="skip the website part")
    args = parser.parse_args(argv)
    scope = FileScope.for_user()
    project = Path(scope.place("Documents").path) / "NoriaSmokeTest" / "demo1c"
    if not args.yes:
        answer = input(f"This opens VS Code on {project}, starts a new chat in Claude, and opens a throwaway Brave "
                       "profile on example.com. Continue? [y/N] ")
        if answer.strip().casefold() not in {"y", "yes"}:
            print("Nothing was done.")
            return 1
    project.mkdir(parents=True, exist_ok=True)
    source = project / "main.c"
    lines = [f"int value_{n} = {n};\n" for n in range(1, 71)]
    lines[61] = "int value_62 = 62\n"  # The one line without its semicolon.
    source.write_text("".join(lines), encoding="utf-8", newline="")

    from noria.tools.win32 import Win32Desktop
    desktop = Win32Desktop()
    context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries), policy=Policy())
    context.files = Files(scope, WindowsShell())
    registry = build_registry(lookup=False, memory=False)
    engine = AgentEngine(NoModel(), model="none", settings=GenerationSettings(), registry=registry, context=context,
                         conversation=Conversation())
    results = []

    def check(label, passed, detail=""):
        results.append(passed)
        print(f"[{'PASS' if passed else 'FAIL'}] {label}{': ' + detail if detail else ''}", flush=True)

    def say(text):
        started = time.time()
        result = engine.respond(text)
        print(f"    you: {text}\n    noria ({time.time() - started:.1f} s): {result.text}", flush=True)
        return result

    print("VS Code: the line-62 edit")
    request = f"open VS Code, open Documents\\NoriaSmokeTest\\demo1c, open main.c, add a semicolon at the end of line 62"
    result = say(request)
    after = source.read_text(encoding="utf-8").splitlines(keepends=True)
    check("line 62 now ends with a semicolon, on disk", after[61] == "int value_62 = 62;\n", repr(after[61]))
    check("no other line changed", after[:61] + after[62:] == lines[:61] + lines[62:])
    check("the reply says only what was checked", "added ; at the end of line 62" in result.text.casefold())
    result = say(request)
    check("again: it already ends with ';', nothing changed", "already ends" in result.text
          and source.read_text(encoding="utf-8").splitlines(keepends=True) == after, result.text)

    print("VS Code: the command palette")
    result = say("in vs code open the command palette")
    operation = result.task.operations[0] if result.task and result.task.operations else None
    check("the command palette opened (documented Ctrl+Shift+P, read back)", operation is not None
          and operation.status == "ok", operation.message if operation else result.text)
    code = next((w for w in desktop.windows() if w.process.casefold() == "code.exe" and "demo1c" in w.title), None)
    if code is not None:
        desktop.press_keys(code.handle, ("escape",))  # Close the palette again.

    print("Claude desktop")
    result = say("start a new chat in claude")
    operation = result.task.operations[0] if result.task and result.task.operations else None
    check("Claude: a new chat, and its prompt box is showing", operation is not None and operation.status == "ok",
          operation.message if operation else result.text)

    print("Spotify")
    result = say("open spotify and search lofi")
    installed = context.apps.find("Spotify").kind == "found"
    operation = result.task.operations[0] if result.task and result.task.operations else None
    if installed:
        check("Spotify: searched lofi", operation is not None and operation.status in {"ok", "unverified"},
              result.text)
    else:
        check("Spotify is not installed and the reply says so (nothing typed anywhere)",
              operation is not None and operation.status != "ok" and "spotify" in result.text.casefold(), result.text)

    if not args.no_web:
        print("A website (throwaway Brave profile, private bridge pipe)")
        web_checks(context, registry, check)

    if code is not None:
        desktop.close_window(code.handle)  # Saved, so VS Code closes without asking.
    passed = sum(results)
    print(f"\n{passed} of {len(results)} checks passed. The test project is {project}.")
    return 0 if passed == len(results) else 1


def web_checks(context, registry, check) -> None:
    from noria.browser.bridge import BrowserBridge
    profile = tempfile.mkdtemp(prefix="noria-smoke-brave-")
    bridge = BrowserBridge().start()
    browser = subprocess.Popen([BRAVE, f"--user-data-dir={profile}", f"--load-extension={ROOT / 'extension'}",
                                "--disable-features=DisableLoadExtensionCommandLineSwitch", "--no-first-run",
                                "--no-default-browser-check", "about:blank"])
    context.browser = bridge
    policy = Policy()

    def step(request, tool, arguments):
        context.begin_request(request)
        definition = registry.get(tool)
        arguments = {**arguments, **({"request": "asked"} if "request" in definition.parameters["properties"] else {})}
        decision = policy.decide(definition, arguments, context)
        if decision.action != RUN:
            return decision.action, decision.reason or decision.question
        outcome = definition.run(arguments, context)
        return outcome.status, outcome.message

    try:
        for _ in range(60):
            if bridge.connected:
                break
            time.sleep(.5)
        check("the extension connected on the private pipe", bool(bridge.connected), str(bridge.connected))
        if not bridge.connected:
            return
        status, message = step("open example.com", "navigate", {"url": "https://example.com"})
        check("navigate to example.com", status == "ok", message)
        status, message = step("read this page", "read_page", {})
        names = [row["name"] for row in (context.page or {}).get("elements", ())]
        check("read the page (links and headings, no field values)", status == "ok" and "Learn more" in names,
              ", ".join(names[:5]))
        status, message = step("read this page", "click_page", {"target": "Learn more"})
        check("a link the user did not name is refused", status == "deny", message)
        status, message = step("click learn more on this page", "click_page", {"target": "Learn more"})
        check("a link the user named is clicked and the new page is reported", status == "ok" and "iana" in message,
              message)
    finally:
        browser.terminate()
        bridge.close()
        time.sleep(1)
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
