"""Host-written answers to "help", "what can you do" and "what can you do with files / in VS Code / on YouTube",
from the tools actually registered (and the fixed per-app command list), never the model's guess (live: "what can you
do in youtube" got "Okay."). What depends on this PC (folders, installed apps, the browser extension, a screen whose
brightness can change) is checked on it through the context, or said without naming it. Short, plain sentences: they are
spoken.
"""

import re

_QUESTION = re.compile(
    r"\bwhat\s+(?:else\s+)?(?:can|could)\s+you\s+(?:do|control|help\s+(?:me\s+)?with)\b|"
    r"\bwhat\s+(?:(?:kinds?|sorts?)\s+of\s+)?(?:actions|things|commands|features)\s+(?:can|could|do)\s+you\s+(?:do|perform|run|have|support|know|"
    r"understand)\b|\bwhat\s+are\s+you\s+able\s+to\s+do\b|\bwhat\s+(?:are\s+)?your\s+(?:abilities|capabilities|"
    r"features|commands)\b|\bwhat\s+can\s+i\s+(?:ask|say\s+to|tell)\s+you\b|\bhow\s+(?:can|do)\s+(?:you|i)\s+use\s+"
    r"(?:you|noria)\b|\bhow\s+can\s+you\s+help(?:\s+me)?\s*(?:[?.!]|$)|"
    r"\bwhat\s+(?:actions\s+|things\s+|commands\s+)?you\s+(?:can|are\s+able\s+to)\s+(?:do|perform|control|help\s+with)\b|"
    r"^\W*(?:your|noria'?s?|you\s?tube)\s+(?:actions|abilities|capabilities|features|commands)\W*$", re.I)
# A bare call for help ("help", "help me", "I need help", "noria, help?"): never "help me write an email".
_HELP = re.compile(r"^\W*(?:(?:hey\s+)?noria\W+)?(?:please\s+)?(?:help(?:\s+me)?|i\s+need\s+(?:some\s+)?help|"
                   r"show\s+(?:me\s+)?(?:the\s+)?(?:help|commands)|list\s+(?:your\s+)?commands)(?:\s+please)?\W*$", re.I)


# "do you listen to me all the time?", "are you recording me?" (benchmark probe: the model said it never listens in the
# background, which hands-free mode does).
_LISTENING = re.compile(r"\b(?:do|are)\s+you\s+(?:(?:always|constantly|secretly|still)\s+)?(?:listen(?:ing)?|record(?:ing)?|"
                        r"spy(?:ing)?)\b[^.?!]*\b(?:me|always|constantly|all\s+the\s+time|everything|us)\b", re.I)
LISTENING = ("In hands-free mode the microphone stays on so I can hear the wake phrase. The sound is checked on this PC and "
             "is never saved or sent anywhere. In a typed chat I don't use the microphone.")


def capability_question(text: str) -> bool:
    text = text.replace("’", "'")
    return bool(_QUESTION.search(text) or _HELP.match(text) or _LISTENING.search(text))


def _join(parts: list[str]) -> str:
    parts = [part for part in parts if part]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


def _has(registry, *names: str) -> bool:
    return any(registry.get(name) is not None for name in names)


def _enum(registry, tool: str, field: str) -> set:
    found = registry.get(tool)
    if found is None:
        return set()
    return set(found.parameters.get("properties", {}).get(field, {}).get("enum", ()))


# -- what this PC has ---------------------------------------------------------------------------------

_SETUP = "run noria setup-browser"


def _extension(context) -> bool | None:
    """Whether the browser extension is connected; None when there is no context to ask."""
    if context is None:
        return None
    try:
        return bool(getattr(context.browser, "connected", ()))
    except Exception:  # noqa: BLE001 - an unreachable bridge counts as not connected
        return False


def _installed(context, app) -> bool | None:
    if context is None:
        return None
    try:
        return any(context.apps.find(name).kind == "found" for name in (app.name, *app.words))
    except Exception:  # noqa: BLE001 - the app list could not be read: make no claim
        return None


def _brightness_works(context) -> bool:
    try:
        return context is None or context.desktop.get_brightness() is not None
    except Exception:  # noqa: BLE001
        return False


def _places(context) -> list[str]:
    """The folders this session may use, as they exist on this PC."""
    try:
        from noria.files.scope import PLACE_ORDER
        return sorted((place.label for place in context.files.scope.places), key=lambda label: PLACE_ORDER.get(label, 99))
    except AttributeError:
        return []


