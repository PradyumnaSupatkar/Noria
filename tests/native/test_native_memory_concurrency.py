import os
from pathlib import Path
import tempfile
import unittest

from noria.memory.store import MemoryStore
from native_process import NativeProcess
from test_memory_store import FakeProtector


WORKER = """
from pathlib import Path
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
        self.env = {**os.environ, "LOCALAPPDATA": root.name}

    def worker(self, mode, *values):
        proc = NativeProcess(self, WORKER, str(self.path), mode, *values, env=self.env)
        self.assertEqual(proc.line(), "ready")
        return proc

    def test_concurrent_writers_and_deleter_preserve_all_unrelated_records(self):
        keep, _ = self.store.add_fact("Fixture to keep")
        removed = [self.store.add_fact(f"Remove fixture {i}")[0].id for i in range(10)]
        workers = [self.worker("add", *(f"{group}-{i}" for i in range(12))) for group in range(3)]
        workers.append(self.worker("delete", *removed))
        for worker in workers:
            worker.proceed()
        for worker in workers:
            worker.finish(timeout=20)
        entries = self.store.entries()
        self.assertEqual({entry.text for entry in entries}, {keep.text} | {
            f"Fixture {group}-{i}." for group in range(3) for i in range(12)})
        ids = {entry.id for entry in entries}
        self.assertEqual(len(ids), len(entries))
        self.assertTrue(ids.isdisjoint(removed))
        self.assertEqual(self.store.data.next_id, 48)

    def test_process_death_releases_lock_without_saving_provisional_data(self):
        original, _ = self.store.add_fact("Fixture before the crash")
        before = self.path.read_bytes()
        worker = self.worker("crash", "uncommitted")
        worker.proceed()
        self.assertEqual(worker.line(), "encrypted")
        worker.kill()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.entries(), [original])
        self.assertEqual(self.store.add_fact("Fixture after recovery")[0].id, "f2")
