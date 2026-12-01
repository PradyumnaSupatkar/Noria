"""Any wake phrase, written as the keyword spotter's tokens, and the phrase variants calibration tries.

The pinned keyword-spotting model ships its SentencePiece (unigram) model, bpe.model. It is read here with a few
lines of protobuf parsing, and a phrase is split into the most probable pieces exactly as SentencePiece would
("Hey Noria" -> ▁HE Y ▁NO RI A), so no extra dependency is needed and the product can be renamed freely.
"""

from functools import lru_cache
from pathlib import Path
import re
import struct

from .models import WakeError

_WORD = re.compile(r"[A-Za-z']+")
_GREETINGS = {"hey": ("hi",), "hi": ("hey",), "hay": ("hey", "hi"), "ok": ("okay",), "okay": ("ok",)}
# Spellings that sound the same, for a name the model knows poorly ("noria" -> "norya", "quinn" -> "kwinn").
_RESPELL = ((r"(?<=[^aeiou])ia$", "ya"), (r"qu", "kw"), (r"ph", "f"), (r"x", "ks"), (r"c(?=[aou])", "k"), (r"ck", "k"))


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def _skip(data: bytes, at: int, wire: int) -> int:
    if wire == 0:
        return _varint(data, at)[1]
    if wire == 1:
        return at + 8
    if wire == 2:
        size, at = _varint(data, at)
        return at + size
    if wire == 5:
        return at + 4
    raise ValueError(f"unsupported protobuf wire type {wire}")


@lru_cache(maxsize=4)
def _pieces(path: str) -> dict[str, float]:
    """Normal pieces and their log probabilities from a SentencePiece ModelProto (field 1: pieces)."""
    data = Path(path).read_bytes()
    pieces, at = {}, 0
    while at < len(data):
        key, at = _varint(data, at)
        if key >> 3 != 1 or key & 7 != 2:
            at = _skip(data, at, key & 7)
            continue
        size, at = _varint(data, at)
        body, at = data[at:at + size], at + size
        piece, score, kind, inner = None, 0.0, 1, 0
        while inner < len(body):
            field, inner = _varint(body, inner)
            if field == (1 << 3) | 2:
                length, inner = _varint(body, inner)
                piece, inner = body[inner:inner + length].decode("utf-8"), inner + length
            elif field == (2 << 3) | 5:
                score, inner = struct.unpack("<f", body[inner:inner + 4])[0], inner + 4
            elif field == (3 << 3):
                kind, inner = _varint(body, inner)
            else:
                inner = _skip(body, inner, field & 7)
        if piece and kind == 1:
            pieces[piece] = score
    if not pieces:
        raise ValueError("no pieces")
    return pieces


def words(phrase: str) -> list[str]:
    return _WORD.findall(str(phrase))


def tokens(phrase: str, model_dir: Path) -> tuple[str, ...]:
    """The phrase as the model's pieces (Viterbi over the unigram scores, as SentencePiece encodes)."""
    spoken = words(phrase)
    if not spoken:
        raise WakeError("The wake phrase needs at least one word of letters.")
    try:
        pieces = _pieces(str(Path(model_dir) / "bpe.model"))
    except (OSError, ValueError, IndexError, struct.error) as exc:
        raise WakeError("Could not read the wake model's bpe.model to spell the wake phrase.") from exc
    text = "".join("▁" + word.upper() for word in spoken)
    longest = max(map(len, pieces))
    best: list[tuple[float, int]] = [(0.0, 0)] + [(float("-inf"), 0)] * len(text)
    for end in range(1, len(text) + 1):
        for start in range(max(0, end - longest), end):
            score = pieces.get(text[start:end])
            if score is not None and best[start][0] + score > best[end][0]:
                best[end] = (best[start][0] + score, start)
    if best[-1][0] == float("-inf"):
        raise WakeError(f"The wake model cannot spell {phrase!r}; use plain English letters.")
    out, end = [], len(text)
    while end:
        start = best[end][1]
        out.append(text[start:end])
        end = start
    return tuple(reversed(out))


def label(phrase: str) -> str:
    """"Hey Noria" -> "HEY_NORIA": the name the spotter reports for the phrase and all its variants."""
    return "_".join(word.upper() for word in words(phrase))


def keyword_lines(phrases, model_dir: Path, name: str) -> list[str]:
    """One keywords-file line per phrase, all reporting ``name``."""
    lines = []
    for phrase in phrases:
        line = " ".join(tokens(phrase, model_dir)) + " @" + name
        if line not in lines:
            lines.append(line)
    return lines


def variants(phrase: str) -> list[str]:
    """Other ways the same phrase is said or heard: the greeting swapped ("hi noria"), the name respelt the way it
    sounds ("hey norya"), and both. Calibration keeps only those that help on the user's own recordings."""
    spoken = [word.casefold() for word in words(phrase)]
    if not spoken:
        return []
    greetings = [spoken]
    if len(spoken) > 1 and spoken[0] in _GREETINGS:
        greetings += [[other, *spoken[1:]] for other in _GREETINGS[spoken[0]]]
    respelt = spoken[-1]
    for pattern, replacement in _RESPELL:
        respelt = re.sub(pattern, replacement, respelt)
    out = []
    for words_ in greetings:
        for name in dict.fromkeys((words_[-1], respelt)):
            candidate = " ".join([*words_[:-1], name])
            if candidate != " ".join(spoken) and candidate not in out:
                out.append(candidate)
    return out


def leading_pattern(phrases) -> re.Pattern:
    """A transcript's leading wake phrase ("Hey Noria, open Chrome" -> strip "Hey Noria,"); the last word alone
    also counts ("Noria, ..."), so a greeting the recogniser dropped does not leak into the command."""
    alternatives = []
    for phrase in phrases:
        spoken = [re.escape(word) for word in words(phrase)]
        if not spoken:
            continue
        lead = "".join(word + r"[\s,]+" for word in spoken[:-1])
        alternatives.append(f"(?:{lead})?{spoken[-1]}" if lead else spoken[-1])
    body = "|".join(dict.fromkeys(alternatives)) or r"(?!)"
    return re.compile(rf"^(?:{body})\b[\s,.!?:;-]*", re.IGNORECASE)


def spoken_pattern(phrases) -> re.Pattern:
    """The whole phrase anywhere in a sentence Noria is about to say (never spoken, so Noria cannot wake itself)."""
    alternatives = [r"\W{0,3}".join(re.escape(word) for word in words(phrase)) for phrase in phrases]
    body = "|".join(dict.fromkeys(alternative for alternative in alternatives if alternative)) or r"(?!)"
    return re.compile(rf"\b(?:{body})\b", re.IGNORECASE)
