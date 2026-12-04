"""Exercise native lease operations in a namespace unique to each test."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

from native_process import NativeProcess

ISOLATE = r"""
import ctypes
from ctypes import wintypes
import os
from noria.browser.winpipe import current_user_sid

production_name = r"Local\Noria.Capture." + current_user_sid()
lease_name = production_name + ".Test." + os.environ["NORIA_LEASE_TEST_ID"]
load_dll = ctypes.WinDLL

def isolated_dll(name, *args, **kwargs):
    dll = load_dll(name, *args, **kwargs)
    if name.casefold() == "kernel32":
        create = dll.CreateMutexW
        create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE

        def isolated_create(attributes, owner, requested_name):
            assert requested_name == production_name
            return create(attributes, owner, lease_name)

        dll.CreateMutexW = isolated_create
    return dll

ctypes.WinDLL = isolated_dll
"""


DESKTOP = """
from noria.audio.lease import acquire, CaptureBusy
try:
    assert acquire()
    print("held", flush=True)
except CaptureBusy:
    print("busy", flush=True)
    raise SystemExit(0)
input()
"""

CLI = """
from contextlib import redirect_stderr
from io import StringIO
from noria.cli import main
errors = StringIO()
with redirect_stderr(errors):
    try:
        result = main(["mic-levels", "--wake-score", ".5"])
    except SystemExit as exc:
        assert exc.code == 2 and "require --check-wake" in errors.getvalue()
        result = None
if result == 1:
    assert "Another Noria is already listening" in errors.getvalue()
    print("busy", flush=True)
elif result is None:
    print("held", flush=True)
    input()
else:
    raise AssertionError(result)
"""

FAILURE = r"""
import ctypes
from ctypes import wintypes
from noria.audio.lease import acquire, CaptureUnavailable
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel.CreateEventW.restype = wintypes.HANDLE
handle = kernel.CreateEventW(None, False, False, lease_name)
assert handle, ctypes.get_last_error()
try:
    acquire()
except CaptureUnavailable:
    print("failed closed", flush=True)
else:
    raise AssertionError("An event occupying the mutex name must prevent acquisition")
"""


@unittest.skipUnless(sys.platform == "win32", "Requires Windows named objects")
class CaptureLeaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.env = {**os.environ, "LOCALAPPDATA": directory.name,
                    "NORIA_LEASE_TEST_ID": Path(directory.name).name}

    def launch(self, code):
        return NativeProcess(self, ISOLATE + code, env=self.env)

    def expect(self, proc, status):
        self.assertEqual(proc.line(), status)

    def test_desktop_first_and_normal_release(self):
        held = self.launch(DESKTOP)
        self.expect(held, "held")
        self.expect(self.launch(CLI), "busy")
        held.proceed()
        held.finish()
        self.expect(self.launch(CLI), "held")

    def test_cli_first_and_cleanup_after_kill(self):
        cli = self.launch(CLI)
        self.expect(cli, "held")
        self.expect(self.launch(DESKTOP), "busy")
        cli.kill()
        self.expect(self.launch(DESKTOP), "held")

    def test_concurrent_acquisition_has_one_winner(self):
        contenders = [self.launch(DESKTOP) for _ in range(5)]
        self.assertCountEqual([p.line() for p in contenders],
                              ["held", "busy", "busy", "busy", "busy"])

    def test_invalid_type_at_same_name_fails_closed(self):
        self.expect(self.launch(FAILURE), "failed closed")
