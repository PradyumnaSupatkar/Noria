"""Run / confirm / deny / clarify, decided in Python from tiers and scope rules."""

from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
import ntpath
from pathlib import Path
import re

from .registry import DESTRUCTIVE, DISRUPTIVE, SAFE, Tool, unsure_question
from ..paths import data_dir

RUN, CONFIRM, DENY, CLARIFY = "run", "confirm", "deny", "clarify"

# Launching these is denied. Patterns match a lowercased executable file name,
# a normalized display name, or a Store app ID. Users can add lines to
# %LOCALAPPDATA%\Noria\blocked-apps.txt (one pattern per line, # for comments).
BLOCKED_EXECUTABLES = (
    "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe", "wt.exe",
    "windowsterminal.exe", "regedit.exe", "regedt32.exe",
    "*.msi", "setup*.exe", "install*.exe", "uninstall*.exe", "unins*.exe",
)
BLOCKED_NAMES = (
    "cmd", "*command prompt*", "*powershell*", "pwsh", "*terminal*", "git bash",
    "registry editor", "regedit", "*installer*", "install *", "uninstall*", "setup",
)
BLOCKED_APP_IDS = ("microsoft.windowsterminal*", "microsoft.powershell*")


@dataclass(frozen=True, slots=True)
class Decision:
    action: str                 # run | confirm | deny | clarify
    tier: int = SAFE
    reason: str = ""            # deny: why (shown to the model)
    question: str = ""          # confirm / clarify: host-authored question
    detail: str = ""            # confirm: shown on screen with the question, never spoken
    # Two-step confirmation (deleting, uninstalling): after a yes to ``question`` the host asks
    # ``second``, which only the explicit phrase "yes, <verb> it" accepts (see ask_twice).
    verb: str = ""
    second: str = ""

    @property
    def two_step(self) -> bool:
        return bool(self.verb)


# -- risky controls (window controls and web-page links and buttons: one list for both) -----
# A control whose name holds one of these words (whole words, any case or punctuation: "Send now",
# "Buy now!", "SIGN-OUT") asks once before it is clicked.
ASK_ONCE_WORDS = (
    "send", "resend", "send now", "remove", "buy", "buy now", "pay", "pay now", "purchase", "checkout", "check out",
    "place order", "order now", "install", "reinstall", "install now", "format", "reset", "factory reset",
    "sign out", "signout", "sign off", "log out", "logout", "log off", "submit", "post", "publish", "allow",
    "grant", "approve", "authorize", "authorise", "accept", "order", "complete order", "submit order",
    "confirm order", "review order and pay", "subscribe", "sign in", "signin", "log in", "login",
    "sign up", "signup", "register", "create account", "agree", "download", "confirm",
)
# These ask twice: a yes, then the explicit phrase "yes, delete it" / "yes, uninstall it".
ASK_TWICE_WORDS = {
    "delete": "delete", "delete permanently": "delete", "permanently delete": "delete", "delete forever": "delete",
    "delete all": "delete", "remove permanently": "delete", "permanently remove": "delete", "erase": "delete",
    "wipe": "delete", "empty recycle bin": "delete", "empty the recycle bin": "delete", "empty bin": "delete",
    "empty trash": "delete", "uninstall": "uninstall", "uninstall now": "uninstall", "remove program": "uninstall",
    "remove app": "uninstall",
    "delete account": "delete", "remove account": "delete", "close account": "delete",
    "cancel subscription": "unsubscribe", "cancel my subscription": "unsubscribe", "end subscription": "unsubscribe",
    "cancel membership": "unsubscribe", "unsubscribe": "unsubscribe",
}
# "Order" asks unless it is clearly a noun (in _HARMLESS); a purchase phrase asks whatever else the name holds.
_PURCHASE = re.compile(r"\b(?:place|complete|submit|confirm|finish|finali[sz]e|pay(?:\s+for)?)\s+(?:\w+\s+){0,2}?order\b|"
                       r"\border\s+(?:now|and\s+pay)\b|\bpre\s?order\b")
# Phrases in which an ask-once word is a noun, or only changes how things are shown. They are taken out of a name before the
# ask-once words are looked for, so any other risky word in it still asks. The ask-twice words are never taken out.
_HARMLESS = re.compile(
    r"\b(?:reset|remove)\s+(?:(?:all|the|this)\s+)?(?:filters?|filtering|sort|sorting|sort\s+order|zoom(?:\s+level)?)\b|"
    r"\b(?:sort|sorting|ascending|descending|alphabetical|in)\s+order\b|\border\s+(?:by|history|status|details?|number)\b|"
    r"\btrack\s+(?:(?:my|your|the|this)\s+)?order\b|"
    r"\breset\s+(?:(?:the|this)\s+)?view\b|"
    r"\bdownload\s+(?:progress|history|speed|status|location|count|queue)\b|"
    r"\binstall\s+(?:date|location|progress|status|size|history)\b|"
    r"\b(?:purchase|pay)\s+(?:history|date|status)\b|\b(?:publish|post)\s+(?:history|date)\b|\bpost\s+count\b|\b(?:next|previous)\s+post\b|"
    r"\b(?:sign\s+in|signin|log\s+in|login)\s+(?:options|history|activity|status)\b|"
    r"\bformat\s+(?:cells?|font|paragraph|painter)\b|\b(?:file|date|time|number|paper|page|image|video|audio|output)\s+format\b")
_RISK_WORDS = re.compile(r"[^\w\s]+")


def control_words(name: str) -> str:
    """A control name as plain words: "&Delete…" -> "delete", "Sign-out" -> "sign out"."""
    text = _RISK_WORDS.sub(" ", (name or "").replace("&", "").casefold())
    return " ".join(text.split())


