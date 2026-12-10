"""向后兼容入口（python -m app.chat），核心实现已迁移至 app.cli 与 app.engine。"""

from .cli import main
from .engine import MAX_TOOL_ROUNDS, SYSTEM_PROMPT, new_messages

_new_messages = new_messages

__all__ = ["MAX_TOOL_ROUNDS", "SYSTEM_PROMPT", "_new_messages", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
