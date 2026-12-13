"""CLI 渲染、终端确认回调、环境校验与 app.chat 兼容入口测试。"""

import io
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app import chat, cli
from app.engine import AgentEngine, new_messages
from app.policy import PolicyMode
from app.registry import ToolRegistry
from app.session import SessionStore


class _SimpleStream:
    def __init__(self, chunks: list[object]) -> None:
        self._iter = iter(chunks)

    def __aiter__(self) -> "_SimpleStream":
        return self

    async def __anext__(self) -> object:
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


@pytest.mark.asyncio
async def test_cli_approval_handler_accepts_y_and_rejects_other_inputs() -> None:
    args = {"to": "a@example.com", "subject": "主题", "body": "正文"}

    with patch("builtins.input", return_value=" y "), patch("sys.stdout", new_callable=io.StringIO):
        approved = await cli.cli_approval_handler("send_email", args)

    with patch("builtins.input", return_value="N"), patch("sys.stdout", new_callable=io.StringIO):
        denied = await cli.cli_approval_handler("send_email", args)

    assert approved is True
    assert denied is False


@pytest.mark.asyncio
async def test_render_turn_hides_reasoning_by_default_and_prints_when_enabled() -> None:
    async def create(**_kwargs: object) -> _SimpleStream:
        return _SimpleStream(
            [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content="你好",
                                reasoning_content="内部推理",
                                tool_calls=None,
                            )
                        )
                    ]
                )
            ]
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    engine = AgentEngine(client, "test-model", ToolRegistry())

    with patch("sys.stdout", new_callable=io.StringIO) as out_hidden:
        status1 = await cli.render_turn(engine, new_messages(), show_reasoning=False)

    with patch("sys.stdout", new_callable=io.StringIO) as out_shown:
        status2 = await cli.render_turn(engine, new_messages(), show_reasoning=True)

    assert status1 == 0
    assert out_hidden.getvalue().strip() == "你好"
    assert status2 == 0
    assert "[思考] 内部推理" in out_shown.getvalue()
    assert "你好" in out_shown.getvalue()


def test_main_returns_exit_code_2_when_required_env_missing() -> None:
    with (
        patch("app.cli.load_dotenv"),
        patch.dict(os.environ, {}, clear=True),
        patch("sys.stdout", new_callable=io.StringIO) as stdout,
    ):
        exit_code = cli.main(["你好"])

    assert exit_code == 2
    assert "缺少必需的环境变量" in stdout.getvalue()


def test_chat_module_preserves_backward_compatible_exports() -> None:
    assert chat.MAX_TOOL_ROUNDS == 10
    assert callable(chat.main)
    system_msg = chat._new_messages()[0]
    assert system_msg["role"] == "system"
    assert str(system_msg["content"]).startswith("当前本地日期：")
    assert "命令行助手" in chat.SYSTEM_PROMPT
    assert "上下文记忆" in chat.SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_prompt_line_uses_prompt_session_when_provided() -> None:
    fake_session = SimpleNamespace(prompt_async=AsyncMock(return_value="北京天气"))
    with patch("builtins.input", side_effect=AssertionError("should not call input")):
        text = await cli._prompt_line("你> ", session=fake_session)  # type: ignore[arg-type]

    assert text == "北京天气"
    fake_session.prompt_async.assert_awaited_once_with("你> ")


@pytest.mark.asyncio
async def test_prompt_line_uses_prompt_toolkit_when_interactive_tty() -> None:
    fake_instance = SimpleNamespace(prompt_async=AsyncMock(return_value="y"))
    with (
        patch("app.cli._is_interactive_tty", return_value=True),
        patch("app.cli.PromptSession", return_value=fake_instance) as session_cls,
        patch("builtins.input", side_effect=AssertionError("should not call input")),
    ):
        text = await cli._prompt_line("确认发送？(y/N) ")

    assert text == "y"
    session_cls.assert_called_once_with()
    fake_instance.prompt_async.assert_awaited_once_with("确认发送？(y/N) ")


