"""Time, battery, volume, media, brightness and lock screen."""

from datetime import datetime
import re

from noria.agent.context import ToolContext
from noria.agent.policy import ask, clarify, deny
from noria.agent.registry import READ, SAFE, Tool, ToolOutcome, UndoRecord

VOLUME_STEP = 10
BRIGHTNESS_STEP = 10
_MEDIA_ASK = {"pause": "pause the playback", "play": "resume the playback",
              "play_pause": "press play/pause", "next": "skip to the next track",
              "previous": "go back to the previous track"}


def _describe_level(name: str, args: dict) -> str:
    action = args["action"]
    if action in {"mute", "unmute"}:
        return f"{action} the sound"
    if action == "set":
        return f"set the {name} to {args.get('level', '?')}%"
    return f"turn the {name} {action}"
_MEDIA_DONE = {"play_pause": "pressed play/pause", "pause": "paused", "play": "resumed",
               "next": "skipped to the next track", "previous": "went back to the previous track"}


def _time(args: dict, context: ToolContext) -> ToolOutcome:
    now = datetime.now().astimezone()
    hour = now.strftime("%I").lstrip("0") or "12"
    spoken = f"{hour}:{now:%M} {now:%p}"
    return ToolOutcome("ok", f"It is {spoken} on {now:%A}, {now.day} {now:%B %Y}.", data={"time": spoken})


def _battery(args: dict, context: ToolContext) -> ToolOutcome:
    battery = context.desktop.battery()
    if not battery.present:
        return ToolOutcome("ok", "This PC has no battery; it runs on mains power.", data={"battery": None})
    if battery.percent is None:
        return ToolOutcome("failed", "Windows did not report the battery level.")
    state = "charging" if battery.charging else "not charging" if battery.charging is False else "unknown"
    message = f"Battery is at {battery.percent}% and {state}."
    if battery.minutes_left and not battery.charging:
        message += f" About {battery.minutes_left // 60} h {battery.minutes_left % 60} min left."
    return ToolOutcome("ok", message, data={"percent": battery.percent, "charging": battery.charging})


_SCREEN_WORDS = re.compile(r"\b(?:screen|display|monitor|bright\w*|brigh\w*|dim(?:mer)?|dark(?:er)?)\b", re.I)
_SOUND_WORDS = re.compile(r"\b(?:volume|sounds?|audio|music|song|track|loud\w*|quiet\w*|soft\w*|mute\w*|unmute\w*|hear|"
                          r"noise|noisy|video|media|speakers?|headphones?)\b", re.I)


def _wrong_setting(context: ToolContext, about, other) -> bool:
    """The user's words name only the other setting: "make the screen brigher" never changes the volume."""
    from noria.agent.selection import correct_spelling
    if context is None:
        return False
    said = correct_spelling(" ".join((*context.earlier, context.request)))
    return bool(other.search(said)) and not about.search(said)


_MORE = r"more|again|bit|further|little|keep\s+going|undo|back|reverse|opposite"
_VOLUME_WORDS = {
    "up": re.compile(rf"\b(?:up|louder|raise|increase|higher|boost|crank|maximum|max|full|hear|quiet|soft|faint|low|{_MORE})\b", re.I),
    "down": re.compile(rf"\b(?:down|lower|quieter|softer|reduce|decrease|less|loud|noisy|deafening|quiet|minimum|low|{_MORE})\b", re.I)}
_BRIGHTNESS_WORDS = {
    "up": re.compile(rf"\b(?:up|brighter|brighten|raise|increase|higher|lighter|maximum|max|full|dark|dim|see|{_MORE})\b", re.I),
    "down": re.compile(rf"\b(?:down|lower|dim|dimmer|darker|darken|reduce|decrease|less|bright|glaring|blinding|minimum|low|{_MORE})\b", re.I)}


