"""Aqua is now Noria. This package only keeps ``python -m aqua`` (and the ``aqua`` command) working for now."""

NOTICE = "Aqua is now called Noria: use `noria` or `python -m noria` (this alias will be removed)."


def main(argv=None) -> int:
    import sys

    print(NOTICE, file=sys.stderr)
    from noria.cli import main as noria_main

    return noria_main(argv)