@pytest.mark.asyncio
async def test_run_repl_handles_reset_and_exit_with_prompt_session(
    tmp_path: Path,
) -> None:
    fake_session = SimpleNamespace(prompt_async=AsyncMock(side_effect=["/reset", "/exit"]))
    engine = AgentEngine(
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
        "test-model",
        ToolRegistry(),
    )

    with patch("sys.stdout", new_callable=io.StringIO) as stdout:
        exit_code = await cli._run_repl(
            engine,
            session=fake_session,  # type: ignore[arg-type]
            store=SessionStore(tmp_path),
        )

    assert exit_code == 0
    assert "上下文已清空" in stdout.getvalue()
    assert fake_session.prompt_async.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [KeyboardInterrupt(), EOFError()])
async def test_run_repl_exits_cleanly_on_keyboard_interrupt_and_eof(
    exc: BaseException,
    tmp_path: Path,
) -> None:
    fake_session = SimpleNamespace(prompt_async=AsyncMock(side_effect=exc))
    engine = AgentEngine(
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
        "test-model",
        ToolRegistry(),
    )

    with patch("sys.stdout", new_callable=io.StringIO):
        exit_code = await cli._run_repl(
            engine,
            session=fake_session,  # type: ignore[arg-type]
            store=SessionStore(tmp_path),
        )

    assert exit_code == 0


def test_parse_args_supports_resume_policy_and_show_reasoning() -> None:
    show, resume, policy, mcp_cfg, parts = cli._parse_args(
        [
            "--show-reasoning",
            "--resume",
            "last",
            "--policy",
            "dry-run",
            "--mcp-config",
            "custom.mcp.json",
        ]
    )
    assert show is True
    assert resume == "last"
    assert policy is PolicyMode.DRY_RUN
    assert mcp_cfg == "custom.mcp.json"
    assert parts == []

    show2, resume2, policy2, mcp_cfg2, parts2 = cli._parse_args(
        ["--resume=s-1", "--policy=strict", "--mcp-config=a.json", "继续追问"]
    )
    assert show2 is False
    assert resume2 == "s-1"
    assert policy2 is PolicyMode.STRICT
    assert mcp_cfg2 == "a.json"
    assert parts2 == ["继续追问"]

    with pytest.raises(ValueError):
        cli._parse_args(["--resume"])

    with pytest.raises(ValueError):
        cli._parse_args(["--policy", "invalid-mode"])

    with pytest.raises(ValueError):
        cli._parse_args(["--mcp-config"])


def test_main_returns_exit_code_2_when_resume_session_missing(tmp_path: Path) -> None:
    with (
        patch("app.cli.load_dotenv"),
        patch.dict(
            os.environ,
            {
                "LLM_API_KEY": "k",
                "LLM_BASE_URL": "https://api.example.com/v1",
                "MODEL": "m",
            },
            clear=True,
        ),
        patch("app.cli.SessionStore", return_value=SessionStore(tmp_path)),
        patch("sys.stdout", new_callable=io.StringIO) as stdout,
    ):
        exit_code = cli.main(["--resume", "last"])

    assert exit_code == 2
    assert "暂无可恢复的历史会话" in stdout.getvalue()


