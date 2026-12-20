"""Allow running via `python3 -m agentcost_guard`."""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
