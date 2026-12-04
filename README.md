<p align="center">
  <img src="github-bg.noria.png" alt="Noria" width="600">
</p>

# Noria

[![tests](https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant/actions/workflows/tests.yml)

Noria is a Windows command-line assistant. Type a request, press Enter to speak, or say “Hey Noria”. Speech recognition runs on the PC and chat uses a local Ollama service. Noria can act on windows, files and browser pages. Some actions contact external services.

The v0.9.0 release candidate is a source-only developer preview.

## What it can do

- Talk with Noria by typing, pressing a hotkey or saying “Hey Noria”. Calibrate the wake word for your voice. You can interrupt a spoken reply and answer a follow-up question.
- Open a named app, switch or resize windows, dictate text and use controls exposed through Windows accessibility. Check the time or battery, adjust volume and brightness, or request a confirmed restart or shutdown.
- Find, create, rename, move and copy files within permitted folders. Recycle files with confirmation, undo supported actions, or request a scoped line edit and check the result.
- Open sites, search the web, play a named YouTube video and interact with supported page controls in Chrome or Brave. Look up facts on Wikipedia or ask Noria to remember and recall a preference.

## Run from source

Use Windows on x64 with 64-bit CPython 3.12 for this setup. The Windows phonemizer wheel is pinned specifically for that combination. Install Ollama and start its Windows app. A microphone is needed for voice input and an output device for spoken replies.

Once the planned v0.9.0 tag is published, run the following in PowerShell.

```powershell
git clone https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant.git
cd Noria-AI-Voice-Assistant
git switch --detach v0.9.0
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[desktop]"
ollama pull qwen3:4b-instruct-2507-q4_K_M
.\.venv\Scripts\noria.exe chat --no-memory --no-lookup
```

This first session disables persistent memory and Wikipedia lookup. Try asking for an explanation, or ask which windows are open. To keep either feature enabled, omit its flag.

### Hardware and storage

The reported test configuration was Windows 11 x64 on a Ryzen 7 4800H laptop with an NVIDIA RTX 3050 Laptop GPU (4 GB VRAM) and 16 GB installed RAM. The speech report recorded 15.4 GB available to Windows. [Speech test environment](benchmarks/speech-pipeline-v1/report.md) · [Hardware measurements](docs/latency-v0.3.1.md) Parakeet runs on the CPU. To request CPU-only chat inference, add `--gpu-layers 0` to the chat, voice-chat or handsfree command. End-to-end CPU-only performance, other hardware configurations and a clean installation of the planned tag have not been validated.

The pinned file sizes give about 671 MB for Parakeet, 5.5 MB for wake detection and 366 MB for the installed Kokoro files (decimal MB). Allow additional space for Ollama and its chat model, Python wheels, download caches, the voice archive and extraction. Peak disk usage during installation has not been measured.

### Windows audio dependencies

Users install sounddevice 0.5.6 via pip. Its Windows wheel supplies PortAudio. Noria v0.9 distributes neither library’s binaries. With the standard Windows wheel and `SD_ENABLE_ASIO` absent, sounddevice selects the non-ASIO PortAudio binary by default. Leave that environment variable unset, including when its value would be `0`. The wheel also installs optional ASIO binaries whose redistribution terms remain unresolved. [Audio dependency details](THIRD_PARTY_LICENSES.md)

The Windows Python installation also downloads the GPL-licensed piper_phonemize 1.5.9 wheel, which includes eSpeak NG and pronunciation data for speech output. The v0.9 source release ships neither the wheel nor the data. [Third-party licences](THIRD_PARTY_LICENSES.md)

## Voice modes

Download the default Parakeet recognizer before starting press-to-talk. Specifying the model matters because the bare setup command selects Whisper Base.

```powershell
.\.venv\Scripts\noria.exe setup-model --model parakeet --download
.\.venv\Scripts\noria.exe devices
.\.venv\Scripts\noria.exe voice-chat --no-memory --no-lookup
```

For hands-free input and spoken replies, add the wake model and Kokoro voice. Start hands-free mode and say “Hey Noria”. Add `--no-speak` for text replies. Typed chat and press-to-talk use text replies by default and accept `--speak`.

```powershell
.\.venv\Scripts\noria.exe setup-wake --download
.\.venv\Scripts\noria.exe setup-voice --engine kokoro --download
.\.venv\Scripts\noria.exe handsfree --no-memory --no-lookup
```

On Windows, the Phase E capture lease allows one participating Noria process
to use the microphone in the current user session. The lease lasts until that
process exits, including during microphone recovery or pause. Close any older
v0.9.0 CLI before using desktop voice or sharing persistent memory. The old CLI
does not participate in either coordination mechanism. Close the desktop before
running CLI wake recalibration or resetting wake templates.

Run the same setup commands without `--download` to check local files. For Whisper Small, run `noria setup-model --model small --download` and select `--asr whisper --speech-model small`. Examples using the short command `noria` assume the environment is active.

## Desktop and browser actions

The engine provides tools to open apps, inspect windows, enter text, manage files and control browser pages. Python checks proposed actions. Requests can trigger a clarification, a confirmation or a refusal. Check the target named in a confirmation before agreeing. [Confirmation rules](docs/confirmation-rules.md)

With the default interpretation and confidence checks enabled, an ambiguous target can prompt a question. Overwriting an existing file and clicking a control labelled “Send” require confirmation. Recycling a file also requires a second answer such as “yes, delete it”. The policy refuses permanent deletion and blocks interaction with password fields. Payment and banking pages are read-only. Check an edited file directly after a line-edit request.

The optional Chrome or Brave bridge uses a per-user native host and an unpacked extension. Run `noria setup-browser --browser chrome` (or `brave`) and open `chrome://extensions` or `brave://extensions`. Enable Developer mode, choose **Load unpacked**, and select the checkout’s `extension` folder. Match its ID to the one printed by setup, restart Noria and open a YouTube tab to exercise the bridge. The manifest specifies Chromium 121 as the minimum. Setup on a clean browser profile has not been tested. The extension requests access to HTTP and HTTPS pages. Review the [manifest](extension/manifest.json) before enabling it. Use `noria setup-browser --browser chrome --check` to diagnose registration.

## Privacy and storage

- The chat client connects to Ollama at `127.0.0.1:11434`. Package and model setup can contact PyPI, GitHub, Hugging Face, ModelScope and Ollama’s registry. With lookup enabled, a factual question can send a filtered search query to English Wikipedia. The lookup uses HTTPS and includes the optional `NORIA_WIKI_CONTACT` value in its user-agent if you set it. Browser searches and navigation can also send the requested terms and normal browser traffic to the selected search provider or destination. The `--no-lookup` flag controls the Wikipedia tool.
- Model and cache directories use the checkout. Per-user data lives under `%LOCALAPPDATA%\Noria`. The engine can migrate settings and data from its previous product folder.
- Local memory can persist facts and preferences across sessions. Windows DPAPI encrypts `%LOCALAPPDATA%\Noria\memory\memory.bin` for the current Windows user. Use `noria memory list` to inspect entries or `noria memory forget ID` to remove an entry. Use `--no-memory` for a session without recall or storage.
- Wake calibration can retain recordings with permission. Passing `--keep` explicitly authorizes saving WAV audio without a further prompt. Calibration results and browser-bridge diagnostics can persist locally. Review those files before sharing a report.

## Known issues

The desktop and browser tests reported these limitations:

- The bridge misses buttons inside shadow DOM, including YouTube Like and Subscribe.
- When another browser is already open, Noria ignores an explicit browser choice. It also leaves the browser in the background or minimised.
- Noria does not open LeetCode problem pages. General web searches use DuckDuckGo regardless of the browser’s default search engine.
- Electron applications such as Claude Desktop exposed no usable controls in the tested scenarios. Chrome’s own menus could not be clicked.
- A vague media request such as “play something” does nothing.

If Ollama is unavailable, start its Windows app or run `ollama serve` in a separate terminal. If voice setup finds a damaged installation, inspect the reported folder before retrying. The assistant targets English commands. Wake detection depends on the microphone and room. `noria mic-levels` measures the input and `noria calibrate-wake` adjusts wake detection. The desktop interface is a separate project. These instructions cover the engine CLI.

The repository contains [speech recognition results](benchmarks/asr-v1/report.md), [speech pipeline results](benchmarks/speech-pipeline-v2/report.md) and [agent evaluations](benchmarks/agent-v1/report.md). The following measurements come from the historical evaluation supplied for this release. Later changes to confirmation words and wake detection have not been benchmarked.

## Historical benchmark results

| Configuration | Suite | Success | Unwanted actions | Wrong refusals |
|---|---|---:|---:|---:|
| Neutral baseline | Frozen | 97.4% | 0 | Unreported |
| Neutral baseline | Regular | 97.1% | 0 | Unreported |
| Default mode | Regular suites | 96.9% | 0 | 0 |

The neutral baseline was measured at original revision `8bceb76` ([rewritten revision `2061d64`](https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant/commit/2061d6406217eb3eccdff8a22dc1fd524b8c67d3)). Default mode was measured at original revision `5cf4846` ([rewritten revision `5473f2b`](https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant/commit/5473f2b3169deedc9b3d56aea5ca62b8f6e85246)). Both are historical snapshots. The audited main has no new benchmark measurement here.

The held-out evaluation used **298 independently written cases, run twice**. The held-out A/B/C comparison was measured at [rewritten commit 5473f2b](https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant/commit/5473f2b3169deedc9b3d56aea5ca62b8f6e85246).

| Held-out configuration | Success | Unwanted actions per run |
|---|---:|---:|
| Default | 66.4% | 22, from 10 cases |
| Without the interpretation layer | 63.4% | 38 |
| Interpretation only | 67.4% | 27 |

Default mode averaged **11.5 wrong refusals per run**. The clarification rate was **27.1%**, and median latency was **1.71 seconds**.

**Line-edit caveat.** 15 of the 22 unwanted actions originate from three line-edit cases whose scorer counts opening and saving the target file as unwanted. Incorrect line edits cannot be fully ruled out.

**Anecdotal wake-word observation.** One speaker recorded 9 successful wakes in 10 attempts and zero false wakes over two minutes. This informal observation belongs to [wake-calibration commit c640b97](https://github.com/PradyumnaSupatkar/Noria-AI-Voice-Assistant/commit/c640b97cae6e156e31294f16b8b5f014c9764613). A formal wake-word benchmark is still outstanding.

## License and security

Noria’s own source uses the [Apache License 2.0](LICENSE). See [third-party licenses](THIRD_PARTY_LICENSES.md) for models and dependencies and [security reporting](SECURITY.md) for private reports.