@pytest.mark.asyncio
async def test_run_repl_sessions_and_compact_commands(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    sid = store.create_session(
        session_id="20261210-120000-abcd",
        initial_messages=new_messages(),
    )
    store.append_message(sid, {"role": "user", "content": "第一轮"})
    store.append_message(sid, {"role": "assistant", "content": "第一轮回复" + ("内容" * 30)})
    store.append_message(sid, {"role": "user", "content": "第二轮"})
    store.append_message(sid, {"role": "assistant", "content": "第二轮回复"})

    async def fake_summarizer(_existing: str | None, _older: list[list[dict[str, object]]]) -> str:
        return "已完成第一轮问答"

    engine = AgentEngine(
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
        "test-model",
        ToolRegistry(),
        summarizer=fake_summarizer,
    )
    fake_session = SimpleNamespace(
        prompt_async=AsyncMock(side_effect=["/sessions", "/compact", "/exit"])
    )

    with patch("sys.stdout", new_callable=io.StringIO) as stdout:
        exit_code = await cli._run_repl(
            engine,
            session=fake_session,  # type: ignore[arg-type]
            store=store,
            resume_id=sid,
            initial_messages=store.load_messages(sid),
        )

    output = stdout.getvalue()
    assert exit_code == 0
    assert sid in output
    assert "[context] 已压缩（滚动摘要）" in output
    reloaded = store.load_messages(sid)
    assert any("已完成第一轮问答" in str(m.get("content", "")) for m in reloaded)


@pytest.mark.asyncio
async def test_run_repl_stats_and_trace_commands_and_trace_jsonl(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path)

    async def create(**_kwargs: object) -> _SimpleStream:
        return _SimpleStream(
            [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content="晴天",
                                reasoning_content=None,
                                tool_calls=None,
                            )
                        )
                    ],
                    usage=None,
                ),
                SimpleNamespace(
                    choices=[],
                    usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20),
                ),
            ]
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    engine = AgentEngine(client, "deepseek-chat", ToolRegistry())
    fake_session = SimpleNamespace(
        prompt_async=AsyncMock(
            side_effect=["天气如何", "/trace", "/stats", "/mcp", "/exit"]
        )
    )

    with patch("sys.stdout", new_callable=io.StringIO) as stdout:
        exit_code = await cli._run_repl(
            engine,
            session=fake_session,  # type: ignore[arg-type]
            store=store,
        )

    output = stdout.getvalue()
    assert exit_code == 0
    assert "Turn #1" in output
    assert "[llm ] round-1" in output
    assert "Tokens: 100 (prompt=80, completion=20)" in output
    assert "当前未连接任何 MCP Server" in output
    trace_files = list(tmp_path.glob("*.trace.jsonl"))
    assert len(trace_files) == 1
    assert '"prompt_tokens": 80' in trace_files[0].read_text(encoding="utf-8")


def test_main_returns_exit_code_2_when_mcp_config_missing(tmp_path: Path) -> None:
    missing_cfg = tmp_path / "missing.mcp.json"
    with (
        patch("app.cli.load_dotenv"),
        patch.dict(
            os.environ,
            {
                "LLM_API_KEY": "k",
                "LLM_BASE_URL": "https://api.example.com/v1",
                "MODEL": "m",
            },
            clear=True,
        ),
        patch("sys.stdout", new_callable=io.StringIO) as stdout,
    ):
        exit_code = cli.main(["--mcp-config", str(missing_cfg)])

    assert exit_code == 2
    assert "MCP 配置文件不存在" in stdout.getvalue()


@pytest.mark.asyncio
async def test_run_repl_mcp_command_prints_connected_servers(tmp_path: Path) -> None:
    from contextlib import AsyncExitStack

    from app.mcp_client import MCPClientManager, MCPDiscoveredTool, MCPServerStatus
    from app.policy import RiskTier

    async with AsyncExitStack() as stack:
        manager = MCPClientManager(stack)
        manager._statuses = [  # noqa: SLF001
            MCPServerStatus(
                name="notes",
                connected=True,
                trust_annotations=False,
                tools=[
                    MCPDiscoveredTool(
                        server_name="notes",
                        remote_name="echo_note",
                        registered_name="mcp__notes__echo_note",
                        description="回显",
                        input_schema={"type": "object", "properties": {}},
                        risk_tier=RiskTier.SIDE_EFFECT,
                    )
                ],
            )
        ]
        engine = AgentEngine(
            SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
            "test-model",
            ToolRegistry(),
        )
        fake_session = SimpleNamespace(
            prompt_async=AsyncMock(side_effect=["/mcp", "/exit"])
        )

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            exit_code = await cli._run_repl(
                engine,
                session=fake_session,  # type: ignore[arg-type]
                store=SessionStore(tmp_path),
                mcp_manager=manager,
            )

    output = stdout.getvalue()
    assert exit_code == 0
    assert "notes [已连接]" in output
    assert "mcp__notes__echo_note" in output