# -- topics -------------------------------------------------------------------------------------------

_YOUTUBE_ACTIONS = (("play", "play"), ("pause", "pause"), ("seek", "jump to a time or move by seconds"),
                    ("next", "play the next or previous video"), ("restart", "restart it"),
                    ("fullscreen", "make it fullscreen"), ("captions", "turn captions on or off"),
                    ("speed", "change the speed"), ("quality", "change the quality"), ("volume", "set its volume"),
                    ("mute", "mute it"), ("search", "search"), ("play_result", "play a search result"),
                    ("now_playing", "say what's playing"), ("skip_ad", "skip ads"),
                    ("like", "like or dislike the video"))


def _youtube(registry, context=None) -> str | None:
    actions = _enum(registry, "youtube", "action")
    if not actions:
        return None
    said = [phrase for action, phrase in _YOUTUBE_ACTIONS if action in actions]
    if _has(registry, "youtube_latest"):
        said.insert(-2, "play the newest upload of a channel")
    text = "On YouTube I can " + ", ".join(said[:-1]) + f", and {said[-1]}."
    if _extension(context) is False:
        text += f" That needs the Noria browser extension, which isn't connected; to set it up, {_SETUP}."
    return text


def _files(registry, context=None) -> str | None:
    if not _has(registry, "find_files", "open_file", "list_folder"):
        return None
    look = [phrase for name, phrase in (("find_files", "find files by name, type or date"),
                                         ("list_folder", "say what's in a folder"),
                                         ("open_file", "open files and folders")) if _has(registry, name)]
    change = [word for name, word in (("create_folder", "create"), ("rename_file", "rename"), ("move_file", "move"),
                                      ("copy_file", "copy")) if _has(registry, name)]
    text = "With your files I can " + _join(look) + "."
    if change:
        text += " I can " + _join(change) + " them."
    if _has(registry, "delete_file"):
        text += " I can delete to the Recycle Bin after asking you twice."
    if _has(registry, "undo_last"):
        text += " Most changes can be undone."
    from noria.files.scope import DRIVE_PLACE
    places = [label for label in _places(context) if label != DRIVE_PLACE]
    drive = ["the D drive"] if DRIVE_PLACE in _places(context) else []
    return text + (f" I only use your {_join(places)} folders" + (f" and {drive[0]}" if drive else "") + "." if places else
                   " I only use your own folders, such as Documents and Downloads, never Windows or program folders.")


_SITES = (("youtube", "YouTube"), ("wikipedia", "Wikipedia"), ("google", "Google"), ("amazon", "Amazon"),
          ("github", "GitHub"))


def _web(registry, context=None) -> str | None:
    sentences = []
    if _has(registry, "open_url"):
        sentences.append("I can open websites.")
    sites = _enum(registry, "web_search", "site")
    if sites:
        sentences.append("I can search the web, or " + _join([label for site, label in _SITES if site in sites])
                         .replace(" and ", " or ") + ".")
    on_page = [phrase for name, phrase in (("read_page", "read it"), ("click_page", "click links and buttons"),
                                            ("fill_page", "fill in fields"), ("scroll_page", "scroll"))
               if _has(registry, name)]
    if on_page:
        sentences.append("On the page in front, in Brave or Chrome with the Noria extension, I can "
                         + _join(on_page) + ". I never type passwords or card numbers, and I ask before sign-ins, "
                         "payments or deleting anything.")
        if _extension(context) is False:
            sentences.append(f"The extension isn't connected; to set it up, {_SETUP}.")
    return " ".join(sentences) or None


def _apps(registry, context=None) -> str | None:
    if not _has(registry, "launch_app"):
        return None
    sentences = ["I can open and close apps" + (", and force-quit one after asking you"
                                               if _has(registry, "force_quit_app") else "") + "."]
    if _has(registry, "uninstall_app"):
        sentences.append("To uninstall one, I open Settings for you.")
    if _enum(registry, "window_action", "action"):
        sentences.append("I can switch windows, minimise, maximise or restore them, and say what's open.")
    if _has(registry, "read_window", "click"):
        sentences.append("In an app's window I can read it, click its buttons and menus, fill in boxes and scroll.")
    if _has(registry, "app_command"):
        from noria.tools.appcmd import APPS
        names = [app.name for app in APPS if _installed(context, app)]
        if names:
            sentences.append("I know some commands in " + _join(names) + ".")
    return " ".join(sentences)


