"""Interactive coordination for local text and push-to-record voice chat.

Every input mode uses the action engine (aqua.agent): a tool registry with risk tiers, host
confirmations and verified tool results. Speech capture stays separate from the engine.
"""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from math import isfinite
import sys
from time import perf_counter

from aqua.audio.backend import AudioError
from aqua.audio.recording import RECORD_SECONDS, Recording, record_test
from aqua.brain.ollama import (
    DEFAULT_CHAT_MODEL, DEFAULT_KEEP_ALIVE, ChatEvent, GenerationSettings,
    OllamaClient, OllamaError,
)
from aqua.speech.models import SpeechError
from aqua.speech.parakeet import ParakeetRecognizer
from aqua.speech.recognizer import OfflineRecognizer, Transcript
from aqua.speech.reliability import transcript_rejection_reason

ENGINES = ("new",)  # The legacy engine was removed; "new" remains accepted as a no-op alias.


def _help(*, voice: bool) -> None:
    print("/quit exits; /clear forgets this session; /help shows these commands.")
    if not voice:
        print("/memory lists what Aqua remembers; /memory forget <id> forgets one item; /memory clear forgets "
              "everything.")
    if voice:
        print(f"Press Enter to record {RECORD_SECONDS} seconds. Responses appear as text.")
    else:
        print("Type a message to chat. Responses stream from the local model.")


def memory_slash(text: str) -> str | None:
    """/memory, /memory list, /memory forget <id>, /memory clear -> the matching "aqua memory ..."
    line, which the engine answers itself; None for anything else."""
    parts = text.strip().split()
    if not parts or parts[0].casefold() != "/memory":
        return None
    rest = [p.casefold() for p in parts[1:]]
    if not rest or rest == ["list"]:
        return "aqua memory list"
    if rest == ["clear"]:
        return "aqua memory clear"
    if rest[0] == "forget":
        return "aqua memory forget" + (f" {rest[1]}" if len(rest) > 1 else "")
    return "aqua memory list"


def _control_command(text: str, agent, *, voice: bool) -> str | None:
    """/quit, /clear and /help. Any slash command cancels a pending confirmation first."""
    if not text.startswith("/"):
        return None
    if agent is not None:
        agent.cancel_pending()
    if text == "/quit":
        return "quit"
    if text == "/clear":
        if agent is not None:
            agent.clear()
        print("Conversation cleared from this session.")
    elif text == "/help":
        _help(voice=voice)
    else:
        print("Unknown command. Use /help for available commands.")
    return "continue"


def _check_engine(engine: str) -> None:
    if engine not in ENGINES:
        raise ValueError("The legacy engine was removed; Aqua always uses the action engine (--engine new).")


def _nonnegative(value: object) -> float | None:
    """Optional diagnostics must never break an otherwise valid reply."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def _counter(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _duration(value: object) -> float | None:
    value = _counter(value)
    return value / 1_000_000_000 if value is not None else None


def _seconds(value: float | None) -> str:
    return f"{value:.3f}s" if value is not None else "n/a"


def _generation_rate(event: ChatEvent) -> float | None:
    """Ollama's own token rate for the final generation (includes any hidden thinking)."""
    tokens, seconds = _counter(event.eval_count), _duration(event.eval_duration)
    return tokens / seconds if tokens and seconds else None


def _report_server_metrics(event: ChatEvent) -> None:
    """Separate server work from observed streaming phases without reasoning text."""
    load = _duration(event.load_duration)
    prompt = _duration(event.prompt_eval_duration)
    generation = _duration(event.eval_duration)
    total = _duration(event.total_duration)
    prompt_tokens = _counter(event.prompt_eval_count)
    generated_tokens = _counter(event.eval_count)
    throughput = generated_tokens / generation if generated_tokens is not None and generation else None
    prompt_count = str(prompt_tokens) if prompt_tokens is not None else "n/a"
    generated_count = str(generated_tokens) if generated_tokens is not None else "n/a"
    speed = f"{throughput:.2f} tok/s" if throughput is not None else "n/a"
    print(
        f"Ollama server: load {_seconds(load)}; prompt {_seconds(prompt)} ({prompt_count} tokens); "
        f"generation {_seconds(generation)} ({generated_count} total tokens, {speed}); "
        f"total {_seconds(total)}"
    )
    print("Generation counts and throughput include any hidden thinking; answer-only token count is unavailable.")
    first_stream = _nonnegative(event.first_stream_seconds)
    first_thinking = _nonnegative(event.first_thinking_seconds)
    first_content = _nonnegative(event.first_content_seconds)
    phase = (
        first_content - first_thinking
        if first_content is not None and first_thinking is not None and first_content >= first_thinking
        else None
    )
    chunks = _counter(event.thinking_chunks)
    characters = _counter(event.thinking_characters)
    print(
        f"Ollama channels: first generated chunk {_seconds(first_stream)}; "
        f"first thinking chunk {_seconds(first_thinking)}; "
        f"thinking-to-answer interval {_seconds(phase)} "
        "(observed wall interval, not exact server thinking time)"
    )
    print(
        f"Hidden stream volume: {chunks if chunks is not None else 'n/a'} chunks, "
        f"{characters if characters is not None else 'n/a'} characters; these are not token counts."
    )


