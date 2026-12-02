"""Two-stage wake, for a user who ran ``noria calibrate-wake``.

Stage 1 (every frame): the keyword spotter with the default keyword and the spellings learned from the user's own takes,
or a short stretch of speech (under 1.5 s) between two pauses, so a phrase the spotter misses can still wake Noria.
Stage 2 (once per trigger): Noria wakes only if BOTH
  a) the window sounds like the user's own takes (spectral numbers per 10 ms, compared by dynamic time warping, under a
     cut-off computed from the takes themselves), and
  b) the speech recogniser hears the wake phrase's sound shape at the start of the window.
(a) runs first, so the recogniser only hears windows that already sound like the phrase. The window lives only in
memory; nothing is stored or sent anywhere.
"""

from collections import deque
from dataclasses import dataclass
from pathlib import Path
import re
from time import perf_counter

from .keyword import FRAME_SAMPLES, SAMPLE_RATE, WakeEvent
from .phrase import words

FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
PRE_ROLL = .3
MAX_SPEECH = 1.5            # A longer stretch of speech is not a wake phrase on its own (the keyword can still hit).
MIN_SPEECH = .25
PAUSE = .35                 # Silence that ends a stretch of speech.
QUIET_BEFORE = .3           # Silence a stretch of speech must follow.
SPEECH_PROBABILITY = .5
CUT_OFF_MARGIN = 1.35       # A new take is further from the templates than they are from each other.
TRIM = .1                   # Kept around the speech for the voice comparison.


# --- The sound shape of a phrase -----------------------------------------------------------------------------------

_SPELLING = (("qu", "kw"), ("ck", "k"), ("ph", "f"), ("x", "ks"), ("wh", "w"), ("th", "0"), ("sh", "1"), ("ch", "2"))
_VOWELS = "aeiouy"
_TAPS = frozenset("rdl")    # A tapped r is heard as d or l.


def _units(word: str) -> list[str]:
    """A word as consonant letters and vowel classes: F front (e, i, ay), R rounded (o, u, au, ow), O open (a).
    "Noria" -> n R r F O."""
    s = re.sub(r"[^a-z]", "", str(word).lower())
    for a, b in _SPELLING:
        s = s.replace(a, b)
    s = re.sub(r"c(?=[eiy])", "s", s).replace("c", "k")
    s = re.sub(r"(?<=[aeiouy])h(?![aeiouy])", "", s)                   # Norah, ah
    s = re.sub(r"(?<=[^aeiouyhj])j(?=[aeou])", "i", s)                 # Norja
    s = re.sub(r"(?<=[ao])w(?![aeiouy])", "u", s)                      # law, now
    s = re.sub(r"([^aeiouy])\1+", r"\1", s)
    s = re.sub(r"^y(?=[aeou])", "j", s)
    units: list[str] = []
    for match in re.finditer(r"[aeiouy]+|.", s):
        group = match.group()
        if group[0] not in _VOWELS:
            units.append(group)
            continue
        final = match.end() == len(s)
        # Two vowels, not one: ia, io, ya, eea; "ea" and "eo" only at the end of a word; ua.
        split = re.match(r"^((?:e*[iy]|ee+)[iy]*)([aou].*)$", group) or (re.match(r"^(e)([ao].*)$", group) if final else None) \
            or re.match(r"^(u)(a.*)$", group)
        for part in split.groups() if split else (group,):
            units.append("R" if re.search(r"[ou]", part) else "F" if re.search(r"[eiy]", part) else "O")
    return units


def _difference(heard: list[str], target: list[str], *, last: bool = False) -> int | None:
    """How far the heard units are from the target: 0 the same; 1 for each vowel of another class or tapped consonant
    (r, d, l), and for one extra sound after the phrase's ``last`` word ("Norian"); None when the shape differs (another
    consonant, a sound more or less)."""
    count = 0
    if last and len(heard) == len(target) + 1:
        heard, count = heard[:-1], 1
    if len(heard) != len(target):
        return None
    for position, (a, b) in enumerate(zip(heard, target)):
        if a == b:
            continue
        both_vowels = a in "FRO" and b in "FRO"
        if not both_vowels and not (position and a in _TAPS and b in _TAPS):
            return None
        count += 1
    return count


def matches(transcript: str, phrase: str) -> bool:
    """The transcript starts with the phrase's sounds, with at most one sound heard a little differently."""
    target = [_units(word) for word in words(phrase)]
    heard = [_units(word) for word in words(transcript)]
    if not target:
        return False
    joined = _difference(heard[0], sum(target, []), last=True) if heard else None  # "Heynoria"
    if joined is not None and joined <= 1:
        return True
    if len(heard) < len(target):
        return False
    differences = [_difference(a, b, last=i == len(target) - 1) for i, (a, b) in enumerate(zip(heard, target))]
    return None not in differences and sum(differences) <= 1


# --- The user's voice ----------------------------------------------------------------------------------------------

