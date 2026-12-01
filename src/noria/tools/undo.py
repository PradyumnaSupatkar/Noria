"""undo_last: reverse the most recent reversible action."""

import re

from noria.agent.context import ToolContext
from noria.agent.policy import deny
from noria.agent.registry import SAFE, Tool, ToolOutcome

# The user's own words ask to undo (live: "go back to the 1 hour mark" ran undo_last).
UNDO_WORDS = re.compile(r"\b(?:undo|un-do|revert|reverse\s+(?:that|it|this)|take\s+(?:that|it)\s+back|put\s+(?:it|that|them|"
                        r"those)\s+back|change\s+(?:it|that)\s+back|bring\s+(?:it|them)\s+back|restore\s+(?:it|that))\b",
                        re.I)


def _check(args: dict, context):
    request = getattr(context, "request", None)
    if request is None or UNDO_WORDS.search(request.replace("\u2019", "'")):
        return None
    return deny("undo_last is only for when the user asks to undo something; it was not run.")


def _undo(args: dict, context: ToolContext) -> ToolOutcome:
    return context.undo.undo_last()


undo_last = Tool(
    name="undo_last", group="undo", tier=SAFE,
    description=("Undo Noria's most recent action (volume, window change, an app it opened, or a file it created, "
                 "renamed, moved, copied or deleted). Use for 'undo that'."),
    parameters={"type": "object", "properties": {}}, run=_undo, check=_check,
    describe=lambda args: "undo the last action")
