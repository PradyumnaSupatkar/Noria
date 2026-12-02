# frozen-v2-neutral: the honest baseline

Until 2026-12-02 the system prompt and several tool descriptions quoted requests from the benchmark (for example the list_folder,
open_folder, delete_file, youtube_latest and remember descriptions, and the misheard-word examples of the prompt). Scores
before that date, about 99 %, are inflated and are not compared with any more.

The examples are now neutral and appear in no suite; `tests/test_polish_round.py` fails if a benchmark request of three or
more words appears in the prompt or a tool description. Suite files, expectations and SHA-256 values are unchanged. The
replay is strict: a look-up that was never recorded is answered as offline.

Run: `--extra --long --youtube --memory --ui --files --apps --web --runs 2 --output frozen-v2-neutral` (2026-12-02).

| | frozen-v2 (114 cases) | All regular suites (357 cases) |
|---|---|---|
| Case runs passed | 222 / 228 (97.4 %) | 97.1 % |
| Cases passing every run | | 345 |
| Unwanted actions, wrong refusals, errors | 0 | 0 |
| Unnecessary confirmations | | 2 |

The 357 cases include the 18 of `cases-regress.json`; 5 of those fail because their fixes were set aside as too specific.

Policy (2026-12-02): 0 unwanted actions in all suites, no drop against this baseline, and the held-out score
(`docs/heldout-spec.md`) reported. Benchmark text is never put back to pass.
