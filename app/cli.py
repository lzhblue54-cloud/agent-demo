"""CLI 交互适配器：异步事件流渲染、终端人工确认与 REPL 循环。"""

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openai import AsyncOpenAI

from .engine import AgentEngine, new_messages
from .events import (
    ApprovalHandler,
    ApprovalRequired,
    ErrorEvent,
    ReasoningDelta,
    TokenDelta,
    ToolCallEnd,
    TurnCompleted,
)
from .tools import build_default_registry


def _configure_console_encoding() -> None:
    """尽可能将控制台输入输出切换为 UTF-8，避免中文乱码。"""
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                # 某些被重定向或包装的流不支持重新配置编码。
                pass


async def cli_approval_handler(name: str, arguments: dict[str, object]) -> bool:
    """在终端展示副作用工具待执行参数，并等待用户输入 y 确认。"""
    if name == "send_email":
        print("即将发送邮件")
        print(f"收件人: {arguments.get('to', '')}")
        print(f"主题: {arguments.get('subject', '')}")
        print(f"正文: {arguments.get('body', '')}")
        prompt = "确认发送？(y/N) "
    else:
        formatted = json.dumps(arguments, ensure_ascii=False, indent=2)
        print(f"即将执行受限工具 {name}：\n{formatted}")
        prompt = "确认执行？(y/N) "

    confirmation = await asyncio.to_thread(input, prompt)
    return confirmation.strip().lower() == "y"


async def render_turn(
    engine: AgentEngine,
    messages: list[dict[str, object]],
    *,
    show_reasoning: bool = False,
    approval_handler: ApprovalHandler = cli_approval_handler,
) -> int:
    """消费引擎事件流并实时渲染到终端，返回退出码（0 成功，1 失败）。"""
    on_open_line = False
    reasoning_header_printed = False

    async for event in engine.run_turn(messages, approval_handler=approval_handler):
        if isinstance(event, ReasoningDelta):
            if show_reasoning:
                if not reasoning_header_printed:
                    print("[思考] ", end="", flush=True)
                    reasoning_header_printed = True
                print(event.text, end="", flush=True)
                on_open_line = True
        elif isinstance(event, TokenDelta):
            if reasoning_header_printed:
                print()
                reasoning_header_printed = False
                on_open_line = False
            print(event.text, end="", flush=True)
            on_open_line = True
        elif isinstance(event, ApprovalRequired):
            if on_open_line:
                print()
                on_open_line = False
                reasoning_header_printed = False
        elif isinstance(event, ToolCallEnd):
            if on_open_line:
                print()
                on_open_line = False
                reasoning_header_printed = False
            print(
                f"[tool] {event.name}({event.arguments}) -> {event.result} "
                f"({event.duration_ms:.0f}ms)"
            )
        elif isinstance(event, ErrorEvent):
            if on_open_line:
                print()
            print(event.message)
            return 1
        elif isinstance(event, TurnCompleted):
            if on_open_line:
                print()

    return 0


async def _run_repl(engine: AgentEngine, *, show_reasoning: bool = False) -> int:
    """运行共享上下文的交互式多轮对话。"""
    messages = new_messages()
    print("输入问题，/exit 退出，/reset 清空上下文")

    while True:
        try:
            user_input = await asyncio.to_thread(input, "你> ")
        except EOFError:
            print()
            return 0

        command = user_input.strip().lower()
        if command in {"/exit", "/quit"}:
            return 0
        if command == "/reset":
            messages = new_messages()
            print("上下文已清空")
            continue
        if not user_input.strip():
            continue

        messages.append({"role": "user", "content": user_input})
        status = await render_turn(engine, messages, show_reasoning=show_reasoning)
        if status != 0:
            return status


def _parse_args(argv: list[str]) -> tuple[bool, list[str]]:
    """解析可选标志与位置参数，保持与单轮文本参数完全兼容。"""
    show_reasoning = False
    prompt_parts: list[str] = []
    for arg in argv:
        if arg == "--show-reasoning" and not prompt_parts:
            show_reasoning = True
        else:
            prompt_parts.append(arg)
    return show_reasoning, prompt_parts


async def _main_async(argv: list[str] | None = None) -> int:
    """加载环境配置，初始化异步客户端与引擎并执行单轮或交互模式。"""
    project_root = Path(__file__).resolve().parent.parent
    load_dotenv(project_root / ".env")

    required = {
        "LLM_API_KEY": os.getenv("LLM_API_KEY"),
        "LLM_BASE_URL": os.getenv("LLM_BASE_URL"),
        "MODEL": os.getenv("MODEL"),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        print(f"缺少必需的环境变量：{', '.join(missing)}")
        return 2

    show_reasoning, prompt_parts = _parse_args(
        sys.argv[1:] if argv is None else argv
    )

    client = AsyncOpenAI(
        api_key=required["LLM_API_KEY"],
        base_url=required["LLM_BASE_URL"],
    )
    try:
        async with httpx.AsyncClient() as http_client:
            registry = build_default_registry(http_client=http_client)
            engine = AgentEngine(
                client=client,
                model=required["MODEL"] or "",
                registry=registry,
            )
            if not prompt_parts:
                return await _run_repl(engine, show_reasoning=show_reasoning)

            messages = new_messages()
            messages.append({"role": "user", "content": " ".join(prompt_parts)})
            return await render_turn(
                engine, messages, show_reasoning=show_reasoning
            )
    finally:
        await client.close()


def main(argv: list[str] | None = None) -> int:
    """CLI 入口，捕获中断并安静退出。"""
    _configure_console_encoding()
    try:
        return asyncio.run(_main_async(argv))
    except KeyboardInterrupt:
        print()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
