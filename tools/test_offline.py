"""Run Noria's deterministic tests, or explicitly select the native process suite.

This runner never contacts Ollama or opens applications. Live, execution-disabled
model checks are the separate opt-in benchmark_agent.py.
"""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test*.py", help="unittest discovery filename pattern")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--native", action="store_true",
                        help="run only the isolated native subprocess tests")
    args = parser.parse_args(argv)
    tests = Path(__file__).resolve().parents[1] / "tests"
    # Running a file under tools/ otherwise omits the repository root, which
    # the diagnostic-script regression tests import as the tools namespace.
    sys.path[:0] = [str(tests.parent), str(tests)]
    # Never the real %LOCALAPPDATA%\Noria (or the old Aqua folder): tests that reach the CLI start see an empty one.
    blocked = AssertionError("Automated tests must not use real sockets or launch processes.")
    with ExitStack() as restrictions:
        scratch = restrictions.enter_context(tempfile.TemporaryDirectory(prefix="noria-tests-"))
        restrictions.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": scratch}))
        for obj, name in ((socket, "create_connection"), (socket.socket, "connect"),
                          (socket.socket, "connect_ex"), (socket, "getaddrinfo")):
            restrictions.enter_context(patch.object(obj, name, side_effect=blocked))
        if not args.native:
            restrictions.enter_context(patch.object(subprocess, "Popen", side_effect=blocked))
        # This directory intentionally has no __init__.py. Restricted discovery
        # does not descend into it; only --native discovers those test modules.
        start = tests / "native" if args.native else tests
        suite = unittest.defaultTestLoader.discover(str(start), pattern=args.pattern)
        if not suite.countTestCases():
            parser.error(f"No tests matched {args.pattern!r} in {start.name}")
        result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
