"""CLI 渲染、终端确认回调、环境校验与 app.chat 兼容入口测试。"""

import io
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app import chat, cli
from app.engine import AgentEngine, new_messages
from app.registry import ToolRegistry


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
    assert chat._new_messages()[0]["role"] == "system"
    assert "命令行助手" in chat.SYSTEM_PROMPT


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
async def test_run_repl_handles_reset_and_exit_with_prompt_session() -> None:
    fake_session = SimpleNamespace(prompt_async=AsyncMock(side_effect=["/reset", "/exit"]))
    engine = AgentEngine(
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
        "test-model",
        ToolRegistry(),
    )

    with patch("sys.stdout", new_callable=io.StringIO) as stdout:
        exit_code = await cli._run_repl(engine, session=fake_session)  # type: ignore[arg-type]

    assert exit_code == 0
    assert "上下文已清空" in stdout.getvalue()
    assert fake_session.prompt_async.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [KeyboardInterrupt(), EOFError()])
async def test_run_repl_exits_cleanly_on_keyboard_interrupt_and_eof(
    exc: BaseException,
) -> None:
    fake_session = SimpleNamespace(prompt_async=AsyncMock(side_effect=exc))
    engine = AgentEngine(
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace())),
        "test-model",
        ToolRegistry(),
    )

    with patch("sys.stdout", new_callable=io.StringIO):
        exit_code = await cli._run_repl(engine, session=fake_session)  # type: ignore[arg-type]

    assert exit_code == 0
