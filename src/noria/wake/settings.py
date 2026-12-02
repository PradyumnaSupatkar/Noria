"""The user's wake settings: the phrase, and what ``noria calibrate-wake`` chose for their voice and microphone.

Stored per user in %LOCALAPPDATA%\\Noria\\wake.json. No audio is ever stored here (the voice templates
beside it, wake-templates.npz, are spectral numbers); calibration recordings are kept only when the user asks, in their
own folder.
"""

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path

from ..paths import data_dir

DEFAULT_PHRASE = "Hey Noria"
# The default before the rename. A calibration saved for it was tuned to another phrase, so it is not applied to
# "Hey Noria": the defaults are used (with the same microphone) until `noria calibrate-wake` runs again.
LEGACY_PHRASE = "Hey Aqua"
DEFAULT_THRESHOLD = .25
DEFAULT_SCORE = 1.0
DEFAULT_TRAILING_BLANKS = 1


def noria_dir() -> Path:
    return data_dir()


def settings_path() -> Path:
    return noria_dir() / "wake.json"


def templates_path() -> Path:
    return noria_dir() / "wake-templates.npz"


@dataclass
class WakeSettings:
    phrase: str = DEFAULT_PHRASE
    variants: list[str] = field(default_factory=list)  # Also accepted, e.g. "hi noria" (chosen by calibration).
    threshold: float = DEFAULT_THRESHOLD
    score: float = DEFAULT_SCORE
    trailing_blanks: int = DEFAULT_TRAILING_BLANKS
    learned: list[str] = field(default_factory=list)   # Stage-1 spellings learned from the user's takes.
    voice_cutoff: float = 0.0      # The accepted voice distance (0 = no templates: the keyword alone wakes).
    device_name: str = ""          # The microphone calibration used ("" = the Windows default input).
    calibrated: str = ""           # ISO time of the last calibration ("" = never calibrated: built-in defaults).
    result: dict = field(default_factory=dict)  # Detections and false wakes before/after, for "show".

    @property
    def phrases(self) -> list[str]:
        return [self.phrase, *[variant for variant in self.variants if variant.casefold() != self.phrase.casefold()]]


def load(path: Path | None = None) -> WakeSettings:
    """The saved settings, or the defaults when there are none or the file is unreadable."""
    try:
        data = json.loads((path or settings_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return WakeSettings()
    if not isinstance(data, dict):
        return WakeSettings()
    known = {name: data[name] for name in WakeSettings.__dataclass_fields__ if name in data}
    try:
        settings = WakeSettings(**known)
        phrase = str(settings.phrase).strip() or DEFAULT_PHRASE
        variants = [str(variant).strip() for variant in settings.variants if str(variant).strip()][:8]
        learned = [" ".join(str(spelling).split()) for spelling in settings.learned if str(spelling).strip()][:16]
        cutoff = float(settings.voice_cutoff)
        threshold, score, blanks = float(settings.threshold), float(settings.score), int(settings.trailing_blanks)
    except (TypeError, ValueError):
        return WakeSettings()
    if phrase.casefold().split() == LEGACY_PHRASE.casefold().split():
        return WakeSettings(device_name=str(settings.device_name or ""))
    if not (0 < threshold <= 1 and 0 < score <= 10 and 0 <= blanks <= 4 and 0 <= cutoff < 10):
        return WakeSettings(phrase=phrase)
    return WakeSettings(phrase, variants, threshold, score, blanks, learned, cutoff, str(settings.device_name or ""),
                        str(settings.calibrated or ""), settings.result if isinstance(settings.result, dict) else {})


def save(settings: WakeSettings, path: Path | None = None) -> Path:
    target = path or settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".json.part")
    partial.write_text(json.dumps(asdict(settings), indent=1) + "\n", encoding="utf-8")
    partial.replace(target)
    return target
