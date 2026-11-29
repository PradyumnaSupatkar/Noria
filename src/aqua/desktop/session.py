"""The fixed, killable UI Automation worker process (read-only window inspection)."""

import json
import subprocess
import sys

WORKER_TIMEOUT = 5.0


def run_worker(request):
    """Only this fixed Python worker can be started; no shell or arbitrary argv."""
    process = None
    try:
        encoded = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > 8192:
            return {"status": "error"}
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", "aqua.desktop.worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), shell=False,
        )
        output, _ = process.communicate(encoded, timeout=WORKER_TIMEOUT)
        if process.returncode != 0 or len(output) > 32768:
            return {"status": "error"}
        result = json.loads(output.decode("utf-8"))
        return result if type(result) is dict else {"status": "error"}
    except subprocess.TimeoutExpired:
        if process is not None:
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.communicate(timeout=.5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        return {"status": "timeout"}
    except KeyboardInterrupt:
        if process is not None:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            try:
                process.communicate(timeout=.5)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
        raise
    except OSError:
        return {"status": "unavailable"}
    except (ValueError, TypeError):
        return {"status": "error"}
    finally:
        if process is not None:
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
