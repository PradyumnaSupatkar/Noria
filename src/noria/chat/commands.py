"""Chat slash commands: /quit, /clear, /help and /memory."""

from noria.audio.recording import RECORD_SECONDS


def _help(*, voice: bool) -> None:
    print("/quit exits; /clear forgets this session; /help shows these commands.")
    if not voice:
        print("/memory lists what Noria remembers; /memory forget <id> forgets one item; /memory clear forgets "
              "everything.")
    if voice:
        print(f"Press Enter to record {RECORD_SECONDS} seconds. Responses appear as text.")
    else:
        print('Type a request or a question, for example "open Notepad". Ask "what can you do?" for the list.')


def memory_slash(text: str) -> str | None:
    """/memory, /memory list, /memory forget <id>, /memory clear -> the matching "noria memory ..."
    line, which the engine answers itself; None for anything else."""
    parts = text.strip().split()
    if not parts or parts[0].casefold() != "/memory":
        return None
    rest = [p.casefold() for p in parts[1:]]
    if not rest or rest == ["list"]:
        return "noria memory list"
    if rest == ["clear"]:
        return "noria memory clear"
    if rest[0] == "forget":
        return "noria memory forget" + (f" {rest[1]}" if len(rest) > 1 else "")
    return "noria memory list"


def _control_command(text: str, agent, *, voice: bool) -> str | None:
    """/quit, /clear and /help. Any slash command cancels a pending confirmation first."""
    if not text.startswith("/"):
        return None
    if agent is not None:
        agent.cancel_pending()
    if text == "/quit":
        return "quit"
    if text == "/clear":
        if agent is not None:
            agent.clear()
        print("Conversation cleared from this session.")
    elif text == "/help":
        _help(voice=voice)
    else:
        print("Unknown command. Use /help for available commands.")
    return "continue"
