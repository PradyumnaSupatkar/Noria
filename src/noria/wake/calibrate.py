"""``noria calibrate-wake``: tune the wake detector to this user's voice, microphone and room.

1. The microphone: choose the input, check its level (too quiet, clipping, noisy) and the audio path (native rate ->
   16 kHz mono float for the wake detector and VAD -> 16 kHz int16 for speech recognition, with no gain).
2. Record the wake phrase about 8 times, naturally and at different volumes, and about 30 s of normal background.
3. Offline sweep of the keyword threshold, boost score, trailing blanks and phrase variants ("hi noria", "hey norya")
   on those recordings. The most sensitive setting with 0 false wakes on the background and at least 7 of 8
   detections is saved for this user (%LOCALAPPDATA%\\Noria\\wake.json).

Recordings stay in memory and are gone when calibration ends, unless the user chooses to keep them (16 kHz WAV
files in their own %LOCALAPPDATA%\\Noria\\wake-recordings folder, which ``--from`` can sweep again). Nothing is sent
anywhere. ``--check`` is the live check afterwards: wake attempts, then minutes of background with no false wakes.
"""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import math
import os
from pathlib import Path
import sys
import tempfile
import time
import wave

from . import phrase as wake_phrase
from . import settings as wake_settings
from .models import WakeError, validate_model

SAMPLE_RATE = 16000
FRAME = 512
TAKE_SECONDS = 3.5
THRESHOLDS = (.05, .1, .15, .2, .25, .3, .35, .45)
SCORES = (.5, 1.0, 1.5, 2.0)
TRAILING_BLANKS = (1, 2)
FALSE_LIMIT = 3              # Stop counting a setting's false wakes here: it has failed either way.
HINTS = ("naturally", "naturally, a little quieter", "naturally, a little louder", "quickly",
         "slowly", "quietly", "from a bit further away", "naturally, from where you usually sit")
QUIET_DBFS = -42.0           # Louder 20 ms frames of speech below this: too quiet for reliable wakes.
LOW_PEAK_DBFS = -24.0        # The wake phrase said normally peaks below this: the Windows input volume is low
                             # (live: 13 % gave very quiet takes and most missed wakes; about 85 % is normal).
CLIP_DBFS = -1.0
LOW_VOLUME = ("Your microphone volume looks low (Windows input volume). Raise it in Settings > System > Sound > "
              "Input, then try again.")
SOUND_SETTINGS = "ms-settings:sound"


def low_volume(peak_dbfs: float, speech_dbfs: float) -> bool:
    """The phrase, said at a normal volume, peaks too low: the input volume, not the voice, is the problem."""
    return peak_dbfs < LOW_PEAK_DBFS or speech_dbfs < QUIET_DBFS


def offer_sound_settings(console) -> None:
    """Offer to open Settings > System > Sound (its Input section holds the microphone volume)."""
    print(f"  {LOW_VOLUME}")
    if console.ask("  Open that Settings page now? [Y/n] ").casefold() in {"", "y", "yes"} and console.interactive:
        try:
            os.startfile(SOUND_SETTINGS)  # noqa: S606 - a fixed Windows Settings URI
            print("  Opened Settings > System > Sound. Raise the input volume under Input, then come back here.")
        except (AttributeError, OSError):
            print("  Could not open Settings; open Settings > System > Sound > Input yourself.")


def _db(value: float) -> float:
    return 20 * math.log10(value) if value > 0 else -120.0


@dataclass(frozen=True)
class Result:
    threshold: float
    score: float
    trailing_blanks: int
    variants: tuple[str, ...]
    detected: int
    takes: int
    false_wakes: int           # On the background recording (counting stops at FALSE_LIMIT).

    @property
    def label(self) -> str:
        extra = f" + {', '.join(self.variants)}" if self.variants else ""
        return (f"threshold {self.threshold:g}, boost {self.score:g}, trailing blanks {self.trailing_blanks}"
                f"{extra}")


# --- The offline sweep -------------------------------------------------------------------------------------------

def _stream_keywords(lines: list[str], score: float) -> str:
    """Per-stream keywords (sherpa honours a per-keyword boost here, but not a threshold: that is per spotter)."""
    return "/".join(line.replace(" @", f" :{score:g} @", 1) for line in lines)