def _has_phrase(words: str, phrase: str) -> bool:
    return re.search(r"(?:^|\s)" + re.escape(phrase) + r"(?:\s|$)", words) is not None


def control_risk(name: str) -> tuple[int, str]:
    """(tier, verb) for clicking a control with this name: (3, "delete"|"uninstall"|"unsubscribe") asks twice,
    (2, "") asks once, (1, "") just runs. Decided here, never by the model."""
    words = control_words(name)
    joined = words.replace(" ", "")
    for phrase, verb in sorted(ASK_TWICE_WORDS.items(), key=lambda kv: -len(kv[0])):
        if _has_phrase(words, phrase) or (" " in phrase and phrase.replace(" ", "") == joined):
            return DESTRUCTIVE, verb
    if _PURCHASE.search(words):
        return DISRUPTIVE, ""
    words = " ".join(_HARMLESS.sub(" ", words).split())
    if any(_has_phrase(words, phrase) or (" " in phrase and phrase.replace(" ", "") == joined)
           for phrase in ASK_ONCE_WORDS):
        return DISRUPTIVE, ""
    return SAFE, ""


def normalize_name(value: str) -> str:
    return " ".join(re.sub(r"[^\w\s+#.]", " ", value.casefold()).split())


def user_blocklist_path() -> Path:
    return data_dir() / "blocked-apps.txt"


def read_user_blocklist(path: Path | None = None) -> tuple[str, ...]:
    path = user_blocklist_path() if path is None else path
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return ()
    return tuple(line.strip().casefold() for line in lines if line.strip() and not line.lstrip().startswith("#"))


class Policy:
    def __init__(self, *, extra_blocked: tuple[str, ...] = (), enabled_tools: frozenset[str] = frozenset()) -> None:
        self.blocked_executables = BLOCKED_EXECUTABLES + extra_blocked
        self.blocked_names = BLOCKED_NAMES + extra_blocked
        self.blocked_app_ids = BLOCKED_APP_IDS + extra_blocked
        self.enabled_tools = enabled_tools

    @classmethod
    def from_user_config(cls, path: Path | None = None) -> "Policy":
        return cls(extra_blocked=read_user_blocklist(path))

    def blocked(self, *, name: str = "", executable: str | None = None, app_id: str | None = None) -> bool:
        """True when an app must never be launched, by display name, exe or Store ID."""
        if name:
            normalized = normalize_name(name)
            if any(fnmatchcase(normalized, pattern) for pattern in self.blocked_names):
                return True
        if executable:
            base = ntpath.basename(executable.replace("/", "\\")).casefold()
            if any(fnmatchcase(base, pattern) for pattern in self.blocked_executables):
                return True
        if app_id:
            folded = app_id.casefold()
            if any(fnmatchcase(folded, pattern) for pattern in self.blocked_app_ids):
                return True
            # Desktop apps in the Apps folder use a path-like ID ending in the exe.
            if "\\" in folded and self.blocked(executable=folded):
                return True
        return False

    def decide(self, tool: Tool, args: dict, context) -> Decision:
        """The tier comes from the tool's own code; model arguments never set it."""
        tier = tool.tier_for(args, context)
        if tool.off_by_default and tool.name not in self.enabled_tools:
            return Decision(DENY, tier, reason="That action is turned off in Noria's settings.")
        if tool.check is not None:
            scoped = tool.check(args, context)
            if scoped is not None:
                return replace(scoped, tier=tier)
        if tier >= DISRUPTIVE:
            question = tool.confirm(args) if tool.confirm is not None else f"Run {tool.name}? Say yes or no."
            return Decision(CONFIRM, tier, question=question)
        if args.get("request") == "unsure" and tier >= SAFE:  # A reading is never asked about.
            # The model was not sure the user asked for this: ask, never act on a guess.
            return Decision(CONFIRM, tier, question=unsure_question(tool, args))
        return Decision(RUN, tier)


def deny(reason: str) -> Decision:
    return Decision(DENY, reason=reason)


def clarify(question: str) -> Decision:
    return Decision(CLARIFY, question=question)


def ask(question: str, detail: str = "") -> Decision:
    """A scope rule asking the user to confirm this exact action first; ``detail`` is
    shown on screen with the spoken question (e.g. the full text about to be typed)."""
    return Decision(CONFIRM, question=question, detail=detail)


def ask_twice(verb: str, target: str, detail: str = "") -> Decision:
    """The two-step confirmation for anything that deletes or uninstalls (UI clicks now; files and
    programs later). Step 1: "Delete X? Yes or no." Step 2, after a yes: "This removes X. Say 'yes,
    delete it' to confirm." Only that phrase (with the verb) runs it; a bare yes, silence, the
    timeout or any other request cancels."""
    verb = verb.strip().casefold()
    if verb not in TWO_STEP_VERBS:
        raise ValueError(f"Two-step confirmation needs one of: {', '.join(TWO_STEP_VERBS)}.")
    target = " ".join(target.split()) or "it"
    return Decision(CONFIRM, question=f"{verb.capitalize()} {target}? Yes or no.", detail=detail, verb=verb,
                    second=f"This removes {target}. Say 'yes, {verb} it' to confirm.")


TWO_STEP_VERBS = ("delete", "uninstall", "unsubscribe")


__all__ = ["CLARIFY", "CONFIRM", "DENY", "DESTRUCTIVE", "DISRUPTIVE", "Decision", "Policy", "RUN", "ask_twice", "control_risk",
           "clarify", "deny", "normalize_name", "read_user_blocklist"]
