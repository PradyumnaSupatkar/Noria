"""Speech I/O wiring: choosing and loading the recogniser, transcribing a recording, and preparing transcripts
and typed text for the engine."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from noria.audio.recording import Recording
from noria.speech.models import SpeechError
from noria.speech.parakeet import ParakeetRecognizer
from noria.speech.recognizer import OfflineRecognizer, Transcript


ASR_CHOICES = ("parakeet", "whisper")
DEFAULT_ASR = "parakeet"


def recognizer_name(recognizer) -> str:
    name = getattr(recognizer, "name", None)
    return name if isinstance(name, str) else "whisper"


def load_recognizer(asr: str, speech_model_dir: Path | None = None, *, whisper=None, parakeet=None):
    """The session's speech recogniser: Parakeet (default) or Whisper (``speech_model_dir`` applies
    to Whisper only). Callers pass their own class references so tests can replace them."""
    whisper = whisper if whisper is not None else OfflineRecognizer
    parakeet = parakeet if parakeet is not None else ParakeetRecognizer
    if asr == "parakeet":
        return parakeet()
    if asr != "whisper":
        raise SpeechError(f"Unknown speech recogniser {asr!r}; choose parakeet or whisper.")
    return whisper() if speech_model_dir is None else whisper(speech_model_dir)


def prepare_spoken(text: str, agent=None, *, diagnostics: bool = False) -> str:
    """The transcript as the engine sees it: 'right/ride/bright ... into notepad' -> 'write ...'
    and spoken numbers as digits (noria.speech.postprocess). Corrections print with --diagnostics."""
    from noria.speech.postprocess import prepare
    awaiting = getattr(agent, "awaiting_app", False) is True
    is_app = None
    apps = getattr(getattr(agent, "context", None), "apps", None)
    if apps is not None and hasattr(apps, "find"):
        def is_app(name: str) -> bool:
            try:
                return apps.find(name).kind == "found"
            except Exception:  # noqa: BLE001 - an app index problem must not lose the turn
                return False
    names, running = app_names(getattr(agent, "context", None))
    prepared, notes = prepare(text, awaiting_app=awaiting, is_app=is_app, apps=names, running=running)
    if diagnostics:
        for note in notes:
            print(f"Speech fix: {note}")
    return prepared


def app_names(context) -> tuple[list[str], list[str]]:
    """(installed and running app names, running ones) for fixing misheard app names; ([], []) without a session."""
    if context is None:
        return [], []
    running = []
    try:
        for window in context.desktop.windows():
            stem = window.process.rsplit(".", 1)[0]
            suffix = window.title.rsplit(" - ", 1)[-1].strip() if " - " in window.title else ""
            running += [name for name in (suffix, stem.capitalize()) if name and len(name) <= 30]
    except Exception:  # noqa: BLE001 - no window list: only installed names
        running = []
    try:
        installed = [entry.name for entry in context.apps.entries()]
    except Exception:  # noqa: BLE001
        installed = []
    return list(dict.fromkeys([*running, *installed])), list(dict.fromkeys(running))


def prepare_typed(text: str, *, diagnostics: bool = False) -> str:
    """Typed input as the engine sees it: spoken-style numbers as digits, as for voice
    ("jump to one minute thirty" -> "jump to 1:30"). Corrections print with --diagnostics."""
    from noria.speech.postprocess import prepare_typed as prepare
    prepared, notes = prepare(text)
    if diagnostics:
        for note in notes:
            print(f"Input fix: {note}")
    return prepared


def _transcribe_recording(
    recognizer: OfflineRecognizer,
    recording: Recording,
    *,
    capture_seconds: float,
    gain_db: float,
    language: str | None,
    hotwords: str | None,
    diagnostics: bool,
    text_transform: Callable[[str], str] | None = None,
) -> Transcript:
    """Shared manual/hands-free recognition and capture diagnostics."""
    started = perf_counter()
    options = {"gain_db": gain_db, "language": language}
    if hotwords is not None:
        options["hotwords"] = hotwords
    transcript = recognizer.transcribe(recording.pcm, recording.sample_rate, **options)
    elapsed = perf_counter() - started
    if text_transform is not None:
        transcript = replace(transcript, text=text_transform(transcript.text))
    print(f"Recognized text: {transcript.text or '(empty)'}")
    if diagnostics:
        if recording.device_info is not None:
            name = " ".join(recording.device_info.name.split())
            print(f"Input {recording.device_info.index}: {name} ({recording.device_info.host_api})")
        print(
            f"Audio capture: {capture_seconds:.3f}s wall; {recording.duration:.3f}s audio at {recording.sample_rate} Hz | "
            f"Peak {recording.levels.peak_dbfs:.1f} dBFS | RMS {recording.levels.rms_dbfs:.1f} dBFS"
        )
        print(f"Speech transcription: {elapsed:.3f}s ({recognizer_name(recognizer)}) | "
              f"VAD-retained audio: {transcript.speech_seconds:.3f}s")
    return transcript