def _mel_bank(n: int = 40, nfft: int = 512):
    import numpy as np
    to_hz = lambda m: 700 * (10 ** (m / 2595) - 1)  # noqa: E731
    to_mel = lambda f: 2595 * np.log10(1 + f / 700)  # noqa: E731
    points = to_hz(np.linspace(to_mel(100), to_mel(7000), n + 2))
    bins = np.floor((nfft + 1) * points / SAMPLE_RATE).astype(int)
    bank = np.zeros((n, nfft // 2 + 1))
    for i in range(n):
        a, b, c = bins[i], bins[i + 1], bins[i + 2]
        bank[i, a:b] = (np.arange(a, b) - a) / max(1, b - a)
        bank[i, b:c] = (c - np.arange(b, c)) / max(1, c - b)
    return bank


_BANK = None


def features(samples):
    """Normalised MFCCs (13 per 10 ms) of the voiced part, or None when there is too little sound."""
    import numpy as np
    global _BANK
    x = np.asarray(samples, dtype=np.float64)
    if x.size < 800:
        return None
    if _BANK is None:
        _BANK = (_mel_bank(), np.cos(np.pi / 40 * (np.arange(40)[None, :] + .5) * np.arange(1, 14)[:, None]))
    bank, dct = _BANK
    x = np.append(x[0], x[1:] - .97 * x[:-1])
    frames = np.lib.stride_tricks.sliding_window_view(x, 400)[::160] * np.hamming(400)
    power = np.abs(np.fft.rfft(frames, 512)) ** 2
    energy = np.log(power.sum(1) + 1e-10)
    voiced = np.where(energy > energy.max() - 6)[0]      # Within ~26 dB of the loudest frame.
    if voiced.size < 5:
        return None
    mfcc = np.log(power[voiced[0]:voiced[-1] + 1] @ bank.T + 1e-10) @ dct.T
    return ((mfcc - mfcc.mean(0)) / (mfcc.std(0) + 1e-6)).astype(np.float32)


def dtw(template, window) -> float:
    """Distance per step between a template and the window's start (a command may follow the phrase)."""
    import numpy as np
    n, m = len(template), len(window)
    cost = np.sqrt(((template[:, None, :] - window[None, :, :]) ** 2).sum(-1))
    previous = np.full(m + 1, np.inf)
    previous[0] = 0.0
    for i in range(n):
        diagonal = np.minimum(previous[1:], previous[:-1]) + cost[i]
        total = np.cumsum(cost[i])
        # row[j] = min(diagonal[j], row[j-1] + cost[i, j]), without a Python loop.
        previous = np.concatenate(([np.inf], total + np.minimum.accumulate(diagonal - total)))
    normalised = previous[1:] / (n + np.arange(1, m + 1))
    start = min(max(0, n // 2 - 1), m - 1)  # A window under half the template's length still gets a (large) distance.
    return float(normalised[start:].min())


def distance(window, templates) -> float:
    """The smallest distance from a window's features to any template."""
    if window is None or not templates:
        return float("inf")
    return min(dtw(template, window) for template in templates)


def leave_one_out(templates) -> list[float]:
    """Each template's distance to the nearest other one."""
    return [distance(item, [other for j, other in enumerate(templates) if j != i]) for i, item in enumerate(templates)]


def cut_off(templates) -> float:
    """The accepted distance: the largest leave-one-out distance of the user's takes, with room for new ones."""
    return float(max(leave_one_out(templates)) * CUT_OFF_MARGIN)


def save_templates(path: Path, templates) -> Path:
    import numpy as np
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        np.savez(stream, **{f"t{i:02d}": item for i, item in enumerate(templates)})
    return path


def load_templates(path: Path) -> list:
    """The saved templates, or [] when there are none or the file is unreadable."""
    import numpy as np
    try:
        with np.load(path) as data:
            items = [data[key] for key in sorted(data.files)]
    except Exception:  # noqa: BLE001 - zip, pickle and value errors alike: not a template file
        return []
    if any(item.ndim != 2 or item.shape[1] != 13 or not np.isfinite(item).all() for item in items):
        return []
    return items


# --- Speech windows ------------------------------------------------------------------------------------------------

@dataclass
class Window:
    frames: list                # 512-sample float32 frames.
    speech: list                # Whether each frame is speech.

    @property
    def samples(self):
        import numpy as np
        return np.concatenate(self.frames) if self.frames else np.zeros(0, dtype=np.float32)

    def around_speech(self, before: float, after: float):
        """The speech in the window with at most this much before and after it."""
        marks = [i for i, speech in enumerate(self.speech) if speech]
        if not marks:
            return self.samples
        start = max(0, marks[0] - round(before / FRAME_SECONDS))
        return Window(self.frames[start:marks[-1] + 1 + round(after / FRAME_SECONDS)], []).samples

    @property
    def speech_samples(self):
        return self.around_speech(TRIM, TRIM)


def _speech_frames(samples, vad):
    """(frames, whether each is speech, the first and last frame of the longest stretch of speech or None)."""
    import numpy as np
    vad.reset()
    audio = np.asarray(samples, dtype=np.float32)
    frames = [audio[i:i + FRAME_SAMPLES] for i in range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES)]
    speech = [vad.probability(frame) >= SPEECH_PROBABILITY for frame in frames]
    runs: list[list[int]] = []
    for i, flag in enumerate(speech):
        if flag and runs and (i - runs[-1][1]) * FRAME_SECONDS <= PAUSE:
            runs[-1][1] = i
        elif flag:
            runs.append([i, i])
    longest = max(runs, key=lambda run: run[1] - run[0], default=None)
    if longest is None or (longest[1] + 1 - longest[0]) * FRAME_SECONDS < MIN_SPEECH:
        longest = None
    return frames, speech, longest


def speech_bounds(samples, vad) -> tuple[float, float] | None:
    """Where the longest stretch of speech starts and ends, in seconds, or None."""
    _frames, _speech, longest = _speech_frames(samples, vad)
    return longest and (longest[0] * FRAME_SECONDS, (longest[1] + 1) * FRAME_SECONDS)


def speech_window(samples, vad) -> Window | None:
    """The longest stretch of speech in a recorded take, cut as the detector cuts it, or None."""
    frames, speech, longest = _speech_frames(samples, vad)
    if longest is None:
        return None
    first, last = longest
    start, stop = max(0, first - round(PRE_ROLL / FRAME_SECONDS)), last + 1 + round(PAUSE / FRAME_SECONDS)
    return Window(frames[start:stop], speech[start:stop])


# --- The detector --------------------------------------------------------------------------------------------------

@dataclass
class Check:
    """One stage-2 decision (diagnostics and calibration)."""
    trigger: str                # "keyword" or "speech"
    woke: bool
    distance: float
    asked: bool                 # Whether the voice matched, so the recogniser was asked too.
    heard: str
    seconds: float
    window: Window | None = None
    end: float = 0.0            # Where the window ends, in seconds of audio heard since the last reset.


class TwoStageWake:
    """A drop-in wake detector (``feed`` / ``reset`` / ``phrase``)."""

    def __init__(self, keyword, vad, recognizer, templates, cutoff: float, on_check=None) -> None:
        self.keyword, self.vad, self.recognizer = keyword, vad, recognizer
        self.templates, self.cutoff, self.on_check = list(templates), float(cutoff), on_check
        self.phrase = keyword.phrase
        self._history: deque = deque(maxlen=round((PRE_ROLL + MAX_SPEECH + PAUSE + .3) / FRAME_SECONDS))
        self.reset()

    def reset(self) -> None:
        self._history.clear()
        self._run = 0                # Frames since the current stretch of speech began; 0 when there is none.
        self._quiet = 10 ** 6        # Non-speech frames in a row.
        self._samples = 0
        self.keyword.reset()
        self.vad.reset()

    def check(self, window: Window, trigger: str) -> Check:
        import numpy as np
        started = perf_counter()
        away = distance(features(window.speech_samples), self.templates)
        heard, woke = "", False
        if away <= self.cutoff:
            pcm = np.rint(np.clip(window.around_speech(PRE_ROLL, PAUSE), -1, 1) * 32767).astype(np.int16).tobytes()
            heard = self.recognizer.transcribe(pcm, SAMPLE_RATE, language="en").text
            woke = matches(heard, self.phrase)
        result = Check(trigger, woke, away, away <= self.cutoff, heard, perf_counter() - started, window,
                       self._samples / SAMPLE_RATE)
        if self.on_check is not None:
            self.on_check(result)
        return result

    def _last(self, seconds: float) -> Window:
        items = list(self._history)[-max(1, round(seconds / FRAME_SECONDS)):]
        return Window([frame for frame, _ in items], [speech for _, speech in items])

    def feed(self, frame) -> WakeEvent | None:
        import numpy as np
        frame = np.asarray(frame, dtype=np.float32)
        self._samples += frame.size
        speech = self.vad.probability(frame) >= SPEECH_PROBABILITY
        self._history.append((frame, speech))
        hit = self.keyword.feed(frame)
        if hit is not None:
            # From just before the keyword's first sound to now.
            length = hit.audio_seconds - hit.timestamps[0] if hit.timestamps else MAX_SPEECH
            window = self._last(min(max(length, MIN_SPEECH), MAX_SPEECH + PAUSE) + PRE_ROLL)
            if self.check(window, "keyword").woke:
                return self._wake()
        window = self._speech_ended(speech)
        if window is not None and self.check(window, "speech").woke:
            return self._wake()
        return None

    def _speech_ended(self, speech: bool) -> Window | None:
        """The window of a short stretch of speech that a pause has just ended, else None."""
        if not self._run:
            if speech and self._quiet * FRAME_SECONDS >= QUIET_BEFORE:
                self._run = 1
        else:
            self._run += 1
        self._quiet = 0 if speech else self._quiet + 1
        if not self._run or self._quiet * FRAME_SECONDS < PAUSE:
            return None
        seconds = (self._run - self._quiet) * FRAME_SECONDS
        window = self._last(self._run * FRAME_SECONDS + PRE_ROLL) if MIN_SPEECH <= seconds < MAX_SPEECH else None
        self._run = 0
        return window

    def _wake(self) -> WakeEvent:
        event = WakeEvent(self.phrase, self._samples / SAMPLE_RATE)
        self.reset()
        return event
