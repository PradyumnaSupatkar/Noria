"""Bounded Python-only fixtures for the native integration suite."""

import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
from threading import Thread


ROOT = Path(__file__).resolve().parents[2]
GUARD = """
import socket
import subprocess

def blocked(*args, **kwargs):
    raise AssertionError("Native test children must not use sockets or launch processes.")

socket.create_connection = socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = blocked
subprocess.Popen = blocked
"""


class NativeProcess:
    def __init__(self, test, code, *args, env):
        self.test = test
        self.lines = Queue()
        self.errors = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        test.addCleanup(self.errors.close)
        child_env = {**env, "PYTHONPATH": os.pathsep.join(map(str, (ROOT / "src", ROOT / "tests"))),
                     "PYTHONIOENCODING": "utf-8"}
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-s", "-c", GUARD + code, *args], cwd=ROOT, env=child_env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors,
            text=True, encoding="utf-8",
        )
        self.reader = Thread(target=self._read, daemon=True)
        test.addCleanup(self.close)
        self.reader.start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line.strip())
        finally:
            self.lines.put(None)

    def _errors(self):
        self.errors.seek(0)
        return self.errors.read()

    def line(self, timeout=10):
        try:
            line = self.lines.get(timeout=timeout)
        except Empty:
            self.kill()
            self.test.fail(f"Native child emitted no status within {timeout}s:\n{self._errors()}")
        if line is None:
            self.test.fail(f"Native child exited before emitting a status:\n{self._errors()}")
        return line

    def proceed(self):
        self.proc.stdin.write("\n")
        self.proc.stdin.flush()

    def finish(self, timeout=10):
        self.test.assertEqual(self.proc.wait(timeout), 0, self._errors())

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)

    def close(self):
        self.kill()
        self.reader.join(10)
        self.proc.stdin.close()
        self.proc.stdout.close()
