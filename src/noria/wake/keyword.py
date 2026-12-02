"""Small CPU acoustic detector for the user's wake phrase (default "Hey Noria"), with local assets only."""

from dataclasses import dataclass
from math import isfinite
import os
from pathlib import Path
import tempfile

import numpy as np

from . import phrase as wake_phrase
from .models import WakeError, validate_model
from .privacy import configure_runtime

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512
WAKE_PHRASE = "Hey Noria"
WAKE_LABEL = "HEY_NORIA"
# Derived from the pinned SentencePiece model, then checked against tokens.txt.
# Fixed pieces avoid an extra sentencepiece dependency at runtime/setup.
WAKE_TOKENS = ("▁HE", "Y", "▁NO", "RI", "A")
KEYWORDS_PATH = Path(__file__).with_name("hey_noria.keywords")


@dataclass(frozen=True)
class WakeEvent:
    keyword: str
    audio_seconds: float
    timestamps: tuple[float, ...] = ()


ENCODER = "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
DECODER = "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
JOINER = "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx"


def make_spotter(path: Path, keywords_file: str | Path, *, threshold: float, score: float, trailing_blanks: int = 1,
                 threads: int = 1):
    """A sherpa-onnx keyword spotter on the CPU (also used by calibration)."""
    configure_runtime()
    import sherpa_onnx
    return sherpa_onnx.KeywordSpotter(
        tokens=str(path / "tokens.txt"), encoder=str(path / ENCODER), decoder=str(path / DECODER),
        joiner=str(path / JOINER), keywords_file=str(keywords_file),
        num_threads=threads, provider="cpu", sample_rate=SAMPLE_RATE,
        keywords_score=float(score), keywords_threshold=float(threshold),
        max_active_paths=4, num_trailing_blanks=int(trailing_blanks),
    )


class SherpaWakeDetector:
    """``phrase`` is what the user says to wake Noria (any words the model can spell); ``variants`` are other
    phrasings accepted as the same wake, and ``learned`` are spellings of it in the model's own pieces (calibration
    learns them), all reported as ``phrase``."""

    def __init__(self, model_dir: str | Path | None = None, *, threshold: float = .25, score: float = 1.0,
                 phrase: str = WAKE_PHRASE, variants=(), learned=(), trailing_blanks: int = 1):
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not isfinite(threshold) or not 0 < threshold <= 1:
            raise WakeError("Wake threshold must be finite and greater than 0 and at most 1.")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not isfinite(score) or not 0 <= score <= 10:
            raise WakeError("Wake score must be finite and between 0 and 10.")
        if isinstance(trailing_blanks, bool) or not isinstance(trailing_blanks, int) or not 0 <= trailing_blanks <= 4:
            raise WakeError("Wake trailing blanks must be a whole number from 0 to 4.")
        self.phrase = " ".join(wake_phrase.words(phrase)) or WAKE_PHRASE
        self.label = wake_phrase.label(self.phrase)
        extra = [variant for variant in variants if wake_phrase.label(variant) != self.label]
        path = validate_model(model_dir)
        generated = None
        try:
            vocabulary = {line.rsplit(maxsplit=1)[0] for line in (path / "tokens.txt").read_text(encoding="utf-8").splitlines() if line.strip()}
            if self.label == WAKE_LABEL and not extra and not learned:
                # The default phrase: the pinned definition, checked against the model's tokens.
                if not set(WAKE_TOKENS) <= vocabulary:
                    raise WakeError("The local model cannot encode the exact Hey Noria phrase.")
                if KEYWORDS_PATH.read_text(encoding="utf-8").strip() != " ".join(WAKE_TOKENS) + " @" + WAKE_LABEL:
                    raise WakeError("Noria's fixed Hey Noria keyword definition is missing or invalid.")
                keywords_file = KEYWORDS_PATH
            else:
                lines = wake_phrase.keyword_lines([self.phrase, *extra], path, self.label)
                lines += [f"{spelling} @{self.label}" for spelling in learned]
                if any(not set(line.rsplit(" @", 1)[0].split()) <= vocabulary for line in lines):
                    raise WakeError(f"The local model cannot encode the wake phrase {self.phrase!r}.")
                handle, generated = tempfile.mkstemp(prefix="noria-wake-", suffix=".keywords")
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write("\n".join(lines) + "\n")
                keywords_file = generated
            self._spotter = make_spotter(path, keywords_file, threshold=threshold, score=score,
                                         trailing_blanks=trailing_blanks)
            self._stream = self._spotter.create_stream()
            self._samples = 0
        except (ImportError, OSError, RuntimeError, ValueError, AssertionError) as exc:
            if isinstance(exc, WakeError):
                raise
            raise WakeError("Could not load the local wake detector; reinstall Noria's dependencies (pip install -e .) and check its model files.") from exc
        finally:
            if generated is not None:
                try:
                    os.unlink(generated)  # The spotter has read it.
                except OSError:
                    pass

    def feed(self, frame: np.ndarray) -> WakeEvent | None:
        try:
            samples = np.asarray(frame, dtype=np.float32)
        except (TypeError, ValueError, OverflowError) as exc:
            raise WakeError("Wake input must contain normalized mono audio samples.") from exc
        if samples.ndim != 1 or samples.size != FRAME_SAMPLES or not np.isfinite(samples).all() or np.max(np.abs(samples)) > 1:
            raise WakeError("Wake input must be one 512-sample mono float32 frame at 16 kHz, within [-1, 1].")
        try:
            self._samples += samples.size
            self._stream.accept_waveform(SAMPLE_RATE, samples)
            while self._spotter.is_ready(self._stream):
                self._spotter.decode_stream(self._stream)
                result = self._spotter.get_result(self._stream)
                if not result:
                    continue
                if result != self.label:
                    self.reset()
                    raise WakeError(f"The wake detector returned a keyword other than {self.phrase}.")
                timestamps = tuple(float(value) for value in self._spotter.timestamps(self._stream))
                event = WakeEvent(self.phrase, self._samples / SAMPLE_RATE, timestamps)
                self.reset()
                return event
            return None
        except (OSError, RuntimeError, ValueError, TypeError, AssertionError) as exc:
            if isinstance(exc, WakeError):
                raise
            raise WakeError("The local wake detector could not process this audio frame.") from exc

    def reset(self) -> None:
        """Discard acoustic state without reloading any model weights."""
        try:
            self._spotter.reset_stream(self._stream)
            self._stream = self._spotter.create_stream()
            self._samples = 0
        except (OSError, RuntimeError, ValueError, AssertionError) as exc:
            raise WakeError("Could not reset the local wake detector safely.") from exc
