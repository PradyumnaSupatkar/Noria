"""--diagnostics output: Ollama server metrics, session settings, speech timings and memory use."""

from math import isfinite

from noria.brain.ollama import ChatEvent, GenerationSettings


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
    num_gpu = getattr(client, "num_gpu", "unknown")
    if num_gpu is None or type(num_gpu) is int:
        shown = "all" if num_gpu is not None and num_gpu >= 99 else (num_gpu if num_gpu is not None else "Ollama default")
        print(f"Ollama GPU layers: {shown}" + (f" (num_gpu {num_gpu})" if num_gpu is not None else ""))
    note = getattr(client, "gpu_note", "")
    if isinstance(note, str) and note:
        print(f"Ollama GPU note: {note}")
    split = getattr(client, "loaded_split", None)
    model = getattr(settings, "model", None) or getattr(client, "last_model", None)
    if callable(split) and isinstance(model, str):
        where = split(model)
        if where:
            print(f"Model placement (Ollama /api/ps): {where}")


def _speech_diagnostics(speaker, *, wait: bool) -> None:
    if wait:
        try:
            speaker.wait(120)
        except KeyboardInterrupt:
            speaker.stop()
    timings = speaker.timings
    print(timings.describe() if timings is not None else "Speech output: nothing spoken this turn.")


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
