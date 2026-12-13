"""CLI 交互适配器：异步事件流渲染、终端人工确认与 REPL 循环。"""

import asyncio
import json
import os
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openai import AsyncOpenAI
from prompt_toolkit import PromptSession
from prompt_toolkit.history import InMemoryHistory

from .engine import AgentEngine, new_messages
from .events import (
    ApprovalHandler,
    ApprovalRequired,
    ContextCompacted,
    ErrorEvent,
    ReasoningDelta,
    TokenDelta,
    ToolCallEnd,
    TurnCompleted,
)
from .mcp_client import MCPClientManager, load_mcp_config
from .policy import PolicyEngine, PolicyMode
from .session import SessionStore
from .tools import build_default_registry
from .trace import SessionStats, TraceStore


def _configure_console_encoding() -> None:
    """尽可能将控制台输出切换为 UTF-8，避免中文乱码，同时不干扰交互式 stdin。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                # 某些被重定向或包装的流不支持重新配置编码。
                pass


def _is_interactive_tty() -> bool:
    """判断标准输入输出是否均为真实交互式终端。"""
    return bool(
        getattr(sys.stdin, "isatty", lambda: False)()
        and getattr(sys.stdout, "isatty", lambda: False)()
    )


async def _prompt_line(
    prompt: str, *, session: PromptSession[str] | None = None
) -> str:
    """在真实终端下使用 prompt_toolkit 异步读取一行，否则退回内置 input。"""
    if session is not None:
        return await session.prompt_async(prompt)
    if _is_interactive_tty():
        local_session: PromptSession[str] = PromptSession()
        return await local_session.prompt_async(prompt)
    return await asyncio.to_thread(input, prompt)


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

    confirmation = await _prompt_line(prompt)
    return confirmation.strip().lower() == "y"


def _format_compaction_notice(
    before_tokens: int,
    after_tokens: int,
    dropped_groups: int,
    used_summary: bool,
) -> str:
    saved_pct = (
        (1 - after_tokens / before_tokens) * 100 if before_tokens > 0 else 0.0
    )
    mode = "滚动摘要" if used_summary else "安全裁剪"
    return (
        f"[context] 已压缩（{mode}）：{before_tokens} -> {after_tokens} tokens"
        f"（节省 {saved_pct:.1f}%，压缩 {dropped_groups} 轮）"
    )


async def render_turn(
    engine: AgentEngine,
    messages: list[dict[str, object]],
    *,
    show_reasoning: bool = False,
    approval_handler: ApprovalHandler = cli_approval_handler,
    on_compacted: Callable[[ContextCompacted], None] | None = None,
    on_completed: Callable[[TurnCompleted], None] | None = None,
) -> int:
    """消费引擎事件流并实时渲染到终端，返回退出码（0 成功，1 失败）。"""
    on_open_line = False
    reasoning_header_printed = False

    async for event in engine.run_turn(messages, approval_handler=approval_handler):
        if isinstance(event, ContextCompacted):
            if on_open_line:
                print()
                on_open_line = False
                reasoning_header_printed = False
            print(
                _format_compaction_notice(
                    event.before_tokens,
                    event.after_tokens,
                    event.dropped_groups,
                    event.used_summary,
                )
            )
            if on_compacted is not None:
                on_compacted(event)
        elif isinstance(event, ReasoningDelta):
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
            tag = "[tool][熔断]" if event.circuit_broken else "[tool]"
            print(
                f"{tag} {event.name}({event.arguments}) -> {event.result} "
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
            if on_completed is not None:
                on_completed(event)

    return 0


async def _run_repl(
    engine: AgentEngine,
    *,
    show_reasoning: bool = False,
    session: PromptSession[str] | None = None,
    store: SessionStore | None = None,
    resume_id: str | None = None,
    initial_messages: list[dict[str, object]] | None = None,
    mcp_manager: MCPClientManager | None = None,
) -> int:
    """运行共享上下文的交互式多轮对话，支持持久化、恢复与手动压缩。"""
    messages = (
        list(initial_messages) if initial_messages is not None else new_messages()
    )
    active_store = store or SessionStore()
    trace_store = TraceStore(active_store.sessions_dir)
    stats = SessionStats()
    active_session_id = resume_id

    active_session = session
    if active_session is None and _is_interactive_tty():
        active_session = PromptSession(history=InMemoryHistory())

    if resume_id is not None:
        print(f"已恢复会话 {resume_id}（当前共 {len(messages)} 条消息）")
    print(
        "输入问题，/exit 退出，/reset 清空，/compact 压缩，/sessions 历史，"
        "/trace 链路，/stats 统计，/mcp 工具"
    )

    while True:
        try:
            user_input = await _prompt_line("你> ", session=active_session)
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        command = user_input.strip().lower()
        if command in {"/exit", "/quit"}:
            return 0
        if command == "/reset":
            messages = new_messages()
            active_session_id = None
            stats = SessionStats()
            print("上下文已清空")
            continue
        if command == "/trace":
            print(stats.format_last_trace())
            continue
        if command == "/stats":
            print(stats.format_stats())
            continue
        if command == "/mcp":
            if mcp_manager is None:
                print(
                    "当前未连接任何 MCP Server"
                    "（可在项目根目录创建 .mcp.json 或传入 --mcp-config）"
                )
            else:
                print(mcp_manager.format_status())
            continue
        if command == "/sessions":
            sessions = active_store.list_sessions(limit=10)
            if not sessions:
                print("暂无历史会话")
            else:
                for item in sessions:
                    print(
                        f"- {item.session_id} | {item.message_count} 条消息 | "
                        f"{item.updated_at} | {item.preview}"
                    )
            continue
        if command == "/compact":
            result = await engine.compact(messages, force=True)
            if not result.compacted:
                print("当前对话较短，暂无可压缩的历史轮次")
            else:
                print(
                    _format_compaction_notice(
                        result.before_tokens,
                        result.after_tokens,
                        result.dropped_groups,
                        result.used_summary,
                    )
                )
                if active_session_id is not None:
                    active_store.append_snapshot(active_session_id, messages)
            continue
        if not user_input.strip():
            continue

        if active_session_id is None:
            active_session_id = active_store.create_session(initial_messages=messages)

        user_message: dict[str, object] = {"role": "user", "content": user_input}
        messages.append(user_message)
        active_store.append_message(active_session_id, user_message)
        turn_start_idx = len(messages)
        compacted_in_turn = False

        def _mark_compacted(_event: ContextCompacted) -> None:
            nonlocal compacted_in_turn
            compacted_in_turn = True

        def _record_completed(
            event: TurnCompleted,
            *,
            current_stats: SessionStats = stats,
            session_id: str | None = active_session_id,
        ) -> None:
            if event.trace is not None:
                current_stats.record(event.trace)
                if session_id is not None:
                    trace_store.append_trace(session_id, event.trace)

        status = await render_turn(
            engine,
            messages,
            show_reasoning=show_reasoning,
            on_compacted=_mark_compacted,
            on_completed=_record_completed,
        )
        if compacted_in_turn:
            active_store.append_snapshot(active_session_id, messages)
        else:
            for msg in messages[turn_start_idx:]:
                active_store.append_message(active_session_id, msg)

        if status != 0:
            return status


def _parse_policy_mode(raw: str) -> PolicyMode:
    try:
        return PolicyMode(raw.strip().lower())
    except ValueError as exc:
        raise ValueError(
            f"不支持的策略模式 '{raw}'，可选值为 default / strict / dry-run"
        ) from exc


def _parse_args(
    argv: list[str],
) -> tuple[bool, str | None, PolicyMode, str | None, list[str]]:
    """解析可选标志与位置参数，支持 --show-reasoning、--resume、--policy 与 --mcp-config。"""
    show_reasoning = False
    resume_ref: str | None = None
    policy_mode = PolicyMode.DEFAULT
    mcp_config: str | None = None
    prompt_parts: list[str] = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if not prompt_parts and arg == "--show-reasoning":
            show_reasoning = True
        elif not prompt_parts and arg == "--resume":
            if idx + 1 >= len(argv) or not argv[idx + 1].strip():
                raise ValueError("--resume 需要指定会话 ID 或 last")
            idx += 1
            resume_ref = argv[idx].strip()
        elif not prompt_parts and arg.startswith("--resume="):
            value = arg.split("=", 1)[1].strip()
            if not value:
                raise ValueError("--resume 需要指定会话 ID 或 last")
            resume_ref = value
        elif not prompt_parts and arg == "--policy":
            if idx + 1 >= len(argv) or not argv[idx + 1].strip():
                raise ValueError("--policy 需要指定 default / strict / dry-run")
            idx += 1
            policy_mode = _parse_policy_mode(argv[idx])
        elif not prompt_parts and arg.startswith("--policy="):
            value = arg.split("=", 1)[1].strip()
            if not value:
                raise ValueError("--policy 需要指定 default / strict / dry-run")
            policy_mode = _parse_policy_mode(value)
        elif not prompt_parts and arg == "--mcp-config":
            if idx + 1 >= len(argv) or not argv[idx + 1].strip():
                raise ValueError("--mcp-config 需要指定配置文件路径")
            idx += 1
            mcp_config = argv[idx].strip()
        elif not prompt_parts and arg.startswith("--mcp-config="):
            value = arg.split("=", 1)[1].strip()
            if not value:
                raise ValueError("--mcp-config 需要指定配置文件路径")
            mcp_config = value
        else:
            prompt_parts.append(arg)
        idx += 1
    return show_reasoning, resume_ref, policy_mode, mcp_config, prompt_parts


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

    try:
        show_reasoning, resume_ref, policy_mode, mcp_config, prompt_parts = _parse_args(
            sys.argv[1:] if argv is None else argv
        )
    except ValueError as exc:
        print(str(exc))
        return 2

    mcp_configs = []
    try:
        if mcp_config is not None:
            mcp_configs = load_mcp_config(Path(mcp_config))
        elif (project_root / ".mcp.json").is_file():
            mcp_configs = load_mcp_config(project_root / ".mcp.json")
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc))
        return 2

    store = SessionStore()
    resume_id: str | None = None
    initial_messages: list[dict[str, object]] | None = None
    if resume_ref is not None:
        try:
            resume_id = store.resolve_session_id(resume_ref)
            initial_messages = store.load_messages(resume_id)
        except (FileNotFoundError, ValueError) as exc:
            print(str(exc))
            return 2

    client = AsyncOpenAI(
        api_key=required["LLM_API_KEY"],
        base_url=required["LLM_BASE_URL"],
    )
    try:
        async with AsyncExitStack() as exit_stack:
            http_client = await exit_stack.enter_async_context(httpx.AsyncClient())
            registry = build_default_registry(http_client=http_client)
            mcp_manager = MCPClientManager(exit_stack)
            if mcp_configs:
                await mcp_manager.connect_all(mcp_configs)
                mcp_manager.register_tools(registry)

            engine = AgentEngine(
                client=client,
                model=required["MODEL"] or "",
                registry=registry,
                policy_engine=PolicyEngine(policy_mode),
            )
            if not prompt_parts:
                if policy_mode is not PolicyMode.DEFAULT:
                    print(f"[policy] 安全策略模式：{policy_mode.value}")
                for status in mcp_manager.statuses:
                    if status.connected:
                        print(
                            f"[mcp] 已连接 {status.name}（发现 {len(status.tools)} 个工具）"
                        )
                    else:
                        print(f"[mcp] 连接失败 {status.name}：{status.error}")
                return await _run_repl(
                    engine,
                    show_reasoning=show_reasoning,
                    store=store,
                    resume_id=resume_id,
                    initial_messages=initial_messages,
                    mcp_manager=mcp_manager,
                )

            messages = (
                list(initial_messages)
                if initial_messages is not None
                else new_messages()
            )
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
