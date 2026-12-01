"""One-time move of the per-user folder from before the rename: %LOCALAPPDATA%\\Aqua -> %LOCALAPPDATA%\\Noria.

Everything is copied, never moved, and the copy is checked before it counts:

- every copied file has the same SHA-256 as its original;
- memory\\memory.bin (DPAPI, current user) still decrypts in its new place, holds the same facts and preferences,
  and every fact is still recalled by its own words;
- wake.json still parses to the same settings.

Only then is a note (MOVED-TO-NORIA.txt) left in the old folder; its presence means "done" and the old folder is
never read again. If any check fails, the copies made by this attempt are removed again (the old folder is never
changed), Noria says why, and the next start tries again. The old folder is never deleted: the user can delete it
after reading the note.

browser-bridge\\ is not copied: ``noria setup-browser`` writes a new native host there, and the old registration keeps
pointing at the old folder until that new host is set up and checked.
"""

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil

from .paths import data_dir, legacy_data_dir

NOTE_NAME = "MOVED-TO-NORIA.txt"
NOT_COPIED = frozenset({"browser-bridge"})
MEMORY_FILE = Path("memory") / "memory.bin"
WAKE_FILE = Path("wake.json")


@dataclass
class MigrationResult:
    status: str                    # "none" (no old folder), "already" (note present), "done", "failed"
    old: Path
    new: Path
    copied: list[Path] = field(default_factory=list)
    kept: list[Path] = field(default_factory=list)       # Already in the new folder; the new one was kept.
    problems: list[str] = field(default_factory=list)
    memory_entries: int | None = None                    # Facts and preferences checked after the copy.

    def message(self) -> str:
        if self.status == "done":
            parts = [f"Moved your Aqua data to {self.new} ({len(self.copied)} file{'s' * (len(self.copied) != 1)}"
                     + (f", memory checked: {self.memory_entries} entr{'y' if self.memory_entries == 1 else 'ies'}"
                        if self.memory_entries is not None else "") + ")."]
            if self.kept:
                parts.append(f"Kept the newer copy already in {self.new.name} of: "
                             + ", ".join(str(path) for path in self.kept) + ".")
            parts.append(f"The old folder {self.old} is no longer used; see {NOTE_NAME} there.")
            return " ".join(parts)
        if self.status == "failed":
            return (f"Could not move your Aqua data to {self.new}: {'; '.join(self.problems)}. Nothing was changed in "
                    f"{self.old}; Noria will try again next time it starts.")
        return ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _files(old: Path) -> list[Path]:
    out = []
    for path in sorted(old.rglob("*")):
        relative = path.relative_to(old)
        if path.is_file() and relative.parts[0] not in NOT_COPIED and relative != Path(NOTE_NAME):
            out.append(relative)
    return out


def _check_memory(old: Path, new: Path, protector) -> tuple[list[str], int | None]:
    """The copied memory decrypts and recalls exactly what the original does."""
    from .memory.store import MemoryError_, MemoryStore

    try:
        before = MemoryStore(old / MEMORY_FILE, protector)
    except MemoryError_:
        # Unreadable before the move as well (another Windows user, a damaged file): the byte-for-byte copy is
        # all that can be promised, and memory reports the same problem it always did.
        return [], None
    try:
        after = MemoryStore(new / MEMORY_FILE, protector)
    except MemoryError_ as exc:
        return [f"the copied memory does not decrypt ({exc})"], None
    if [repr(entry) for entry in before.entries()] != [repr(entry) for entry in after.entries()]:
        return ["the copied memory holds different entries"], None
    if after.data.next_id != before.data.next_id:
        return ["the copied memory's next id differs"], None
    for fact in after.data.facts:
        recalled = after.relevant_facts(fact.text, limit=len(after.data.facts), max_chars=1 << 30)
        if before.relevant_facts(fact.text, limit=len(before.data.facts), max_chars=1 << 30) and fact not in recalled:
            return [f"the copied memory does not recall fact {fact.id}"], None
    for preference in after.data.preferences:
        if after.browser_for(preference.site or None) != before.browser_for(preference.site or None):
            return [f"the copied memory does not apply preference {preference.id}"], None
    return [], len(after.entries())


def _check_wake(old: Path, new: Path) -> list[str]:
    try:
        same = json.loads((old / WAKE_FILE).read_text(encoding="utf-8")) == \
            json.loads((new / WAKE_FILE).read_text(encoding="utf-8"))
    except ValueError:
        return []  # Not valid before either; the defaults apply in both places.
    return [] if same else ["the copied wake.json reads differently"]


def _note(old: Path, new: Path, result: MigrationResult, now: datetime) -> str:
    lines = [
        "Aqua is now called Noria.",
        "",
        f"On {now:%Y-%m-%d %H:%M} everything in this folder was copied to:",
        f"  {new}",
        "and checked there (every file's SHA-256; your memory decrypts and recalls the same entries; wake settings).",
        "",
        "Noria no longer reads or writes this folder. It is left here only so nothing is lost; you can delete it.",
        "browser-bridge was not copied: run `noria setup-browser --browser <brave|chrome>` to register the new host.",
    ]
    if result.kept:
        lines += ["", "These were already in the new folder, so the new copies were kept (the old ones are still here):",
                  *(f"  {path}" for path in result.kept)]
    return "\r\n".join(lines) + "\r\n"


def migrate(old: Path | None = None, new: Path | None = None, *, protector=None, now=datetime.now) -> MigrationResult:
    """Copy and verify once; see the module docstring. Never raises for file problems: they are in the result."""
    old = old if old is not None else legacy_data_dir()
    new = new if new is not None else data_dir()
    result = MigrationResult("none", old, new)
    if not old.is_dir():
        return result
    if (old / NOTE_NAME).exists():
        result.status = "already"
        return result
    try:
        for relative in _files(old):
            source, target = old / relative, new / relative
            if target.exists():
                result.kept.append(relative)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".migrating")
            shutil.copy2(source, partial)
            os.replace(partial, target)
            result.copied.append(relative)
        for relative in result.copied:
            if _sha256(old / relative) != _sha256(new / relative):
                result.problems.append(f"{relative} differs after copying")
        if MEMORY_FILE in result.copied and not result.problems:
            problems, result.memory_entries = _check_memory(old, new, protector)
            result.problems += problems
        if WAKE_FILE in result.copied and not result.problems:
            result.problems += _check_wake(old, new)
        if not result.problems:
            (old / NOTE_NAME).write_text(_note(old, new, result, now()), encoding="utf-8", newline="")
    except OSError as exc:
        result.problems.append(str(exc))
    if result.problems:
        result.status = "failed"
        for relative in result.copied:
            try:
                (new / relative).unlink()
            except OSError:
                pass
        result.copied = []
        return result
    result.status = "done"
    return result


def run_once(out=print) -> MigrationResult:
    """At startup: migrate if needed and say what happened (nothing once it is done)."""
    result = migrate()
    if result.status in ("done", "failed"):
        out(result.message())
    return result