def _hits(spotter, keywords: str, audio, limit: int) -> int:
    import numpy as np
    stream = spotter.create_stream(keywords)
    count = 0
    for start in range(0, len(audio), SAMPLE_RATE // 2):
        stream.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(audio[start:start + SAMPLE_RATE // 2]))
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            if spotter.get_result(stream):
                count += 1
                spotter.reset_stream(stream)
                if count >= limit:
                    return count
    return count


def _sweep_job(job) -> list[Result]:
    """One spotter (threshold and trailing blanks are per spotter), every boost score and variant set."""
    model_dir, phrase, threshold, blanks, configs, takes, background, need = job
    from .keyword import make_spotter
    path = Path(model_dir)
    label = wake_phrase.label(phrase)
    handle, keywords_file = tempfile.mkstemp(prefix="noria-wake-sweep-", suffix=".keywords")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("\n".join(wake_phrase.keyword_lines([phrase], path, label)) + "\n")
        spotter = make_spotter(path, keywords_file, threshold=threshold, score=1.0, trailing_blanks=blanks)
    finally:
        try:
            os.unlink(keywords_file)
        except OSError:
            pass
    results = []
    for score, variants in configs:
        keywords = _stream_keywords(wake_phrase.keyword_lines([phrase, *variants], path, label), score)
        detected = sum(_hits(spotter, keywords, take, 1) > 0 for take in takes)
        # A setting that misses too many takes has failed already; its background is not worth decoding (except the
        # built-in default's, reported as "before").
        default = (threshold, score, blanks, tuple(variants)) == (
            wake_settings.DEFAULT_THRESHOLD, wake_settings.DEFAULT_SCORE, wake_settings.DEFAULT_TRAILING_BLANKS, ())
        false_wakes = _hits(spotter, keywords, background, FALSE_LIMIT) if detected >= need or default else FALSE_LIMIT
        results.append(Result(threshold, score, blanks, tuple(variants), detected, len(takes), false_wakes))
    return results


def needed(takes: int) -> int:
    """At least 7 of 8 (the same share for another number of takes)."""
    return max(1, math.ceil(takes * 7 / 8))


def variant_sets(phrase: str, extra=()) -> list[tuple[str, ...]]:
    candidates = list(dict.fromkeys([*extra, *wake_phrase.variants(phrase)]))[:3]
    sets = [()] + [(candidate,) for candidate in candidates]
    if len(candidates) > 1:
        sets.append(tuple(candidates))
    return sets


def sweep(takes, background, *, phrase: str, model_dir=None, extra_variants=(), workers: int | None = None,
          progress=None) -> list[Result]:
    """Every setting on the recordings (16 kHz float32). Padded takes: each is decoded in a fresh stream."""
    path = validate_model(model_dir)
    for candidate in [phrase, *extra_variants]:
        wake_phrase.tokens(candidate, path)  # A clear error now, not in a worker.
    need = needed(len(takes))
    configs = [(score, variants) for score in SCORES for variants in variant_sets(phrase, extra_variants)]
    jobs = [(str(path), phrase, threshold, blanks, configs, takes, background, need)
            for threshold in THRESHOLDS for blanks in TRAILING_BLANKS]
    workers = workers or max(1, min(len(jobs), (os.cpu_count() or 2) - 2, 12))
    results: list[Result] = []
    if workers == 1:
        for done, job in enumerate(jobs, 1):
            results += _sweep_job(job)
            if progress:
                progress(done, len(jobs))
        return results
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for done, batch in enumerate(pool.map(_sweep_job, jobs), 1):
            results += batch
            if progress:
                progress(done, len(jobs))
    return results


def default_result(results: list[Result]) -> Result | None:
    """The settings before calibration: the phrase alone, threshold 0.25, boost 1, one trailing blank."""
    for result in results:
        if (result.threshold, result.score, result.trailing_blanks, result.variants) == (
                wake_settings.DEFAULT_THRESHOLD, wake_settings.DEFAULT_SCORE, wake_settings.DEFAULT_TRAILING_BLANKS, ()):
            return result
    return None


def choose(results: list[Result]) -> Result | None:
    """The most sensitive setting with no false wake and at least 7 of 8 detections: most detections first, then
    the lowest threshold, then more accepted variants; ties keep the boost nearest 1 and fewer trailing blanks
    (a quicker wake)."""
    eligible = [result for result in results if result.false_wakes == 0 and result.detected >= needed(result.takes)]
    if not eligible:
        return None
    return min(eligible, key=lambda r: (-r.detected, r.threshold, -len(r.variants), abs(r.score - 1), r.trailing_blanks))


# --- Recordings ----------------------------------------------------------------------------------------------------

def pad(take, room):
    """A take with half a second of the room before and a second after, so the detector sees a natural start and
    has the trailing silence it needs to report the phrase."""
    import numpy as np
    room = np.asarray(room, dtype=np.float32)
    if room.size < SAMPLE_RATE * 1.5:
        room = np.zeros(int(SAMPLE_RATE * 1.5), dtype=np.float32) if room.size == 0 else np.resize(room, int(SAMPLE_RATE * 1.5))
    return np.concatenate([room[:SAMPLE_RATE // 2], np.asarray(take, dtype=np.float32), room[SAMPLE_RATE // 2:int(SAMPLE_RATE * 1.5)]])


def write_wav(path: Path, samples) -> None:
    import numpy as np
    pcm = np.rint(np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)


def read_wav(path: Path):
    import numpy as np
    with wave.open(str(path), "rb") as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2 or source.getframerate() != SAMPLE_RATE:
            raise WakeError(f"{path.name} is not 16 kHz 16-bit mono.")
        return np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768


def save_recordings(folder: Path, room, takes, background) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    write_wav(folder / "room.wav", room)
    for number, take in enumerate(takes, 1):
        write_wav(folder / f"take-{number:02d}.wav", take)
    write_wav(folder / "background.wav", background)
    return folder


def load_recordings(folder: Path):
    folder = Path(folder)
    takes = [read_wav(path) for path in sorted(folder.glob("take-*.wav"))]
    if not takes or not (folder / "background.wav").is_file():
        raise WakeError(f"{folder} has no take-NN.wav and background.wav recordings from calibrate-wake.")
    room = read_wav(folder / "room.wav") if (folder / "room.wav").is_file() else None
    return room, takes, read_wav(folder / "background.wav")


# --- The microphone ------------------------------------------------------------------------------------------------

class _Console:
    """Prompts: Enter to go on when a person is at the keyboard; otherwise short timed pauses."""

    def __init__(self) -> None:
        self.interactive = sys.stdin is not None and sys.stdin.isatty()

    def wait(self, text: str) -> None:
        if self.interactive:
            input(f"{text} Press Enter, then speak. ")
        else:
            print(text, flush=True)
            time.sleep(1.5)

    def ask(self, text: str, default: str = "") -> str:
        if not self.interactive:
            return default
        try:
            return input(text).strip()
        except EOFError:
            return default


def _frame_rms(samples, size: int = 320):
    import numpy as np
    usable = len(samples) // size * size
    if not usable:
        return np.zeros(1)
    return np.sqrt(np.mean(np.square(samples[:usable].reshape(-1, size), dtype=np.float64), axis=1))


class _Recorder:
    """One open microphone; native int16 blocks are kept beside the 16 kHz frames to check the audio path."""

    def __init__(self, device) -> None:
        from noria.audio.streaming import MicrophoneStream
        self._native: list = []
        self._keep_native = False
        self.microphone = MicrophoneStream(device=device, on_native_audio=self._observe)

    def _observe(self, pcm: bytes, _rate: int) -> None:
        if self._keep_native:
            self._native.append(pcm)

    def __enter__(self):
        self.microphone.__enter__()
        self.microphone.pause()
        return self

    def __exit__(self, *exc) -> None:
        self.microphone.__exit__(*exc)

    def record(self, seconds: float, *, native: bool = False, on_frame=None):
        """``seconds`` of 16 kHz mono float32 (the exact frames the wake detector and VAD receive)."""
        import numpy as np
        self._native, self._keep_native = [], native
        self.microphone.resume()
        frames, wanted, lost = [], int(seconds * SAMPLE_RATE), 0.0
        try:
            while len(frames) * FRAME < wanted:
                frame = self.microphone.read_frame(timeout=.2)
                if self.microphone.take_gap() is not None:
                    lost += self.microphone.take_gap_seconds() or .02
                if frame is not None:
                    frames.append(frame)
                    if on_frame is not None:
                        on_frame(frame, len(frames) * FRAME / SAMPLE_RATE)
        finally:
            self.microphone.pause()
            self._keep_native = False
        if lost:
            print(f"  (about {lost * 1000:.0f} ms of audio was lost by the microphone driver during this recording)")
        audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
        native_pcm = np.frombuffer(b"".join(self._native), dtype=np.int16) if native else None
        return audio, native_pcm


def choose_device(console: _Console, device: int | None, saved_name: str = "") -> int | None:
    from noria.audio.devices import list_devices
    inputs = list_devices()
    default = next((item for item in inputs if item.is_default_input), None)
    shown = [item for item in inputs if default is None or item.host_api == default.host_api]
    if device is None and saved_name:
        device = next((item.index for item in shown if item.name == saved_name), None)
    print("Microphones:")
    for item in shown:
        marks = [mark for mark, on in (("Windows default", item.is_default_input), ("calibrated", item.name == saved_name)) if on]
        print(f"  {item.index:>2}: {' '.join(item.name.split())}" + (f"  ({', '.join(marks)})" if marks else ""))
    current = device if device is not None else (default.index if default else None)
    answer = console.ask(f"Microphone number [Enter = {current}]: ")
    if answer:
        try:
            chosen = int(answer)
        except ValueError:
            chosen = None
        if chosen is None or chosen not in {item.index for item in inputs}:
            print(f"No microphone {answer!r}; using {current}.")
        else:
            current = chosen
    return current


def level_check(recorder: _Recorder, console: _Console, phrase: str) -> dict:
    """Room noise, speech level and clipping, and the audio path compared stage by stage."""
    import numpy as np
    console.wait("Level check, part 1: stay quiet for 3 seconds.")
    room, room_native = recorder.record(3.0, native=True)
    console.wait(f'Level check, part 2: say "{phrase}, what time is it?" at your normal volume.')
    speech, native = recorder.record(4.0, native=True)
    rate = recorder.microphone.native_sample_rate
    room_rms = float(np.sqrt(np.mean(np.square(room[SAMPLE_RATE // 2:], dtype=np.float64)))) if room.size else 0.0
    loud = float(np.percentile(_frame_rms(speech), 90))
    peak = float(np.max(np.abs(native))) / 32768 if native is not None and native.size else 0.0
    clipped = int(np.sum(np.abs(native.astype(np.int32)) >= 32767)) if native is not None and native.size else 0
    # The audio path: native int16 -> 16 kHz float (wake, VAD) -> 16 kHz int16 (speech recognition, gain 0 dB).
    native_float = native.astype(np.float32) / 32768 if native is not None and native.size else np.zeros(1)
    level_native = _db(float(np.sqrt(np.mean(np.square(native_float, dtype=np.float64)))))
    level_16k = _db(float(np.sqrt(np.mean(np.square(speech, dtype=np.float64)))))
    asr = np.rint(np.clip(speech, -1, 1) * 32768).clip(-32768, 32767).astype(np.int16).astype(np.float32) / 32768
    level_asr = _db(float(np.sqrt(np.mean(np.square(asr, dtype=np.float64)))))
    expected = 4.0 * rate
    report = {
        "device": " ".join(recorder.microphone.device_info.name.split()), "native_rate": rate,
        "room_dbfs": round(_db(room_rms), 1), "speech_dbfs": round(_db(loud), 1), "peak_dbfs": round(_db(peak), 1),
        "clipped": clipped, "snr_db": round(_db(loud) - _db(room_rms), 1),
        "native_to_16k_db": round(level_16k - level_native, 2), "16k_to_asr_db": round(level_asr - level_16k, 2),
        "native_seconds": round((native.size if native is not None else 0) / rate, 3) if rate else 0,
        "rate_ok": native is not None and abs(native.size - expected) <= .03 * expected,
        "frames_ok": abs(speech.size - 4.0 * SAMPLE_RATE) < FRAME,
    }
    warnings = []
    report["low_volume"] = low_volume(report["peak_dbfs"], report["speech_dbfs"])
    if report["low_volume"]:
        warnings.append(f"The phrase peaked at only {report['peak_dbfs']:.0f} dBFS "
                        f"(louder frames {report['speech_dbfs']:.0f} dBFS).")
    if clipped or report["peak_dbfs"] > CLIP_DBFS:
        warnings.append(f"The microphone is clipping ({clipped} samples at full scale): lower its level in Windows "
                        "Sound settings.")
    if report["snr_db"] < 15:
        warnings.append(f"The room is noisy compared with your voice ({report['snr_db']:.0f} dB apart).")
    if abs(report["native_to_16k_db"]) > 1 or abs(report["16k_to_asr_db"]) > .5 or not report["rate_ok"] or not report["frames_ok"]:
        warnings.append("The audio path changed the level or the rate unexpectedly (see the numbers above).")
    report["warnings"] = warnings
    report["room"] = room
    print(f"  Microphone: {report['device']} at {rate} Hz, mono.")
    print(f"  Room {report['room_dbfs']:.0f} dBFS; your voice {report['speech_dbfs']:.0f} dBFS "
          f"(peak {report['peak_dbfs']:.1f} dBFS, {clipped} clipped samples); {report['snr_db']:.0f} dB apart.")
    print(f"  Audio path: {rate} Hz int16 -> 16 kHz mono float (wake detector, VAD) {report['native_to_16k_db']:+.2f} dB "
          f"-> 16 kHz int16 (speech recognition, no gain) {report['16k_to_asr_db']:+.2f} dB; "
          f"{report['native_seconds']:.2f} s of native audio for 4.00 s "
          f"({'rate OK' if report['rate_ok'] and report['frames_ok'] else 'RATE MISMATCH'}).")
    for warning in warnings:
        print(f"  Warning: {warning}")
    if report["low_volume"]:
        offer_sound_settings(console)
    if not warnings:
        print("  Level OK.")
    return report


def record_takes(recorder: _Recorder, console: _Console, phrase: str, count: int, room_dbfs: float):
    import numpy as np
    takes, number = [], 0
    while len(takes) < count:
        number += 1
        hint = HINTS[len(takes) % len(HINTS)]
        console.wait(f'Take {len(takes) + 1} of {count}: say "{phrase}" {hint}.')
        print("  Now...", flush=True)
        take, _ = recorder.record(TAKE_SECONDS)
        loud = _db(float(np.max(_frame_rms(take)))) if take.size else -120.0
        if loud < max(room_dbfs + 10, -55) and number - len(takes) <= 2:
            print(f"  I didn't hear the phrase in that one ({loud:.0f} dBFS at its loudest); let's do it again.")
            continue
        print(f"  Got it ({loud:.0f} dBFS at its loudest).")
        takes.append(take)
    return takes


def record_background(recorder: _Recorder, console: _Console, phrase: str, seconds: float):
    console.wait(f"Now {seconds:.0f} seconds of normal background. Play some speech or music (a video, the radio), "
                 f"talk if you like, and leave some silence, but don't say \"{phrase}\".")
    marks = set()

    def tick(_frame, elapsed):
        left = int(seconds - elapsed)
        if left % 10 == 0 and left not in marks and left > 0:
            marks.add(left)
            print(f"  {left} s left...", flush=True)
    audio, _ = recorder.record(seconds, on_frame=tick)
    print("  Done.")
    return audio


# --- The command ---------------------------------------------------------------------------------------------------

def show(current: wake_settings.WakeSettings) -> None:
    accepted = ", ".join(f'"{p}"' for p in current.phrases)
    print(f"Wake phrase: {accepted}")
    if not current.calibrated:
        print("Not calibrated: built-in defaults (threshold 0.25, boost 1, trailing blanks 1). "
              "Run 'noria calibrate-wake' to tune it to your voice and microphone.")
        return
    print(f"Calibrated {current.calibrated[:16].replace('T', ' ')}"
          + (f" with {current.device_name}" if current.device_name else "")
          + f": threshold {current.threshold:g}, boost {current.score:g}, trailing blanks {current.trailing_blanks}.")
    before, after, live = (current.result.get(name) for name in ("before", "after", "live"))
    if before and after:
        print(f"On your recordings: before {before['detected']}/{before['takes']} wakes, {before['false_wakes']} false; "
              f"after {after['detected']}/{after['takes']} wakes, {after['false_wakes']} false "
              f"(background {after.get('background_seconds', 0):.0f} s).")
    if live:
        print(f"Live check {live.get('when', '')[:16].replace('T', ' ')}: {live['detected']}/{live['attempts']} wakes; "
              f"{live['false_wakes']} false wakes in {live['background_seconds'] / 60:.0f} min of background.")


def _summary(result: Result | None, background_seconds: float) -> dict:
    if result is None:
        return {}
    return {"detected": result.detected, "takes": result.takes, "false_wakes": result.false_wakes,
            "background_seconds": round(background_seconds, 1), "settings": result.label}


def calibrate(*, device: int | None = None, phrase: str | None = None, takes: int = 8, background: float = 30.0,
              model_dir=None, source: Path | None = None, keep: bool | None = None, workers: int | None = None) -> int:
    import numpy as np
    current = wake_settings.load()
    phrase = " ".join(wake_phrase.words(phrase or current.phrase)) or wake_settings.DEFAULT_PHRASE
    path = validate_model(model_dir)
    wake_phrase.tokens(phrase, path)
    console = _Console()
    device_name = current.device_name
    level = {}
    if source is not None:
        room, recorded, noise = load_recordings(source)
        print(f"Using the recordings in {source}: {len(recorded)} takes, {len(noise) / SAMPLE_RATE:.0f} s of background.")
    else:
        print(f'Wake calibration for "{phrase}". About 3 minutes; everything stays on this PC.')
        device = choose_device(console, device, current.device_name)
        with _Recorder(device) as recorder:
            info = recorder.microphone.device_info
            device_name = info.name
            while True:
                level = level_check(recorder, console, phrase)
                if not level["warnings"]:
                    break
                if level["low_volume"]:
                    # Calibrating on quiet takes would tune the detector to a volume the user is about to change.
                    if console.ask("Check the level again? [Y/n] ").casefold() not in {"", "y", "yes"} or not console.interactive:
                        print("Calibration stopped: the microphone volume is too low. Nothing was changed.")
                        return 1
                    continue
                if console.ask("Check the level again? [y/N] ").casefold() not in {"y", "yes"}:
                    break
            room = level.pop("room")
            recorded = record_takes(recorder, console, phrase, takes, level["room_dbfs"])
            noise = record_background(recorder, console, phrase, background)
    peaks = sorted(_db(float(np.max(np.abs(take)))) if len(take) else -120.0 for take in recorded)
    if source is None and peaks and peaks[len(peaks) // 2] < LOW_PEAK_DBFS:
        print(f"Most takes peaked below {LOW_PEAK_DBFS:.0f} dBFS (middle take {peaks[len(peaks) // 2]:.0f} dBFS).")
        offer_sound_settings(console)
        print("Calibration stopped before the sweep; nothing was changed. Run it again after raising the volume.")
        return 1
    padded = [pad(take, room if room is not None else ()) for take in recorded]
    started = time.perf_counter()
    count = len(THRESHOLDS) * len(TRAILING_BLANKS) * len(SCORES) * len(variant_sets(phrase))
    print(f"Testing {count} settings on your recordings...", flush=True)

    def progress(done, total):
        if done == total or done % 4 == 0:
            print(f"  {done}/{total}", flush=True)
    results = sweep(padded, noise, phrase=phrase, model_dir=path, workers=workers, progress=progress)
    before, best = default_result(results), choose(results)
    seconds = len(noise) / SAMPLE_RATE
    print(f"Done in {time.perf_counter() - started:.0f} s.")
    if before is not None:
        print(f"Before (built-in defaults): {before.detected}/{before.takes} wakes; "
              f"{before.false_wakes}{'+' if before.false_wakes >= FALSE_LIMIT else ''} false wakes in {seconds:.0f} s of background.")
    saved = None
    if best is None:
        closest = max(results, key=lambda r: (r.false_wakes == 0, r.detected, -r.threshold))
        print(f"No setting reached {needed(len(recorded))}/{len(recorded)} wakes with no false wake "
              f"(closest: {closest.detected}/{closest.takes} wakes, {closest.false_wakes} false; {closest.label}).")
        print("Nothing was changed. Check the microphone level, sit closer or reduce the noise, and run it again.")
    else:
        print(f"After: {best.detected}/{best.takes} wakes; 0 false wakes in {seconds:.0f} s of background "
              f"({best.label}).")
        new = wake_settings.WakeSettings(
            phrase=phrase, variants=list(best.variants), threshold=best.threshold, score=best.score,
            trailing_blanks=best.trailing_blanks, device_name=device_name,
            calibrated=datetime.now().isoformat(timespec="seconds"),
            result={"before": _summary(before, seconds), "after": _summary(best, seconds),
                    **({"level": {k: v for k, v in level.items() if k != "warnings"}} if level else {})})
        saved = wake_settings.save(new)
        print(f"Saved for you in {saved}. Hands-free mode uses it from now on; run 'noria calibrate-wake' again any "
              "time, or 'noria calibrate-wake --check' for a live check.")
    if source is None:
        if keep is None:
            keep = console.ask("Keep the recordings on this PC (to re-run the sweep later)? [y/N] ").casefold() in {"y", "yes"}
        if keep:
            folder = save_recordings(wake_settings.noria_dir() / "wake-recordings" / datetime.now().strftime("%Y%m%d-%H%M%S"),
                                     room if room is not None else (), recorded, noise)
            print(f"Recordings kept in {folder} (16 kHz WAV). Delete the folder when you no longer need it.")
        else:
            print("The recordings were not saved; they are gone now.")
    return 0 if best is not None else 1


def live_check(*, device: int | None = None, attempts: int = 10, background: float = 120.0, model_dir=None,
               cooldown: float = 2.0) -> int:
    """The calibrated detector on the live microphone: ``attempts`` wakes, then ``background`` seconds of normal
    background with none."""
    from .keyword import SherpaWakeDetector
    current = wake_settings.load()
    detector = SherpaWakeDetector(model_dir, threshold=current.threshold, score=current.score, phrase=current.phrase,
                                  variants=current.variants, trailing_blanks=current.trailing_blanks)
    console = _Console()
    show(current)
    if device is None and current.device_name:
        from noria.audio.devices import list_devices
        device = next((item.index for item in list_devices() if item.name == current.device_name), None)
    detected, false_wakes = 0, []
    with _Recorder(device) as recorder:
        print(f"Live check with {' '.join(recorder.microphone.device_info.name.split())}.")
        for attempt in range(1, attempts + 1):
            console.wait(f'Attempt {attempt} of {attempts}: say "{current.phrase}" at your normal volume, from where '
                         "you usually sit.")
            detector.reset()
            woke = []

            def feed(frame, elapsed):
                if not woke and detector.feed(frame) is not None:
                    woke.append(elapsed)
            recorder.record(4.0, on_frame=feed)
            detected += bool(woke)
            print(f"  {'Woke' if woke else 'No wake'}.  ({detected}/{attempt} so far)", flush=True)
        console.wait(f"Now {background / 60:.0f} minutes of normal background: talk, play a video or music, but don't "
                     f'say "{current.phrase}".')
        detector.reset()
        last = -cooldown
        marks = set()

        def watch(frame, elapsed):
            nonlocal last
            if detector.feed(frame) is not None and elapsed - last >= cooldown:
                last = elapsed
                false_wakes.append(elapsed)
                print(f"  False wake at {elapsed:.0f} s.", flush=True)
            left = int(background - elapsed)
            if left % 30 == 0 and left > 0 and left not in marks:
                marks.add(left)
                print(f"  {left} s left...", flush=True)
        recorder.record(background, on_frame=watch)
    print(f"Live check: {detected}/{attempts} wakes; {len(false_wakes)} false wakes in {background / 60:.0f} min "
          "of background.")
    current.result["live"] = {"detected": detected, "attempts": attempts, "false_wakes": len(false_wakes),
                              "background_seconds": background, "when": datetime.now().isoformat(timespec="seconds")}
    if current.calibrated:
        wake_settings.save(current)
    return 0 if detected >= math.ceil(attempts * .9) and not false_wakes else 1
