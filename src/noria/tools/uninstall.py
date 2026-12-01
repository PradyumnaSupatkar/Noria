"""uninstall_app: open Settings > Installed apps filtered to one app (tier 1). It never uninstalls.

Uninstalling stays the user's own click in Settings. If they ask Noria to click Uninstall, that click
goes through the UI rule for such buttons: Noria asks twice ("yes, uninstall it").
"""

import re

from noria.agent.context import ToolContext
from noria.agent.policy import clarify
from noria.agent.registry import SAFE, Tool, ToolOutcome

INSTALLED_APPS = "ms-settings:appsfeatures"
NEXT_STEP = ("Its Uninstall button is under the three dots (More options) next to it. If you ask me to click "
             "Uninstall, I'll ask you twice first.")


def _name(args: dict) -> str:
    name = " ".join(str(args.get("app") or "").split()).strip(" .\"'")
    return re.sub(r"^(?:the\s+)?(?:app\s+|program\s+)?", "", name, flags=re.I).strip()


def _check(args: dict, _context: ToolContext):
    return None if _name(args) else clarify("Which app should I find in Installed apps?")


def _run(args: dict, context: ToolContext) -> ToolOutcome:
    from .ui import _wait_window, set_field
    app = _name(args)
    try:
        context.desktop.open_settings(INSTALLED_APPS)
    except (OSError, NotImplementedError):
        return ToolOutcome("failed", "Windows did not open Installed apps in Settings.")
    window = _wait_window(context, lambda w: "settings" in w.title.casefold()
                          and w.process.casefold() in {"systemsettings.exe", "applicationframehost.exe"})
    if window is None:
        return ToolOutcome("unverified", f"Asked Windows to open Installed apps in Settings; look for {app} there. "
                           + NEXT_STEP, done="opened Installed apps in Settings")
    _wait_ready(context, window)  # The long app list loads after the page opens (live: the first read timed out).
    args = {"field": "Search", "text": app, "window": "Settings", "request": "asked"}
    filled = set_field.run(args, context)
    if filled.status not in {"ok", "unverified"}:
        context.desktop.sleep(1.5)
        filled = set_field.run(args, context)
    if filled.status not in {"ok", "unverified"}:
        return ToolOutcome("ok", f"Opened Installed apps in Settings, but its search box did not take {app}: "
                           f"{filled.message} Look for {app} in the list. " + NEXT_STEP,
                           done="opened Installed apps in Settings")
    context.desktop.sleep(.8)
    listed = _listed(context, window, app)
    shown = (f" Settings shows {listed}." if listed else
             f" Settings shows no installed app called {app}; it may be listed under another name.")
    return ToolOutcome("ok", f"Opened Installed apps in Settings and searched for {app}.{shown} " + NEXT_STEP,
                       done=f"opened Installed apps in Settings, filtered to {app}",
                       data={"app": app, "listed": bool(listed)})


def _wait_ready(context: ToolContext, window, seconds: float = 10.0) -> None:
    """Until UI Automation answers for the page and shows its Search box (or the time is up)."""
    waited = 0.0
    while waited < seconds:
        try:
            snapshot = context.desktop.read_controls(window.handle)
        except Exception:  # noqa: BLE001 - a window that does not answer yet
            snapshot = {}
        if isinstance(snapshot, dict) and snapshot.get("status") == "ok" and any(
                isinstance(row, dict) and str(row.get("name") or "").casefold() == "search"
                for row in snapshot.get("controls", ())):
            return
        context.desktop.sleep(1.0)
        waited += 1.0


def _listed(context: ToolContext, window, app: str) -> str:
    """The first list entry whose name holds every word of the app's name, or ""."""
    try:
        snapshot = context.desktop.read_controls(window.handle)
    except Exception:  # noqa: BLE001 - only the report of what is listed is lost
        return ""
    wanted = re.findall(r"\w+", app.casefold())
    for row in snapshot.get("controls", ()) if isinstance(snapshot, dict) else ():
        name = str(row.get("name") or "")
        if row.get("control_type") in {"ListItem", "Group", "DataItem", "Text"} and wanted \
                and all(word in name.casefold() for word in wanted) and "search" not in name.casefold():
            return name.split(",")[0].strip()[:80]  # "Notepad, 11.2609.11.0, Microsoft Corporation, ..." -> Notepad
    return ""


uninstall_app = Tool(
    name="uninstall_app", group="uninstall", tier=SAFE,
    description=("For 'uninstall X' / 'remove the program X': open Settings > Installed apps filtered to X so the "
                 "user can uninstall it there. It never uninstalls by itself."),
    parameters={"type": "object", "properties": {"app": {"type": "string", "minLength": 1, "maxLength": 100}},
                "required": ["app"]},
    run=_run, check=_check, describe=lambda args: f"show {_name(args)} in Installed apps")
