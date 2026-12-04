import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from noria.memory.store import DpapiProtector, MemoryError_, MemoryStore
from test_memory_store import FakeProtector


class MemoryConcurrencyTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "memory.bin"
        self.store = MemoryStore(self.path, FakeProtector())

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
