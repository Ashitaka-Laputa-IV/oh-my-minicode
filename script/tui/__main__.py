from __future__ import annotations

import sys

from .app import OmnTuiApp
from .store import InstanceLock, default_state_root


def main() -> int:
    root = default_state_root()
    lock = InstanceLock(root)
    if not lock.acquire():
        print("another TUI is running", file=sys.stderr)
        return 1
    try:
        OmnTuiApp(state_root=root).run()
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
