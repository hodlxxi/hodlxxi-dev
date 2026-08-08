"""Trusted exec shim: enter Landlock after namespace setup, then run argv directly."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Direct script execution sets sys.path to this package directory, not its parent.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hodl_dev.sandbox import apply_landlock  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    roots: list[Path] = []
    while len(arguments) >= 2 and arguments[0] == "--writable-root":
        arguments.pop(0)
        roots.append(Path(arguments.pop(0)))
    if not arguments or arguments.pop(0) != "--" or not arguments:
        print("invalid sandbox runner arguments", file=sys.stderr)
        return 125
    apply_landlock(roots, deny_tcp_network=True)
    os.execvpe(arguments[0], arguments, dict(os.environ))
    return 125


if __name__ == "__main__":
    raise SystemExit(main())
