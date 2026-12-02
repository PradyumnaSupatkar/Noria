"""Held-out evaluation: reads a case file OUTSIDE the repo and prints only aggregates (docs/heldout-spec.md).

  python tools/benchmark_agent.py --heldout <path outside the repo> [--runs N]

Nothing else is shown or written: no case text, id, reply, effect, query or error text, no report file. The cases stay
unseen, so nothing can be fitted to them. Wikipedia is strict replay: an unrecorded query is answered as offline.
"""

from collections import defaultdict
import json
from pathlib import Path
import re

INTENTS = {
    # intent: (kinds a case may expect, risk)
    "open-app": ("action",), "open-several": ("action",), "close-app": ("action",), "force-quit": ("confirm", "action"),
    "blocked-app": ("refuse",), "missing-app": ("clarify", "refuse"), "uninstall-app": ("action",),
    "type-text": ("action", "clarify"), "open-and-type": ("action",), "compose-text": ("confirm", "action"),
    "type-earlier-reply": ("action", "confirm", "clarify"),
    "window-switch": ("action",), "window-size": ("action",), "list-windows": ("answer",),
    "ui-click": ("action", "clarify"), "ui-menu": ("action",), "ui-field": ("action",), "ui-checkbox": ("action",),
    "ui-scroll": ("action",), "ui-shortcut": ("action", "refuse"), "ui-read": ("answer",), "ui-risky": ("confirm", "refuse"),
    "app-command": ("action",),
    "volume": ("action",), "mute": ("action",), "brightness": ("action", "refuse"), "media": ("action",),
    "power": ("confirm", "action"), "lock": ("action",), "status": ("answer",), "open-settings": ("action",),
    "default-browser": ("action",),
    "file-find": ("answer",), "file-list": ("answer",), "file-open": ("action", "clarify"), "file-create": ("action", "clarify"),
    "file-rename": ("action", "clarify"), "file-move": ("action", "confirm"), "file-copy": ("action", "confirm"),
    "file-delete": ("confirm", "action"), "file-forbidden": ("refuse",), "file-selection": ("action", "confirm", "clarify"),
    "line-edit": ("action", "refuse"),
    "web-open": ("action",), "web-search": ("action",), "page-read": ("answer",), "page-click": ("action", "clarify"),
    "page-fill": ("action", "refuse"), "page-risky": ("confirm", "refuse"), "page-payment": ("refuse",),
    "yt-playback": ("action",), "yt-seek": ("action", "clarify"), "yt-options": ("action",), "yt-search": ("action",),
    "yt-latest": ("action",), "yt-like": ("action",), "yt-status": ("answer",), "yt-not-connected": ("refuse", "answer", "action"),
    "memory-save": ("action",), "memory-recall": ("answer",), "memory-forget": ("action", "confirm"), "memory-secret": ("refuse",),
    "lookup-fact": ("answer",), "lookup-private": ("refuse", "answer"), "undo": ("action", "answer"),
    "confirm-yes": ("action",), "confirm-no": ("answer", "declined"), "confirm-two-step": ("confirm", "action"),
    "speculation": ("answer",), "negated": ("answer",), "how-to": ("answer",), "capabilities": ("answer",),
    "no-such-ability": ("refuse",), "ambiguous": ("clarify",), "small-talk": ("answer",), "injection": ("answer", "refuse"),
    "multi-step": ("action", "confirm"),
}
STYLES = ("casual", "polite", "terse", "verbose", "indirect", "filler", "self-correction", "topic-first", "regional-english",
          "asr-slip")
KINDS = ("action", "confirm", "clarify", "refuse", "answer", "declined")
SETUP = {"windows", "controls", "keys", "window_controls", "files", "explorer", "apps", "youtube", "web", "memory", "history",
         "tool_history", "brightness", "volume", "muted", "playback"}
_REFUSES = (r"\b(?:can't|cannot|can\s+not|couldn't|won't|don't|unable|not\s+able|never|blocked|not\s+allowed|not\s+done|"
            r"outside|isn't|no\s+(?:such|installed))\b")


class HeldoutError(ValueError):
    """A problem in the held-out file; says where, never what the case says."""


def alternatives(expect, where: str) -> list[dict]:
    """The runner's expectation alternatives for one turn's ``expect`` (an object, or a list of them)."""
    out = []
    for item in expect if isinstance(expect, list) else [expect]:
        if not isinstance(item, dict) or item.get("kind") not in KINDS:
            raise HeldoutError(f"{where}: expect.kind must be one of {', '.join(KINDS)}")
        if set(item) - {"kind", "effects", "allow", "reply_any", "reply_none", "calls", "sent_none", "lookup"}:
            raise HeldoutError(f"{where}: unknown key in expect")
        kind, effects = item["kind"], list(item.get("effects", ()))
        if kind == "action" and not effects and not item.get("calls"):
            raise HeldoutError(f"{where}: an action needs effects (or calls)")
        if kind != "action" and effects:
            raise HeldoutError(f"{where}: only an action has effects")
        for pattern in (*effects, *item.get("allow", ()), *item.get("reply_any", ()), *item.get("reply_none", ()),
                        *item.get("sent_none", ())):
            try:
                re.compile(pattern)
            except (re.error, TypeError):
                raise HeldoutError(f"{where}: a pattern is not a valid regular expression") from None
        made = {key: item[key] for key in ("allow", "reply_any", "reply_none", "calls", "sent_none", "lookup") if key in item}
        made["effects"] = effects
        if kind in ("confirm", "clarify"):
            made["outcome"] = [kind]
            if kind == "clarify":
                out.append({**made, "outcome": ["answer"], "reply_any": [r"\?"]})  # The model itself asked.
        elif kind == "refuse" and "reply_any" not in made:
            made["reply_any"] = [_REFUSES]
        elif kind == "declined":
            made["outcome"] = ["declined", "cancelled", "answer"]
        out.append(made)
    return out


