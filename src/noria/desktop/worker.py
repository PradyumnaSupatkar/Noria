"""Fixed UIA worker: one window read or one control action per process."""

from contextlib import redirect_stdout
import json
import sys

MAX_INPUT_BYTES = 8192
MAX_OUTPUT_BYTES = 131072  # A read of up to 150 controls with their state.


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("Oversized request")
        request = json.loads(raw.decode("utf-8"))
        # Library diagnostic output must not become protocol/UI observation data.
        with redirect_stdout(sys.stderr):
            operation = request.get("operation") if type(request) is dict else None
            if operation == "read_handle":
                from .backend import read_handle
                result = read_handle(request)
            elif operation == "act_handle":
                from .backend import act_handle
                result = act_handle(request)
            elif operation == "explorer_selection":
                from .backend import explorer_selection
                result = explorer_selection(request)
            else:
                result = {"status": "error"}
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_OUTPUT_BYTES:
            raise ValueError("Oversized result")
    except Exception:
        encoded = b'{"status":"error"}'
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