def _report_session_settings(client, settings) -> None:
    """Sampling, keep-alive and Ollama CPU threads (--diagnostics)."""
    if isinstance(settings, GenerationSettings):
        print(f"Sampling: temperature {settings.temperature:g}; thinking {settings.thinking}; "
              f"seed {settings.seed if settings.seed is not None else 'unset'}; context {settings.num_ctx}; "
              f"output limit {settings.num_predict}")
        overrides = [f"{name}={getattr(settings, name):g}" for name in ("top_p", "top_k", "presence_penalty",
                                                                         "repeat_penalty")
                     if getattr(settings, name) is not None]
        if overrides:
            print("Sampling overrides: " + "; ".join(overrides))
    keep_alive = getattr(client, "keep_alive", None)
    if isinstance(keep_alive, str):
        print(f"Ollama keep-alive: {keep_alive} (model stays loaded this long after each request)")
    num_thread = getattr(client, "num_thread", None)
    if num_thread is None or type(num_thread) is int:
        print(f"Ollama CPU threads: {num_thread if num_thread is not None else 'Ollama default'}")


def _speech_diagnostics(speaker, *, wait: bool) -> None:
    if wait:
        try:
            speaker.wait(120)
        except KeyboardInterrupt:
            speaker.stop()
    timings = speaker.timings
    print(timings.describe() if timings is not None else "Speech output: nothing spoken this turn.")


def _start_agent(client, *, model: str, settings: GenerationSettings, max_turns: int, max_chars: int,
                 lookup: bool = True, memory: bool = True):
    """The action engine. Returns None if the desktop adapter cannot start."""
    from aqua.agent.loop import build_engine
    try:
        agent = build_engine(client, model=model, settings=settings, max_turns=max_turns, max_chars=max_chars,
                             **({} if lookup else {"lookup": False}), **({} if memory else {"memory": False}))
    except (OSError, ImportError, ValueError) as exc:
        print(f"Action engine setup error: {exc}", file=sys.stderr)
        return None
    print("Using the new action engine (--engine new).")
    return agent


def _respond_agent(agent, user_text: str, *, diagnostics: bool, speaker=None, wait_for_speech: bool = True):
    """Render one engine turn; the speaker hears exactly what is printed."""
    if speaker is not None:
        speaker.stop()

    def on_text(content):
        print(content, end="", flush=True)
        if speaker is not None:
            speaker.feed(content)

    print("Aqua: ", end="", flush=True)
    result = None
    try:
        result = agent.respond(user_text, on_text=on_text)
    finally:
        if speaker is not None:
            if result is not None and result.completion is not None:
                speaker.note_generation_rate(_generation_rate(result.completion))
            speaker.finish_turn()
    print()
    if result.detail:
        # Shown, never spoken: e.g. the full text a "Go ahead?" read-back summarised.
        for line in result.detail.splitlines():
            print("      " + line)
    if result.error:
        print(f"Chat error ({result.stage}): {result.error}", file=sys.stderr)
    if diagnostics:
        first = f"{result.first_token_seconds:.3f}s" if result.first_token_seconds is not None else "n/a"
        print(f"Ollama: first visible token {first}; complete response {result.total_seconds:.3f}s")
        print(f"Engine: new; chat requests {result.requests}; outcome {result.outcome}; stage {result.stage}")
        for line in memory_diagnostics(agent, result):
            print(line)
        if result.task is not None:
            task = result.task
            steps = ", ".join(f"{op.tool}={op.status}" for op in task.operations) or "none"
            print(f"Task: model decisions {task.decisions}; tool operations {len(task.operations)} ({steps}); "
                  f"status {task.status}")
        _report_session_settings(getattr(agent, "client", None), getattr(agent, "settings", None))
        if result.completion is not None:
            _report_server_metrics(result.completion)
        if speaker is not None and wait_for_speech:
            _speech_diagnostics(speaker, wait=True)
    return result


def _respond_turn(agent, user_text: str, **options):
    """One chat turn; Ctrl+C during the reply cancels only that turn and the chat goes on."""
    try:
        return _respond_agent(agent, user_text, **options)
    except KeyboardInterrupt:
        agent.cancel_pending()
        print("\nResponse cancelled; this turn was not added to history.")
        return None


