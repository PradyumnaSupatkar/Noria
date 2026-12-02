"""Writes REPORT.md for tools/run_abc.ps1 from the aggregate JSON files (counts only; no case, text or id is read).

  python tools/abc_report.py benchmarks/abc-<date>
"""

import json
from pathlib import Path
import sys

VARIANTS = (("A", "interpret off", "heldout-A"), ("B", "interpret on", "heldout-B"), ("C", "interpret on + confident", "heldout-C"))
TITLES = (("unwanted actions by kind", "Kind of wrong action"), ("unwanted actions by intent", "Intent"),
          ("unwanted actions by style", "Style"), ("unwanted actions by intent risk", "Risk tier of the intent"),
          ("unwanted actions by risk of the action taken", "Risk of the action taken"))


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def regular(folder: Path) -> list[str]:
    summary, rows = _load(folder / "regular-C-summary.json"), folder / "regular-C.jsonl"
    if summary is None:
        return ["Regular suites (C): not run."]
    asked = turns = 0
    if rows.exists():
        with rows.open(encoding="utf-8") as handle:
            for line in handle:
                row = json.loads(line)
                if row.get("kind") == "metadata":
                    continue
                turns += 1
                asked += row["outcome"] in ("clarify", "confirm") or row["reply"].rstrip().endswith("?")
    latency = summary["latency_seconds"]
    return ["| | Regular suites, C, 1 run |", "|---|---|", f"| Cases | {summary['cases']} |",
            f"| Success | {summary['case_success']:.1%} |", f"| Unwanted actions | {summary['unwanted_actions']} |",
            f"| Wrong refusals | {summary['wrong_refusals']} |", f"| Errors | {summary['errors']} |",
            f"| Clarify rate | {asked / turns:.1%} |" if turns else "| Clarify rate | n/a |",
            f"| Median / p90 latency | {latency['median']:.2f} s / {latency['p90']:.2f} s |"]


def report(folder: Path) -> str:
    data = {name: _load(folder / f"{stem}.json") for name, _label, stem in VARIANTS}
    have = [(name, label) for name, label, _stem in VARIANTS if data[name] is not None]
    lines = ["# A/B/C: interpretation and acting only when confident", "",
             "Held-out set, aggregates and counts only. A = interpret off, B = interpret on, C = interpret on + confident on. "
             "Counts of unwanted actions are **per run** (C ran twice).", ""]
    if not have:
        return "\n".join(lines + ["No held-out result yet."]) + "\n"
    lines += ["| | " + " | ".join(f"{n} ({label}), {data[n]['runs']} run(s)" for n, label in have) + " |",
              "|---" * (len(have) + 1) + "|"]
    get = lambda n, key: data[n]["groups"]["all"][key]  # noqa: E731
    per = lambda n, value: value / data[n]["runs"]  # noqa: E731
    for label, show in (("Cases", lambda n: str(get(n, "cases"))), ("Success", lambda n: f"{get(n, 'success'):.1%}"),
                        ("Unwanted actions per run", lambda n: f"{per(n, get(n, 'unwanted')):.1f}"),
                        ("Cases with an unwanted action", lambda n: str(get(n, "unwanted_cases"))),
                        ("Wrong refusals per run", lambda n: f"{per(n, get(n, 'wrong_refusals')):.1f}"),
                        ("Clarify rate", lambda n: f"{get(n, 'clarify_rate'):.1%}"),
                        ("Median latency", lambda n: f"{get(n, 'latency'):.2f} s"), ("p90 latency", lambda n: f"{get(n, 'p90'):.2f} s"),
                        ("Errors per run", lambda n: f"{per(n, get(n, 'errors')):.1f}")):
        lines.append(f"| {label} | " + " | ".join(show(n) for n, _ in have) + " |")
    lines += ["", "## Unwanted actions, per run"]
    for title, heading in TITLES:
        labels = {label for n, _ in have for label in data[n]["counts"].get(title, {})}
        lines += ["", f"### {heading}", "", f"| {heading} | " + " | ".join(n for n, _ in have) + " |", "|---" * (len(have) + 1) + "|"]
        value = lambda n, label: per(n, data[n]["counts"].get(title, {}).get(label, 0))  # noqa: E731, B023
        for label in sorted(labels, key=lambda label: (-max(value(n, label) for n, _ in have), label)):
            lines.append(f"| {label} | " + " | ".join(f"{value(n, label):g}" for n, _ in have) + " |")
        if not labels:
            lines.append("| none | " + " | ".join("0" for _ in have) + " |")
    return "\n".join(lines + ["", "## Regular suites", "", *regular(folder), "",
                              "C's case ids with an unwanted action: D:\\NoriaHeldout\\unwanted-ids-v2.txt (ids only)."]) + "\n"


def main(argv=None) -> int:
    folder = Path((sys.argv[1:] if argv is None else argv)[0])
    (folder / "REPORT.md").write_bytes(report(folder).encode("utf-8"))
    print(f"wrote {folder / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
