"""Host-written answers to "what can you do (in YouTube)?" from the tools actually registered, never the model's guess
(live: "what can you do in youtube" got "Okay.")."""

import re

_QUESTION = re.compile(
    r"\bwhat\s+(?:else\s+)?(?:can|could)\s+you\s+(?:do|control|help\s+(?:me\s+)?with)\b|"
    r"\bwhat\s+(?:actions|things|commands|features)\s+(?:can|could|do)\s+you\s+(?:do|perform|run|have|support)\b|"
    r"\bwhat\s+are\s+you\s+able\s+to\s+do\b|\bwhat\s+(?:are\s+)?your\s+(?:abilities|capabilities|features)\b", re.I)
_YOUTUBE = re.compile(r"\b(?:you\s?tube|videos?)\b", re.I)

# Tool group -> how it reads in the list (only groups whose tools are registered are said).
_GROUPS = (("apps", "open and close apps"), ("appcmd", "do common commands in VS Code, Claude, Spotify, Discord, Slack "
           "and Teams"), ("input", "type text into apps"), ("windows", "arrange windows"),
           ("ui", "read and click the controls of an app window"), ("files", "find, open, create, rename, move, copy "
           "and delete your files (to the Recycle Bin)"), ("page", "read and use web pages in Brave or Chrome"),
           ("browser", "control YouTube"), ("web", "open websites and search the web"),
           ("audio", "change the volume and control music"), ("display", "change the screen brightness"),
           ("system", "tell the time and battery level"), ("power", "lock, sleep, restart or shut down the PC"),
           ("settings", "open pages of Windows Settings"), ("memory", "remember what you tell me"),
           ("knowledge", "look facts up on Wikipedia"), ("undo", "undo my last change"))
_YOUTUBE_ACTIONS = (("play", "play"), ("pause", "pause"), ("seek", "jump to a time or move by seconds"),
                    ("next", "play the next or previous video"), ("restart", "restart it"),
                    ("fullscreen", "make it fullscreen"), ("captions", "turn captions on or off"),
                    ("speed", "change the speed"), ("quality", "change the quality"), ("volume", "set its volume"),
                    ("mute", "mute it"), ("search", "search"), ("play_result", "play a search result"),
                    ("now_playing", "say what's playing"), ("skip_ad", "skip ads"),
                    ("like", "like or dislike the video"))


def capability_question(text: str) -> bool:
    return bool(_QUESTION.search(text.replace("’", "'")))


def capability_answer(text: str, registry) -> str:
    if _YOUTUBE.search(text) and registry.get("youtube") is not None:
        actions = set(registry.get("youtube").parameters["properties"]["action"]["enum"])
        said = [phrase for action, phrase in _YOUTUBE_ACTIONS if action in actions]
        if registry.get("youtube_latest") is not None:
            said.insert(-2, "play the newest upload of a channel")
        return "On YouTube I can " + ", ".join(said[:-1]) + f", and {said[-1]}."
    groups = {registry.get(name).group for name in registry.names}
    said = [phrase for group, phrase in _GROUPS if group in groups]
    return "I can " + ", ".join(said[:-1]) + f", and {said[-1]}. Ask me for any of these."
