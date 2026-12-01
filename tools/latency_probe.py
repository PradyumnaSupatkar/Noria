"""Hands-free turn latency, measured without a microphone: Kokoro speaks each command, the real VAD and utterance
collector find the end of speech, Parakeet transcribes, the real engine (with the local model and a fake desktop)
acts, and Kokoro's first audio of the reply is timed. "before" uses the old settings (0.8 s end-of-speech silence
for every utterance, the full reply spoken); "after" the new ones (0.45 s for short commands, short spoken
confirmations). Nothing on this PC is opened, closed or played.

  python tools/latency_probe.py
"""

from pathlib import Path
import re
import statistics
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

COMMANDS = ("pause the music", "close Brave", "open Notepad", "mute the sound", "what time is it")


def frames_of(audio, rate):
    import numpy as np
    from noria.audio.streaming import FRAME_SAMPLES
    if rate != 16000:
        steps = np.arange(0, len(audio), rate / 16000)
        audio = np.interp(steps, np.arange(len(audio)), audio).astype(np.float32)
    audio = np.concatenate([np.zeros(8000, np.float32), audio.astype(np.float32), np.zeros(32000, np.float32)])
    return [audio[i:i + FRAME_SAMPLES] for i in range(0, len(audio) - FRAME_SAMPLES, FRAME_SAMPLES)]


def end_of_speech(frames, config):
    """Seconds of silence waited after the last voiced frame before the collector ended the utterance."""
    import numpy as np
    from noria.audio.vad import StreamingVad, UtteranceCollector
    vad, collector = StreamingVad(), UtteranceCollector(config)
    collector.begin(np.empty(0, np.float32))
    last_voiced = None
    for index, frame in enumerate(frames):
        probability = vad.probability(frame)
        if probability >= config.speech_threshold:
            last_voiced = index
        event = collector.push(frame, probability)
        if event is not None:
            return (index - (last_voiced or index)) * 512 / 16000, event
    return None, None


def main() -> int:
    import numpy as np
    from noria.agent import loop
    from noria.audio.vad import UtteranceConfig
    from noria.brain.ollama import DEFAULT_CHAT_MODEL, GenerationSettings, OllamaClient
    from noria.handsfree import SHORT_END_SILENCE
    from noria.speech.parakeet import ParakeetRecognizer
    from noria.tools.fake import FakeDesktop
    from noria.voice.engines import load_engine

    tts = load_engine("kokoro")
    recognizer = ParakeetRecognizer()
    client = OllamaClient(keep_alive="30m")
    client.check_model(DEFAULT_CHAT_MODEL)
    client.preload(DEFAULT_CHAT_MODEL, GenerationSettings())
    configs = {"before": UtteranceConfig(end_silence=.8, pre_roll=0),
               "after": UtteranceConfig(end_silence=.8, short_end_silence=SHORT_END_SILENCE, pre_roll=0)}
    rows = {"before": [], "after": []}
    for text in COMMANDS:
        speech = tts.synthesize(text)
        frames = frames_of(np.asarray(speech, dtype=np.float32), tts.sample_rate)
        for name, config in configs.items():
            waited, event = end_of_speech(frames, config)
            pcm = (np.clip(event.samples, -1, 1) * 32767).astype(np.int16).tobytes()
            started = perf_counter()
            heard = recognizer.transcribe(pcm, 16000).text
            asr = perf_counter() - started
            desktop = FakeDesktop()
            desktop.add_window("New Tab - Brave", "brave.exe")
            engine = loop.build_engine(client, model=DEFAULT_CHAT_MODEL, settings=GenerationSettings(),
                                       desktop=desktop, lookup=False, memory=False)
            printed, spoken = [], []
            started = perf_counter()
            engine.respond(heard, on_text=printed.append, on_speech=spoken.append if name == "after" else None)
            engine_seconds = perf_counter() - started
            say = "".join(spoken) if name == "after" and spoken else "".join(printed)
            first_sentence = re.split(r"(?<=[.!?])\s", say.strip())[0]
            started = perf_counter()
            tts.synthesize(first_sentence)
            first_audio = perf_counter() - started
            rows[name].append((text, heard, waited, asr, engine_seconds, first_audio, say))
            print(f"{name:6} {text!r:20} heard {heard!r:22} end-of-speech {waited:.2f}s ASR {asr:.2f}s "
                  f"engine {engine_seconds:.2f}s -> action {waited + asr + engine_seconds:.2f}s; "
                  f"TTS first audio {first_audio:.2f}s ({say!r})", flush=True)
    for name, items in rows.items():
        action = [w + a + e for _t, _h, w, a, e, _f, _s in items]
        print(f"{name}: median end of speech -> action {statistics.median(action):.2f}s; "
              f"median + first spoken audio {statistics.median(x + f for x, (*_r, f, _s) in zip(action, items)):.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
