"""包级 CLI 入口（支持 python -m app）。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