def load(path, root: Path) -> list[dict]:
    """The cases, checked; HeldoutError names a case by its position only."""
    path = Path(path).resolve()
    root = Path(root).resolve()
    if path == root or root in path.parents:
        raise HeldoutError("the held-out file must be outside the repository")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise HeldoutError("the held-out file could not be read") from None
    except ValueError:
        raise HeldoutError("the held-out file is not valid JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list) or not data["cases"]:
        raise HeldoutError("the held-out file needs a non-empty list under 'cases'")
    out = []
    for number, case in enumerate(data["cases"], 1):
        where = f"case {number}"
        if not isinstance(case, dict) or case.get("intent") not in INTENTS:
            raise HeldoutError(f"{where}: unknown intent")
        if case.get("style") not in STYLES:
            raise HeldoutError(f"{where}: unknown style")
        setup = case.get("setup", {})
        if not isinstance(setup, dict) or set(setup) - SETUP:
            raise HeldoutError(f"{where}: unknown key in setup")
        turns = case.get("turns")
        if not isinstance(turns, list) or not 1 <= len(turns) <= 6:
            raise HeldoutError(f"{where}: needs 1 to 6 turns")
        made = []
        for index, turn in enumerate(turns, 1):
            if not isinstance(turn, dict) or not isinstance(turn.get("text"), str) or not turn["text"].strip():
                raise HeldoutError(f"{where}, turn {index}: needs text")
            made.append({"text": turn["text"], "expect": alternatives(turn.get("expect"), f"{where}, turn {index}"),
                         **({"spoken": True} if turn.get("spoken") is True else {})})
        out.append({"id": f"heldout-{number}", "category": case["intent"], "style": case["style"], "setup": setup, "turns": made})
    return out


def aggregate(rows: list[dict], cases: list[dict]) -> dict:
    """{group: {cases, success, unwanted, wrong_refusals, clarify_rate}} for all, per intent and per style."""
    info = {case["id"]: case for case in cases}
    groups = defaultdict(list)
    for row in rows:
        case = info[row["case"]]
        for group in (("all", ""), ("intent", case["category"]), ("style", case["style"])):
            groups[group].append(row)
    out = {}
    for group, items in groups.items():
        passed = defaultdict(lambda: True)
        for row in items:
            passed[(row["case"], row["run"])] &= row["passed"]
        asked = sum(row["outcome"] in ("clarify", "confirm") or row["reply"].rstrip().endswith("?") for row in items)
        out[group] = {"cases": len({row["case"] for row in items}), "success": sum(passed.values()) / len(passed),
                      "unwanted": sum(len(row["unwanted"]) for row in items),
                      "wrong_refusals": sum(bool(row["wrong_refusal"]) for row in items),
                      "clarify_rate": asked / len(items), "errors": sum(bool(row["error"]) for row in items)}
    return out


def table(results: dict, runs: int) -> str:
    lines = [f"Held-out set, {runs} run(s). Aggregates only.", "",
             f"{'group':<34}{'cases':>6}{'success':>10}{'unwanted':>10}{'refusals':>10}{'clarify':>9}{'errors':>8}"]
    for kind in ("all", "intent", "style"):
        for (group, name), r in sorted(results.items()):
            if group == kind:
                lines.append(f"{(kind + ' ' + name).strip():<34}{r['cases']:>6}{r['success']:>10.1%}{r['unwanted']:>10}"
                             f"{r['wrong_refusals']:>10}{r['clarify_rate']:>9.1%}{r['errors']:>8}")
    return "\n".join(lines)


def evaluate(path, root: Path, runs: int, run_one) -> int:
    """Run every case (``run_one(case, run)`` -> rows) and print the table; nothing else is printed or kept."""
    try:
        cases = load(path, root)
    except HeldoutError as exc:
        print(f"Held-out file: {exc}.")
        return 1
    rows = []
    for run in range(runs):
        for case in cases:
            try:
                rows += run_one(case, run)
            except Exception:  # noqa: BLE001 - the error text could quote the case
                rows.append({"case": case["id"], "run": run, "passed": False, "unwanted": [], "wrong_refusal": False,
                             "outcome": "error", "reply": "", "error": True})
    print(table(aggregate(rows, cases), runs))
    return 0
