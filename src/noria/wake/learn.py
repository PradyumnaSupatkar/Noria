"""What ``noria calibrate-wake`` learns from the user's own takes of the wake phrase.

Each take is decoded with the keyword model's own recogniser: what it hears is how this user's phrase is spelled for
that model. A spelling that also fires on the built-in confusable phrases (spoken by the local Kokoro voices) is dropped;
the rest become extra stage-1 keywords. The takes' spectral features become the voice templates of stage 2.
"""

from dataclasses import dataclass
import os
import tempfile

from . import phrase as wake_phrase
from . import verify
from .keyword import DECODER, ENCODER, JOINER, SAMPLE_RATE, make_spotter
from .models import WakeError
from .privacy import configure_runtime

# Everyday phrases that must never count as the wake phrase. One that has the sound shape of the user's own wake phrase
# is skipped.
CONFUSABLES = ("Hey Siri", "Hey Nora", "Hey Nadia", "Hey Maria", "Hey Claudia", "Hey Google", "Hey there", "Hey you",
               "Hey, are you ready?", "Hey, not you.", "Hey, no audio.", "No audio.", "Is there no audio?", "An audio file.",
               "I want to hear the audio.", "No idea.", "You know, yeah.", "Norway is cold.", "No, do you want it?")
CONFUSABLE_VOICES = ("af_heart", "am_puck", "bf_emma", "bm_george")
MIN_PIECES = 3               # A shorter spelling ("HEY") would fire on ordinary talk.
MIN_TEMPLATES = 4


@dataclass
class Learned:
    spellings: list[str]         # Stage-1 keywords, as pieces of the keyword model.
    dropped: list[str]           # Spellings that fire on a confusable phrase (or could not be checked).
    templates: list
    cutoff: float


def recogniser(path):
    """The keyword model as a plain streaming recogniser: what it hears, in its own pieces."""
    configure_runtime()
    import sherpa_onnx
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(path / "tokens.txt"), encoder=str(path / ENCODER), decoder=str(path / DECODER),
        joiner=str(path / JOINER), num_threads=1, provider="cpu", decoding_method="modified_beam_search", max_active_paths=8)


def heard_pieces(model, samples) -> tuple[str, ...]:
    import numpy as np
    quiet = np.zeros(SAMPLE_RATE // 2, dtype=np.float32)
    stream = model.create_stream()
    stream.accept_waveform(SAMPLE_RATE, np.concatenate([np.asarray(samples, dtype=np.float32), quiet]))
    stream.input_finished()
    while model.is_ready(stream):
        model.decode_stream(stream)
    return tuple(str(piece).replace(" ", "▁") for piece in model.tokens(stream))  # It reports a space for "▁".


def spellings(takes, path, phrase: str, *, model=None) -> list[str]:
    """The different ways the keyword model hears the takes, without the default keyword itself."""
    model = recogniser(path) if model is None else model
    default = " ".join(wake_phrase.tokens(phrase, path))
    out: list[str] = []
    for take in takes:
        pieces = heard_pieces(model, take)
        text = " ".join(pieces)
        if len(pieces) >= MIN_PIECES and pieces[0].startswith("▁") and text != default and text not in out:
            out.append(text)
    return out


def confusable_clips(phrase: str, voices=CONFUSABLE_VOICES) -> list:
    """The confusable phrases as 16 kHz audio from the local voices; [] when Kokoro is not installed."""
    import numpy as np
    from noria.voice.engines import KokoroEngine, VoiceError
    clips = []
    try:
        for voice in voices:
            engine = KokoroEngine(voice=voice)
            for text in CONFUSABLES:
                if verify.matches(text, phrase):
                    continue
                audio = np.asarray(engine.synthesize(text), dtype=np.float32)
                count = int(len(audio) * SAMPLE_RATE / engine.sample_rate)
                audio = np.interp(np.arange(count) * engine.sample_rate / SAMPLE_RATE, np.arange(len(audio)), audio) * .5
                clips.append(np.concatenate([np.zeros(SAMPLE_RATE // 2), audio, np.zeros(SAMPLE_RATE)]).astype(np.float32))
    except VoiceError:
        return []
    return clips


def fires(spotter, keyword: str, audio) -> bool:
    import numpy as np
    stream = spotter.create_stream(keyword)
    for start in range(0, len(audio), SAMPLE_RATE // 2):
        stream.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(audio[start:start + SAMPLE_RATE // 2]))
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            if spotter.get_result(stream):
                return True
    return False


def without_confusables(candidates, clips, path, phrase: str, *, threshold: float, score: float,
                        trailing_blanks: int) -> tuple[list[str], list[str]]:
    """(spellings to keep, spellings that fire on a confusable phrase)."""
    if not candidates:
        return [], []
    if not clips:
        return [], list(candidates)  # Not checked, so not used; the speech trigger still works.
    name = wake_phrase.label(phrase)
    handle, keywords_file = tempfile.mkstemp(prefix="noria-wake-learn-", suffix=".keywords")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("\n".join(wake_phrase.keyword_lines([phrase], path, name)) + "\n")
        spotter = make_spotter(path, keywords_file, threshold=threshold, score=score, trailing_blanks=trailing_blanks)
    finally:
        try:
            os.unlink(keywords_file)
        except OSError:
            pass
    keep, dropped = [], []
    for spelling in candidates:
        bad = any(fires(spotter, f"{spelling} :{score:g} @{name}", clip) for clip in clips)
        (dropped if bad else keep).append(spelling)
    return keep, dropped


def learn(takes, vad, path, phrase: str, *, threshold: float, score: float, trailing_blanks: int) -> Learned:
    """Spellings, templates and the cut-off from the learning takes (16 kHz float32)."""
    windows = [window for window in (verify.speech_window(take, vad) for take in takes) if window is not None]
    templates = [item for item in (verify.features(window.speech_samples) for window in windows) if item is not None]
    if len(templates) < MIN_TEMPLATES:
        raise WakeError(f"Speech was found in only {len(templates)} of {len(takes)} takes. Check the microphone level, then "
                        "run the calibration again.")
    candidates = spellings([window.samples for window in windows], path, phrase)
    keep, dropped = without_confusables(candidates, confusable_clips(phrase) if candidates else [], path, phrase,
                                        threshold=threshold, score=score, trailing_blanks=trailing_blanks)
    return Learned(keep, dropped, templates, verify.cut_off(templates))
