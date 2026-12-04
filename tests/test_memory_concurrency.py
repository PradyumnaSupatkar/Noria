import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from noria.memory.store import DpapiProtector, MemoryError_, MemoryStore
from test_memory_store import FakeProtector


WORKER = """
from pathlib import Path
import json
import sys
from noria.memory.store import MemoryStore
from test_memory_store import FakeProtector

class PausingProtector(FakeProtector):
    def protect(self, payload):
        encrypted = super().protect(payload)
        print("encrypted", flush=True)
        input()
        return encrypted

path, mode, *values = sys.argv[1:]
store = MemoryStore(Path(path), PausingProtector() if mode == "crash" else FakeProtector())
print("ready", flush=True)
input()
if mode == "delete":
    for ident in values:
        assert store.forget(ident) is not None
else:
    for value in values:
        store.add_fact("Fixture " + value)
"""


class MemoryConcurrencyTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "memory.bin"
        self.store = MemoryStore(self.path, FakeProtector())

    def worker(self, mode, *values):
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", WORKER, str(self.path), mode, *values],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop, proc)
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=15)

    @staticmethod
    def proceed(proc):
        proc.stdin.write("\n")
        proc.stdin.flush()

    def test_concurrent_writers_and_deleter_preserve_all_unrelated_records(self):
        keep, _ = self.store.add_fact("Fixture to keep")
        removed = [self.store.add_fact(f"Remove fixture {i}")[0].id for i in range(10)]
        workers = [self.worker("add", *(f"{group}-{i}" for i in range(12))) for group in range(3)]
        workers.append(self.worker("delete", *removed))
        for worker in workers:
            self.proceed(worker)
        for worker in workers:
            _, errors = worker.communicate(timeout=20)
            self.assertEqual(worker.returncode, 0, errors)
        entries = self.store.entries()
        self.assertEqual({entry.text for entry in entries}, {keep.text} | {
            f"Fixture {group}-{i}." for group in range(3) for i in range(12)})
        ids = {entry.id for entry in entries}
        self.assertEqual(len(ids), len(entries))
        self.assertTrue(ids.isdisjoint(removed))
        self.assertEqual(self.store.data.next_id, 48)

    def test_observers_refresh_facts_and_browser_preferences(self):
        other = MemoryStore(self.path, FakeProtector())
        self.assertEqual(other.entries(), [])
        fact, _ = self.store.add_fact("Fixture about violins")
        self.store.set_preference("browser", "github", "Chrome")
        self.assertEqual(other.relevant_facts("violins"), [fact])
        self.assertEqual(other.browser_for("github"), "Chrome")
        other.forget(fact.id)
        self.assertEqual(self.store.relevant_facts("violins"), [])
        other.clear()
        self.assertEqual(self.store.entries(), [])
        self.assertEqual(self.store.add_fact("Another fixture")[0].id, "f3")

    def test_process_death_releases_lock_without_saving_provisional_data(self):
        original, _ = self.store.add_fact("Fixture before the crash")
        before = self.path.read_bytes()
        worker = self.worker("crash", "uncommitted")
        self.proceed(worker)
        self.assertEqual(worker.stdout.readline().strip(), "encrypted")
        worker.kill()
        worker.wait(10)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.entries(), [original])
        self.assertEqual(self.store.add_fact("Fixture after recovery")[0].id, "f2")

    def test_replace_failure_preserves_bytes_and_discards_temporary_file(self):
        fact, _ = self.store.add_fact("Original fixture")
        before = self.path.read_bytes()
        with patch("noria.memory.store.os.replace", side_effect=PermissionError):
            with self.assertRaises(MemoryError_):
                self.store.add_fact("Failed fixture")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.entries(), [fact])
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        self.assertEqual(self.store.add_fact("Retry fixture")[0].id, "f2")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_loads_legacy_dpapi_file_and_preserves_records(self):
        protector = DpapiProtector()
        body = {"version": 1, "facts": [{"id": "f7", "text": "Legacy fixture.", "created": 10.0}],
                "preferences": [{"id": "p8", "kind": "browser", "site": "", "value": "Chrome", "created": 11.0}],
                "next_id": 9}
        self.path.write_bytes(protector.protect(json.dumps(body).encode()))
        before = self.path.read_bytes()
        store = MemoryStore(self.path, protector)
        self.assertEqual(store.browser_for(None), "Chrome")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(store.add_fact("New fixture")[0].id, "f9")
        raw = self.path.read_bytes()
        self.assertNotIn(b"Legacy fixture", raw)
        after = json.loads(protector.unprotect(raw))
        self.assertEqual(after["facts"][0]["text"], "Legacy fixture.")
        self.assertEqual(after["preferences"], body["preferences"])
        self.assertEqual(after["next_id"], 10)
