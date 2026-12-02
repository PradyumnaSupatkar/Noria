# Noria's confirmation rules

What runs directly, what asks once, what asks twice, what is refused and what only asks for a missing detail. Taken from the
code (`agent/policy.py`, `agent/confirm.py`, `agent/loop.py`, and each tool's own check in `tools/`).

Window controls and web pages share one list of risky names (`ASK_ONCE_WORDS` and `ASK_TWICE_WORDS` in `agent/policy.py`;
`tests/test_shared_risk.py` checks both paths). Opening or closing a window menu is never asked about.

The model never decides this. Every tool has a risk tier in Python: 0 reading, 1 safe, 2 disruptive, 3 destructive. The order
is: the tool's own check (refuse, ask for a detail, ask yes/no), then the tier (2 and up always asks), then how sure the request
is (see "When Noria is not sure"). A tool's check can decide before the tier, as the tables below show.

## Asks twice

First a yes/no question; after a yes, Noria asks for an explicit phrase. Only a yes **and** the verb runs it.

| Action | First question | Only this runs it |
|---|---|---|
| Delete files or folders (always to the Recycle Bin) | Delete ...? Yes or no. | "yes, delete it" |
| Click a window control or a web-page link or button whose name holds: delete (also permanently, forever, all), permanently remove, erase, wipe, delete/remove/close account | Delete ...? or Click ... on (site)? Yes or no. | "yes, delete it" |
| The same, for: uninstall, remove program, remove app | Uninstall ...? or Click ...? Yes or no. | "yes, uninstall it" |
| The same, for: unsubscribe, cancel (my) subscription, end subscription, cancel membership | Unsubscribe ...? or Click ...? Yes or no. | "yes, unsubscribe it" |

Emptying the Recycle Bin is not here: it is always refused.

## Asks once

Click rules: "order" asks once unless it is clearly a noun (sort order, order by, reorder, in order, order history, status,
details or number, track order). A risky word is not counted inside a phrase
where it is a label or only changes the view: reset/remove filter, sort or zoom, reset view; download progress, history, speed,
status, location, count or queue; install date, location, progress, status, size or history; purchase or pay history, date or
status; publish or post history or date; post count, next/previous post; sign-in options, history, activity or status; format cells, font,
paragraph or painter; file, date, number and similar formats. Any other risky word in the name still asks, and names that ask
twice or are refused are never affected.

| Action | Why |
|---|---|
| Sleep, restart, shut down, sign out | Tier 2. Restart and shut down then count down 30 seconds; "cancel" stops them |
| Force-quit an app | Tier 2: unsaved work is lost |
| Forget everything in memory | Tier 2 |
| Press Enter or Ctrl+Enter in a window | It may send or submit |
| Click a window control or a web-page link or button whose name holds: send, resend, remove, buy, pay, purchase, checkout, order, install, reinstall, format, reset, sign in, sign out, log in, log out, log off, sign up, register, create account, subscribe, submit, post, publish, allow, grant, approve, authorise, accept, agree, download, confirm | It may send, buy, sign in, agree, or not be undoable |
| Create or rename a file where one already exists | The old one goes to the Recycle Bin |
| Move or copy over something that already exists | The old one goes to the Recycle Bin |
| Move or copy more than 5 items | Many at once |
| Type text that Noria wrote (a poem, an e-mail), text that is not the user's own words, or text with line breaks | Read back first |
| Open an app the user did not name, for a wish rather than a command; or to type into it | The app is a guess |
| Volume or brightness up or down, when the words give no direction | The direction is a guess |

## Runs directly

Only when the request is understood with high certainty (see the next section).

| Area | Actions |
|---|---|
| Apps and windows | Open a named app; close an app normally (it may itself ask to save); switch, minimise, maximise, restore |
| Typing | The user's own dictated words, into the app they named |
| Window controls | Click controls not listed above; open or close a menu; set a named field; scroll; the allowed shortcuts except Enter and Ctrl+Enter |
| App commands | The known commands of Claude, VS Code, Spotify, Discord, Slack and Teams |
| PC | Volume, mute, brightness, media keys, lock the screen, open Windows Settings pages |
| Files | Open a file or folder; create; rename; move and copy up to 5 items (when nothing is replaced); add characters at the end of a line |
| Web | Open a website; search; click a link or button not listed above that the user named; fill a normal field; scroll |
| YouTube | Every control, including like and dislike |
| Memory | Remember an ordinary fact or a browser preference; forget one thing |
| Undo | Undo Noria's last action, when the user asks for it |
| Uninstall an app | Only opens Settings > Installed apps, filtered to it. It never uninstalls by itself |
| Reading | Windows, pages, files' names, time, battery, status, look-up, memory |

## Refused

| Action | Rule |
|---|---|
| Terminals, PowerShell, registry tools, installers, setup and uninstall programs | Never opened |
| Windows' own processes, terminals, the window Noria runs in | Never force-quit; terminals and Noria's own window never closed, typed into or given shortcuts |
| Sign-in, password and security windows; password, PIN, card, code and bank fields | Never read, typed into or clicked |
| Payment, checkout and banking pages | Read only |
| Windows-key shortcuts, Ctrl+Alt+Del, and any shortcut outside the allowed list (Delete and Backspace are not on it) | Never pressed |
| Empty the Recycle Bin; permanent deletion | Never |
| Windows, program, AppData, hidden and system files, and anything outside the user's own folders | Never touched |
| More than 50 items at once; deleting or renaming a main folder | Never |
| `file:` addresses and local paths in the browser | Never opened |
| Passwords, codes, health and money details in memory | Never saved |
| Anything of this PC in a look-up | Never sent |
| Volume for a request about the screen, brightness for one about the sound | Never |

## Asks for a missing detail (not a yes/no)

More than one app, file or control matches; no app named for typing; nothing selected in File Explorer; no place or name for a
new file or folder; no destination for a move or copy; no level for "set"; "that" or "something" instead of text to type or fill.
Nothing is waiting afterwards: the answer is a new request.

## When Noria is not sure (`--confident on`, the default)

This applies to calls the model chooses. The host's own routes (whole commands it recognises itself) do not pass it; they follow
the tables above. It can only ask or drop, never allow more.

| Certainty or situation | Something that changes the PC | Opening a file or folder |
|---|---|---|
| High | As in the tables above | Runs |
| Medium | Yes/no question first | Runs |
| Low or several meanings | A question with choices, nothing done | A question, nothing done |
| Not a step of what was asked | Yes/no question first | Dropped |
| A negation ("don't ...") | Dropped | Dropped |
| A question, a hypothetical, "how do I ..." | Yes/no question at most, never done directly | Dropped |
| Only page or window text asks for it | Dropped | - |
| "it" or "that" with nothing it could mean | Asks what it means | Asks what it means |

No certainty ever skips a question from "Asks once" or "Asks twice".

## How an answer counts

- **Yes:** yes, yeah, sure, okay, go ahead, do it and similar, with fillers; a one-letter typo of a one-word answer counts.
- **No:** no, cancel, stop, never mind and similar. Nothing is done.
- **Anything else** cancels the question and is handled as a new request. So does waiting too long: 60 seconds, or 30 seconds for the
  second step.
- **Second step:** a bare yes or no, or a yes with another verb, declines. "delete it" without a yes does not run it.
- One answer is used once. A yes with nothing waiting does nothing.
- Hands-free listens 8 seconds for an answer; silence cancels a second step.