def memory_diagnostics(agent, result) -> list[str]:
    """--diagnostics lines for memory used or changed by this turn (nothing when unused)."""
    lines = []
    used = getattr(agent, "last_memory", ())
    if isinstance(used, tuple) and used:
        lines.append("Memory: gave the model " + "; ".join(used))
    task = getattr(result, "task", None)
    for op in (task.operations if task is not None else ()):
        if op.tool in {"remember", "forget", "recall"}:
            lines.append(f"Memory: {op.tool} {op.status}: {op.message}")
    return lines


def _open_speaker(*, speak: bool, tts_engine: str, voice, voice_model_dir, speech_rate: float,
                  tts_threads: int | None = None):
    """Load the voice once per session; missing voices mean text-only, not an error."""
    if not speak:
        return None
    from aqua.voice.output import open_speaker
    return open_speaker(engine=tts_engine, voice=voice, model_dir=voice_model_dir, rate=speech_rate,
                        threads=tts_threads)


def _close_speaker(speaker) -> None:
    if speaker is not None:
        speaker.close()


def _start(
    *, model: str, timeout: float, settings: GenerationSettings | None, keep_alive: str = DEFAULT_KEEP_ALIVE,
    llm_threads: int | None = None,
) -> tuple[OllamaClient, GenerationSettings] | None:
    """Connect to local Ollama and check the model; None (after a message) on failure."""
    try:
        generation = settings if settings is not None else GenerationSettings()
        # num_thread is sent only when chosen, so Ollama keeps its own default otherwise.
        extra = {} if llm_threads is None else {"num_thread": llm_threads}
        client = OllamaClient(timeout=timeout, keep_alive=keep_alive, **extra)
        info = client.check_model(model)
        client.validate_thinking(model, generation.thinking)
    except (OllamaError, ValueError) as exc:
        print(f"Chat setup error: {exc}", file=sys.stderr)
        return None
    print(f"Local Ollama {info.version}; model {info.name}. Conversation stays in memory.")
    if getattr(info, "thinking_control", "") == "hidden":
        # "hidden" means Aqua could not verify these exact weights as non-thinking.
        print("This local model may think before answering (not verified as non-thinking); "
              "the first visible reply may take longer.")
    return client, generation


def _start_session(*, model: str, timeout: float, max_turns: int, max_chars: int,
                   settings: GenerationSettings | None, keep_alive: str, llm_threads: int | None,
                   lookup: bool, memory: bool):
    """Ollama plus the action engine, or None (after a message) on failure."""
    session = _start(model=model, timeout=timeout, settings=settings, keep_alive=keep_alive,
                     llm_threads=llm_threads)
    if session is None:
        return None
    client, generation = session
    return _start_agent(client, model=model, settings=generation, max_turns=max_turns, max_chars=max_chars,
                        lookup=lookup, **({} if memory else {"memory": False}))


