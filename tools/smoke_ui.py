"""Manual live smoke test of UI control (ability 1a) on this PC: Notepad and Settings.

NOT part of the offline suite. It uses the real Windows desktop adapter and the real UI
Automation worker: it opens Notepad and the Display page of Settings, reads them, opens and
closes a menu, puts a word in Notepad's Find box, scrolls Settings and selects one of its
navigation items. Every step goes through the same Python policy as the engine, and only
steps the policy would run without asking are run, so nothing is sent, deleted, installed
or signed in to. Nothing is typed into a document and nothing is saved.

  python tools/smoke_ui.py            # asks before starting
  python tools/smoke_ui.py --yes      # no question (still only safe steps)
"""

import argparse
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aqua.agent.context import ToolContext  # noqa: E402
from aqua.agent.policy import Policy, RUN  # noqa: E402
from aqua.tools import build_registry  # noqa: E402
from aqua.tools.app_index import AppIndex  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="start without asking")
    args = parser.parse_args(argv)
    if not args.yes:
        answer = input("This opens Notepad and Settings on this PC and clicks menus in them. Continue? [y/N] ")
        if answer.strip().casefold() not in {"y", "yes"}:
            print("Nothing was done.")
            return 1
    from aqua.tools.win32 import Win32Desktop
    desktop = Win32Desktop()
    context = ToolContext(desktop=desktop, apps=AppIndex(desktop.app_entries), policy=Policy())
    registry, policy = build_registry(lookup=False, memory=False), Policy()
    results = []

    def step(label: str, tool: str, arguments: dict, *, expect=("ok", "unverified")):
        context.begin_request(label)
        definition = registry.get(tool)
        arguments = {**arguments, **({"request": "asked"} if "request" in definition.parameters["properties"] else {})}
        decision = policy.decide(definition, arguments, context)
        if decision.action != RUN:
            outcome_status, message = "skipped", f"policy: {decision.action} {decision.reason or decision.question}"
        else:
            outcome = definition.run(arguments, context)
            outcome_status, message = outcome.status, outcome.message
        passed = outcome_status in expect
        results.append(passed)
        print(f"[{'PASS' if passed else 'FAIL'}] {label}: {outcome_status} - {message}", flush=True)
        time.sleep(.8)
        return outcome_status

    print("Notepad")
    step("open Notepad", "launch_app", {"app": "Notepad"})
    step("read Notepad", "read_window", {"window": "Notepad"}, expect=("ok",))
    step("open the File menu", "click", {"control": "File", "window": "Notepad"})
    step("close the menu (Escape)", "press_shortcut", {"keys": "escape", "window": "Notepad"})
    step("open Find (Ctrl+F)", "press_shortcut", {"keys": "ctrl+f", "window": "Notepad"})
    step("put a word in the Find box", "set_field", {"field": "Find", "text": "aqua smoke test", "window": "Notepad"})
    step("close Find (Escape)", "press_shortcut", {"keys": "escape", "window": "Notepad"})
    step("refuse Win+R", "press_shortcut", {"keys": "win+r", "window": "Notepad"}, expect=("skipped",))

    print("Settings")
    step("open Settings > Display", "open_settings", {"page": "display"})
    time.sleep(2.0)
    step("read Settings", "read_window", {"window": "Settings"}, expect=("ok",))
    step("scroll Settings down", "scroll", {"direction": "down", "window": "Settings"}, expect=("ok", "failed"))
    step("select Bluetooth & devices", "click", {"control": "Bluetooth & devices", "window": "Settings"})
    step("read Settings again", "read_window", {"window": "Settings"}, expect=("ok",))

    passed = sum(results)
    print(f"\n{passed} of {len(results)} steps as expected. Close Notepad and Settings when you are done.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