def _unsaid_direction(args: dict, context: ToolContext, name: str, words: dict):
    """Up or down on a guess ("turn the volume dawn", "its too lowd"): asked about first, never done."""
    action = args.get("action")
    if context is None or action not in words or not context.request:
        return None
    from noria.agent.selection import correct_spelling
    if words[action].search(correct_spelling(" ".join((*context.earlier, context.request)))):
        return None
    return ask(f"{_describe_level(name, args).capitalize()}? Say yes or no.")


def _volume_check(args: dict, context: ToolContext):
    if _wrong_setting(context, _SOUND_WORDS, _SCREEN_WORDS):
        return deny("The request is about the screen, not the sound.")
    unsaid = _unsaid_direction(args, context, "volume", _VOLUME_WORDS)
    if unsaid is not None:
        return unsaid
    if args["action"] == "set" and "level" not in args:
        return clarify("What volume should I set, from 0 to 100?")
    return None


def _volume(args: dict, context: ToolContext) -> ToolOutcome:
    desktop, action = context.desktop, args["action"]
    level, muted = desktop.get_volume()

    def undo() -> str:
        desktop.set_volume(level)
        desktop.set_mute(muted)
        return f"put the volume back to {level}%" + (" and muted" if muted else "")
    record = UndoRecord("the volume change", undo)
    if action == "mute":
        desktop.set_mute(True)
        return ToolOutcome("ok", "Muted the sound.", done="muted the sound", undo=record)
    if action == "unmute":
        desktop.set_mute(False)
        return ToolOutcome("ok", f"Unmuted; volume is {level}%.", done="unmuted the sound", undo=record)
    if action == "set":
        new = args["level"]
    else:
        step = args.get("level", VOLUME_STEP)
        new = level + step if action == "up" else level - step
    new = max(0, min(100, int(new)))
    desktop.set_volume(new)
    if muted and new > 0 and action in {"up", "set"}:
        desktop.set_mute(False)
    verb = {"up": "turned the volume up to", "down": "turned the volume down to", "set": "set the volume to"}[action]
    return ToolOutcome("ok", f"Volume is now {new}%.", done=f"{verb} {new}%", data={"level": new}, undo=record)


def _media(args: dict, context: ToolContext) -> ToolOutcome:
    """pause only pauses and play only plays when Windows reports the playback
    state; with no state available the play/pause key is a toggle."""
    desktop, action = context.desktop, args["action"]
    if action in {"pause", "play"}:
        state = desktop.media_state()
        if action == "pause" and state in {"paused", "stopped", "none"}:
            return ToolOutcome("ok", "Nothing is playing, so nothing was paused.", data={"playback": state})
        if action == "play" and state == "playing":
            return ToolOutcome("ok", "Something is already playing.", data={"playback": state})
        if action == "play" and state == "none":
            return ToolOutcome("failed", "No media player is open to resume.", data={"playback": state})
        desktop.media_key("play_pause")
        if state is None:
            return ToolOutcome("unverified", "Pressed play/pause, but Windows didn't say whether anything is playing.",
                               done=_MEDIA_DONE["play_pause"])
        return ToolOutcome("ok", "Paused." if action == "pause" else "Resumed.",
                           done=_MEDIA_DONE[action])
    desktop.media_key(action)
    return ToolOutcome("ok", _MEDIA_DONE[action][:1].upper() + _MEDIA_DONE[action][1:] + ".", done=_MEDIA_DONE[action])


def _brightness_check(args: dict, context: ToolContext):
    if _wrong_setting(context, _SCREEN_WORDS, _SOUND_WORDS):
        return deny("The request is about the sound, not the screen.")
    unsaid = _unsaid_direction(args, context, "brightness", _BRIGHTNESS_WORDS)
    if unsaid is not None:
        return unsaid
    if args["action"] == "set" and "level" not in args:
        return clarify("What brightness should I set, from 0 to 100?")
    return None