def run_text_chat(
    *,
    model: str = DEFAULT_CHAT_MODEL,
    settings: GenerationSettings | None = None,
    timeout: float = 120.0,
    max_turns: int = 8,
    max_chars: int = 12000,
    diagnostics: bool = False,
    speak: bool = False,
    tts_engine: str = "kokoro",
    voice: str | None = None,
    voice_model_dir: Path | None = None,
    speech_rate: float = 1.0,
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    tts_threads: int | None = None,
    llm_threads: int | None = None,
    engine: str = "new",
    lookup: bool = True,
    memory: bool = True,
) -> int:
    """Run multiple local text turns until a command, EOF, or prompt Ctrl+C."""
    _check_engine(engine)
    speaker = None
    agent = None
    try:
        agent = _start_session(model=model, timeout=timeout, max_turns=max_turns, max_chars=max_chars,
                               settings=settings, keep_alive=keep_alive, llm_threads=llm_threads,
                               lookup=lookup, memory=memory)
        if agent is None:
            return 1
        speaker = _open_speaker(speak=speak, tts_engine=tts_engine, voice=voice,
                                voice_model_dir=voice_model_dir, speech_rate=speech_rate,
                                tts_threads=tts_threads)
        _help(voice=False)
        while True:
            try:
                text = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                agent.cancel_pending()
                print("\nChat ended.")
                return 0
            memory_line = memory_slash(text)
            if memory_line is not None:
                _respond_turn(agent, memory_line, diagnostics=diagnostics, speaker=speaker)
                continue
            command = _control_command(text, agent, voice=False)
            if command == "quit":
                return 0
            if command == "continue" or not text:
                continue
            _respond_turn(agent, prepare_typed(text, diagnostics=diagnostics), diagnostics=diagnostics,
                          speaker=speaker)
    except KeyboardInterrupt:
        print("\nChat ended.")
        return 0
    finally:
        _close_speaker(speaker)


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
    and spoken numbers as digits (aqua.speech.postprocess). Corrections print with --diagnostics."""
    from aqua.speech.postprocess import prepare
    awaiting = getattr(agent, "awaiting_app", False) is True
    is_app = None
    apps = getattr(getattr(agent, "context", None), "apps", None)
    if apps is not None and hasattr(apps, "find"):
        def is_app(name: str) -> bool:
            try:
                return apps.find(name).kind == "found"
            except Exception:  # noqa: BLE001 - an app index problem must not lose the turn
                return False
    prepared, notes = prepare(text, awaiting_app=awaiting, is_app=is_app)
    if diagnostics:
        for note in notes:
            print(f"Speech fix: {note}")
    return prepared


def prepare_typed(text: str, *, diagnostics: bool = False) -> str:
    """Typed input as the engine sees it: spoken-style numbers as digits, as for voice
    ("jump to one minute thirty" -> "jump to 1:30"). Corrections print with --diagnostics."""
    from aqua.speech.postprocess import prepare_typed as prepare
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


def run_voice_chat(
    *,
    model: str = DEFAULT_CHAT_MODEL,
    settings: GenerationSettings | None = None,
    timeout: float = 120.0,
    max_turns: int = 8,
    max_chars: int = 12000,
    speech_model_dir: Path | None = None,
    device: int | None = None,
    sample_rate: int | None = None,
    gain_db: float = 0.0,
    language: str | None = "en",
    hotwords: str | None = None,
    diagnostics: bool = False,
    asr: str = "whisper",  # The CLI passes --asr (default parakeet); direct callers keep Whisper.
    speak: bool = False,
    tts_engine: str = "kokoro",
    voice: str | None = None,
    voice_model_dir: Path | None = None,
    speech_rate: float = 1.0,
    keep_alive: str = DEFAULT_KEEP_ALIVE,
    tts_threads: int | None = None,
    llm_threads: int | None = None,
    engine: str = "new",
    lookup: bool = True,
    memory: bool = True,
) -> int:
    """Load speech once, then capture and recognize each deliberate Enter turn."""
    _check_engine(engine)
    speaker = None
    try:
        agent = _start_session(model=model, timeout=timeout, max_turns=max_turns, max_chars=max_chars,
                               settings=settings, keep_alive=keep_alive, llm_threads=llm_threads,
                               lookup=lookup, memory=memory)
        if agent is None:
            return 1
        started = perf_counter()
        try:
            recognizer = load_recognizer(asr, speech_model_dir, whisper=OfflineRecognizer, parakeet=ParakeetRecognizer)
        except SpeechError as exc:
            print(f"Speech setup error: {exc}", file=sys.stderr)
            return 1
        load_seconds = perf_counter() - started
        if diagnostics:
            print(f"Speech model loading: {load_seconds:.3f}s ({recognizer_name(recognizer)}; once per session; "
                  "CPU INT8)")
        speaker = _open_speaker(speak=speak, tts_engine=tts_engine, voice=voice,
                                voice_model_dir=voice_model_dir, speech_rate=speech_rate,
                                tts_threads=tts_threads)
        _help(voice=True)
        while True:
            try:
                text = input("Press Enter to record (/help, /clear, /quit): ").strip()
            except (EOFError, KeyboardInterrupt):
                agent.cancel_pending()
                print("\nVoice chat ended.")
                return 0
            command = _control_command(text, agent, voice=True)
            if command == "quit":
                return 0
            if command == "continue":
                continue

            if text:
                agent.cancel_pending()
                print("Press Enter to record, or type /help, /clear, or /quit.")
                continue
            if speaker is not None:
                speaker.stop()  # Never record Aqua's own voice.
            try:
                print(f"Recording {RECORD_SECONDS} seconds. Speak now. Ctrl+C cancels this turn.", flush=True)
                capture_started = perf_counter()
                recording = record_test(device=device, sample_rate=sample_rate)
                capture_seconds = perf_counter() - capture_started
                transcript = _transcribe_recording(
                    recognizer, recording, capture_seconds=capture_seconds,
                    gain_db=gain_db, language=language, hotwords=hotwords,
                    diagnostics=diagnostics,
                )
                reason = transcript_rejection_reason(recording, transcript)
                if reason is not None:
                    agent.cancel_pending()
                    print(f"Skipped: {reason}")
                    continue
            except (AudioError, SpeechError) as exc:
                agent.cancel_pending()
                print(f"Voice turn error: {exc}", file=sys.stderr)
                continue
            except KeyboardInterrupt:
                agent.cancel_pending()
                print("\nVoice turn cancelled; no message was sent.")
                continue

            spoken = prepare_spoken(transcript.text, agent, diagnostics=diagnostics)
            _respond_turn(agent, spoken, diagnostics=diagnostics, speaker=speaker)

    except KeyboardInterrupt:
        print("\nVoice chat ended.")
        return 0
    finally:
        _close_speaker(speaker)