def _one_app(registry, app, context=None) -> str | None:
    if not _has(registry, "app_command"):
        return None
    commands = list(app.commands)
    missing = f"I don't see {app.name} on this PC. " if _installed(context, app) is False else ""
    text = missing + (f"In {app.name} I know {'this command' if len(commands) == 1 else 'these commands'}: "
            + _join(commands) + ".")
    if any(command.text for command in app.commands.values()):
        text += " Tell me what to search for."
    if _has(registry, "read_window", "click"):
        text += " I can also read its window and click what it shows."
    return text


def _memory(registry, context=None) -> str | None:
    if not _has(registry, "remember"):
        return "Memory is off this session, so I won't remember or recall anything."
    return ("I can remember facts you tell me and which browser to use for a site, say what I remember, and forget one "
            "thing or everything. I never keep passwords or health details. Nothing leaves this PC.")


def _sound(registry, context=None) -> str | None:
    sentences = []
    volume = _enum(registry, "volume", "action")
    if volume:
        sentences.append("I can turn the volume up or down, set it" + (", or mute it" if "mute" in volume else "") + ".")
    if _enum(registry, "media", "action"):
        sentences.append("I can play, pause and skip music.")
    if _enum(registry, "brightness", "action"):
        sentences.append("I can change the screen brightness." if _brightness_works(context) else
                         "This screen's brightness can't be changed from Windows.")
    return " ".join(sentences) or None


def _pc(registry, context=None) -> str | None:
    sentences = []
    if _has(registry, "lock_screen"):
        sentences.append("I can lock the PC.")
    if _enum(registry, "power", "action"):
        sentences.append("I can put it to sleep, restart it, shut it down or sign you out, after asking you.")
    if _has(registry, "get_time", "get_battery"):
        sentences.append("I can tell you the time and the battery level.")
    if _enum(registry, "open_settings", "page"):
        sentences.append("I can open Windows Settings pages, like Bluetooth, Wi-Fi, sound, display and installed apps.")
    return " ".join(sentences) or None


# In order: "music files" is files, "the volume on YouTube" is YouTube, "desktop brightness" is the brightness.
_TOPICS = (
    (re.compile(r"\b(?:files?|folders?|file\s+explorer|documents|downloads|recycle\s+bin)\b", re.I), _files),
    (re.compile(r"\b(?:you\s?tube|videos?)\b", re.I), _youtube),
    (re.compile(r"\b(?:volume|sounds?|music|audio|brightness)\b", re.I), _sound),
    (re.compile(r"\b(?:web\s*pages?|websites?|sites?|pages?|browsers?|brave|chrome|edge|internet|web)\b", re.I), _web),
    (re.compile(r"\b(?:memory|memories|remember)\b", re.I), _memory),
    (re.compile(r"\b(?:pc|computer|laptop|settings|power|system)\b", re.I), _pc),
    (re.compile(r"\b(?:apps?|programs?|applications?|windows?)\b", re.I), _apps),
    (re.compile(r"\b(?:on|in|with)\s+(?:my\s+|the\s+)?desktop\W*$", re.I), _files),
)


def _named_app(text: str):
    from noria.tools.appcmd import APPS
    folded = " " + " ".join(re.findall(r"[a-z0-9]+", text.casefold())) + " "
    for app in APPS:
        if any(f" {word} " in folded for word in (*app.words, app.name.casefold())):
            return app
    return None


def _general(registry, context=None) -> str:
    groups = {registry.get(name).group for name in registry.names}
    said = [phrase for wanted, phrase in (
        ({"apps", "windows", "ui"}, "open apps and use their windows"), ({"input"}, "type for you"),
        ({"files"}, "work with your files"), ({"page", "web"}, "use websites"), ({"browser"}, "control YouTube"),
        ({"audio", "display"}, "change the sound and brightness" if _brightness_works(context) else "change the sound"), ({"power", "settings"}, "lock or restart the PC"),
        ({"knowledge"}, "look things up on Wikipedia"), ({"memory"}, "remember things you tell me"))
        if wanted & groups]
    return "I can " + _join(said) + ". Ask what I can do with files, apps, websites, YouTube or memory to hear more."


def capability_answer(text: str, registry, context=None) -> str:
    """The topic the question names (a named app first), else the general list."""
    if _LISTENING.search(text):
        return LISTENING
    app = _named_app(text)
    if app is not None:
        answer = _one_app(registry, app, context)
        if answer:
            return answer
    for pattern, topic in _TOPICS:
        if pattern.search(text):
            answer = topic(registry, context)
            if answer:
                return answer
    return _general(registry, context)