def _brightness(args: dict, context: ToolContext) -> ToolOutcome:
    desktop, action = context.desktop, args["action"]
    level = desktop.get_brightness()
    if level is None:
        return ToolOutcome("failed", "This display's brightness cannot be changed from Windows; "
                           "external monitors usually need their own buttons.")
    new = args["level"] if action == "set" else level + (1 if action == "up" else -1) * args.get("level", BRIGHTNESS_STEP)
    new = max(0, min(100, int(new)))
    desktop.set_brightness(new)

    def undo() -> str:
        desktop.set_brightness(level)
        return f"put the brightness back to {level}%"
    verb = {"up": "turned the brightness up to", "down": "turned the brightness down to",
            "set": "set the brightness to"}[action]
    return ToolOutcome("ok", f"Brightness is now {new}%.", done=f"{verb} {new}%", data={"level": new},
                       undo=UndoRecord("the brightness change", undo))


def _lock(args: dict, context: ToolContext) -> ToolOutcome:
    context.desktop.lock()
    return ToolOutcome("ok", "Locked the screen.", done="locked the screen")


def _status(args: dict, context: ToolContext) -> ToolOutcome:
    desktop = context.desktop
    level, muted = desktop.get_volume()
    brightness = desktop.get_brightness()
    playback = desktop.media_state()
    parts = [f"volume {level}%" + (" (muted)" if muted else "")]
    parts.append(f"brightness {brightness}%" if brightness is not None else "brightness not adjustable")
    if playback is not None:
        parts.append("nothing playing" if playback == "none" else f"media {playback}")
    return ToolOutcome("ok", "Right now: " + ", ".join(parts) + ".",
                       data={"volume": level, "muted": muted, "brightness": brightness, "playback": playback})


device_status = Tool(
    name="device_status", group="system", tier=READ,
    description="Read the current volume, mute, screen brightness and media playback state. Always call it before "
                "saying any of these; earlier values may be out of date.",
    parameters={"type": "object", "properties": {}}, run=_status)

get_time = Tool(
    name="get_time", group="system", tier=READ, description="Get the current local time and date.",
    parameters={"type": "object", "properties": {}}, run=_time)

get_battery = Tool(
    name="get_battery", group="system", tier=READ,
    description="Get the battery level and charging state. Always call it before saying them; earlier values may be "
                "out of date.",
    parameters={"type": "object", "properties": {}}, run=_battery)

volume = Tool(
    name="volume", group="audio", tier=SAFE,
    description="Change the speaker volume: up, down, mute, unmute, or set to a level.",
    parameters={"type": "object", "properties": {
        "action": {"type": "string", "enum": ["up", "down", "mute", "unmute", "set"]},
        "level": {"type": "integer", "minimum": 0, "maximum": 100,
                  "description": "Target level for set, or step size for up/down (default 10)"}},
        "required": ["action"]},
    run=_volume, check=_volume_check, describe=lambda args: _describe_level("volume", args))

media = Tool(
    name="media", group="audio", tier=SAFE,
    description="Control the current music or video: pause, play (resume), play_pause, next, previous.",
    parameters={"type": "object", "properties": {
        "action": {"type": "string", "enum": ["pause", "play", "play_pause", "next", "previous"]}},
        "required": ["action"]},
    run=_media, describe=lambda args: _MEDIA_ASK[args['action']])

brightness = Tool(
    name="brightness", group="display", tier=SAFE,
    description="Change the built-in screen brightness: up, down, or set to a level.",
    parameters={"type": "object", "properties": {
        "action": {"type": "string", "enum": ["up", "down", "set"]},
        "level": {"type": "integer", "minimum": 0, "maximum": 100,
                  "description": "Target level for set, or step size for up/down (default 10)"}},
        "required": ["action"]},
    run=_brightness, check=_brightness_check, describe=lambda args: _describe_level("brightness", args))

# With no arguments at all, Qwen3 4B proposes lock_screen two or more times per
# reply (sometimes until the call limit); the required "request" argument, added
# to every action tool by the registry, makes it call once.
lock_screen = Tool(
    name="lock_screen", group="power", tier=SAFE, description="Lock the Windows screen.",
    parameters={"type": "object", "properties": {}}, run=_lock, describe=lambda args: "lock the screen")
