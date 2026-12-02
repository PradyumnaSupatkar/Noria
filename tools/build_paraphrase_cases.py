"""Writes benchmarks/agent-v1/cases-paraphrase.json: the paraphrase stress suite (not frozen).

Every case of every agent-v1 suite (frozen-v2 and the others, with cases-extra's overrides), five times: variant k
replaces each turn's text by its k-th paraphrase from tools/paraphrases.py and keeps everything else (setup,
expectations), so a variant asks for exactly what its base case asks for. A variant id is "<base id>~p<k>".

  python tools/build_paraphrase_cases.py
  python tools/benchmark_agent.py --paraphrase --runs 2 --output paraphrase-before
"""

from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from benchmark_agent import SUITE, load_suite  # noqa: E402
from paraphrases import P  # noqa: E402

STYLES = ("casual", "polite", "terse", "filler", "slip")


def build() -> dict:
    _suite, cases, digest = load_suite(extra=True, long=True, youtube=True, memory=True, ui=True, files=True,
                                       apps=True, web=True)
    cases = [case for case in cases if not case["id"].startswith(("reg-", "long-reg-"))]  # Already paraphrases.
    texts = {turn["text"] for case in cases for turn in case["turns"]}
    unknown = sorted(set(P) - texts)
    if unknown:
        raise SystemExit(f"paraphrases for texts no case has: {unknown}")
    bad = sorted(text for text, options in P.items() if len(options) != len(STYLES))
    if bad:
        raise SystemExit(f"need {len(STYLES)} paraphrases each: {bad}")
    out = []
    for case in cases:
        for k, style in enumerate(STYLES):
            variant = deepcopy(case)
            changed = False
            for turn in variant["turns"]:
                if turn["text"] in P and P[turn["text"]][k] != turn["text"]:
                    turn["text"], changed = P[turn["text"]][k], True
            if changed:
                variant.update(id=f"{case['id']}~p{k + 1}", base=case["id"], style=style)
                out.append(variant)
    corrected = ("2026-12-02, after the first run: 'play the latest side men sunday' changed the literal name (now 'play the "
                 "lattest sidemen sunday'); 'Settings: Bluetooth & devices' also meant opening that page (now 'Settings, "
                 "click Bluetooth & devices'). Expectations unchanged.")
    missing = sorted(text for text in texts if text not in P)
    return {"version": 1, "name": "agent-v1 paraphrases",
            "scope": "Each agent-v1 case said five other ways (casual, polite, terse, with filler or indirectly, with a "
                     "typo or a speech-recognition slip); same intent, risk, setup and expectations. Not frozen.",
            "suites": digest.split(" + regress ")[0] + digest.split(" + regress ")[-1][64:], "corrected": corrected, "unparaphrased_texts": missing, "cases": out}


def main() -> int:
    data = build()
    path = SUITE / "cases-paraphrase.json"
    path.write_bytes((json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))
    print(f"{len(data['cases'])} cases, {sum(len(c['turns']) for c in data['cases'])} turns -> {path.name}; "
          f"not paraphrased: {data['unparaphrased_texts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
