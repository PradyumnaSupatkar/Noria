"""Manual live smoke test of UI control (ability 1a) on this PC: Settings and Notepad (Windows 11).

NOT part of the offline suite. It uses the real Windows desktop adapter and the real UI
Automation worker. Every step goes through the same Python policy as the engine, and only steps
the policy would run without asking are run, so nothing is sent, deleted, installed or signed in
to. Nothing is typed into a document and nothing is saved; File > New tab adds an empty tab.

Settings: open it, minimise it, search "bluetooth" in it (it must be restored first), select
Bluetooth & devices, scroll it. Notepad: open it, put it behind Settings, press Ctrl+F (it must
come to the front first), put a word in the Find box, File > New tab, refuse Win+R.

  python tools/smoke_ui.py            # asks before starting
  python tools/smoke_ui.py --yes      # no question (still only safe steps)
"""

import argparse
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from noria.agent.context import ToolContext  # noqa: E402
from noria.agent.policy import Policy, RUN  # noqa: E402
from noria.tools import build_registry  # noqa: E402
from noria.tools.app_index import AppIndex  # noqa: E402
from noria.tools.windows import find_windows  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="start without asking")
    args = parser.parse_args(argv)
    if not args.yes:
        answer = input("This opens Settings and Notepad on this PC, minimises and restores them, and clicks "
                       "menus and settings pages in them. Continue? [y/N] ")
        if answer.strip().casefold() not in {"y", "yes"}:
            print("Nothing was done.")
            return 1
    from noria.tools.win32 import Win32Desktop
    desktop = Win32Desktop()
    context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries), policy=Policy())
    registry, policy = build_registry(lookup=False, memory=False), Policy()
    results = []

    def window(name):
        found = [w for w in find_windows(desktop, name) if not desktop.is_terminal(w)]
        return found[0] if found else None

    def check(label, passed, detail=""):
        results.append(passed)
        print(f"[{'PASS' if passed else 'FAIL'}] {label}{': ' + detail if detail else ''}", flush=True)

    def step(label, tool, arguments, *, expect=("ok", "unverified"), request=None):
        context.begin_request(request or label)
        definition = registry.get(tool)
        arguments = {**arguments, **({"request": "asked"} if "request" in definition.parameters["properties"] else {})}
        decision = policy.decide(definition, arguments, context)
        if decision.action != RUN:
            status, message = "skipped", f"policy: {decision.action} {decision.reason or decision.question}"
        else:
            outcome = definition.run(arguments, context)
            status, message = outcome.status, outcome.message
        check(label, status in expect, f"{status} - {message}")
        time.sleep(.8)
        return status, message

    def in_front(name):
        current, front = window(name), desktop.foreground()
        return current is not None and front is not None and front.handle == current.handle and not current.minimized

    print("Settings")
    step("open Settings (home)", "open_settings", {})
    time.sleep(2.5)
    step("minimise Settings", "window_action", {"action": "minimise", "window": "Settings"})
    check("Settings is minimised", bool(window("Settings")) and window("Settings").minimized)
    step("search bluetooth in Settings", "set_field", {"field": "Search", "text": "bluetooth", "window": "Settings"},
         request="search bluetooth in settings")
    check("Settings was restored and is in front", in_front("Settings"))
    _status, message = step("read Settings (search results)", "read_window", {"window": "Settings"}, expect=("ok",))
    context.begin_request("results")
    names = [row["name"] for row in context.ui_reads[window("Settings").handle].rows if row["name"]]
    check("search results are shown", any("bluetooth" in name.casefold() for name in names),
          ", ".join(n for n in names if "bluetooth" in n.casefold())[:120])
    step("close the search results (Escape)", "press_shortcut", {"keys": "escape", "window": "Settings"})
    step("select Bluetooth & devices", "click", {"control": "Bluetooth & devices", "window": "Settings"},
         expect=("ok",))
    time.sleep(1.5)  # The page loads.
    step("scroll Settings down", "scroll", {"direction": "down", "window": "Settings"}, expect=("ok",))
    step("scroll Settings back up", "scroll", {"direction": "up", "window": "Settings"}, expect=("ok",))

    print("Notepad")
    step("open Notepad", "launch_app", {"app": "Notepad"})
    time.sleep(1.5)
    step("put Notepad behind Settings", "window_action", {"action": "focus", "window": "Settings"})
    check("Notepad is behind", not in_front("Notepad"))
    step("press Ctrl+F in Notepad", "press_shortcut", {"keys": "ctrl+f", "window": "Notepad"},
         request="press ctrl f in notepad")
    check("Notepad came to the front first", in_front("Notepad"))
    step("put a word in the Find box", "set_field", {"field": "Find", "text": "noria smoke test", "window": "Notepad"},
         expect=("ok",))
    step("close Find (Escape)", "press_shortcut", {"keys": "escape", "window": "Notepad"})
    step("open the File menu", "click", {"control": "File", "window": "Notepad"}, expect=("ok",),
         request="click file and click new tab in notepad")
    tabs_before = sum(1 for row in context.ui_reads[window("Notepad").handle].rows if row["role"] == "TabItem")
    step("click New tab in the open menu", "click", {"control": "New tab", "window": "Notepad"}, expect=("ok",),
         request="click file and click new tab in notepad")
    context.begin_request("tabs")
    step("read Notepad", "read_window", {"window": "Notepad"}, expect=("ok",))
    tabs_after = sum(1 for row in context.ui_reads[window("Notepad").handle].rows if row["role"] == "TabItem")
    check("a new tab was added", tabs_after == tabs_before + 1, f"{tabs_before} -> {tabs_after} tabs")
    step("refuse Win+R", "press_shortcut", {"keys": "win+r", "window": "Notepad"}, expect=("skipped",))

    passed = sum(results)
    print(f"\n{passed} of {len(results)} checks passed. The new Notepad tab is empty; close it and Settings when "
          "you are done.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
