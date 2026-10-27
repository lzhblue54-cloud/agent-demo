"""聊天循环与工具分发测试。"""

import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import chat


def _assistant_message(
    *, content: str | None = None, tool_calls: list[object] | None = None
) -> SimpleNamespace:
    """构造测试所需的最小 assistant 消息对象。"""
    payload: dict[str, object] = {"role": "assistant", "content": content}
    if tool_calls:
        payload["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in tool_calls
        ]
    return SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        model_dump=lambda **_: payload,
    )


def _tool_call(name: str, arguments: str, call_id: str = "call-1") -> object:
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class ExecuteToolTests(unittest.TestCase):
    def test_rejects_invalid_json_and_unknown_tool(self) -> None:
        _, invalid_json = chat._execute_tool("get_weather", "{")
        _, unknown_tool = chat._execute_tool("missing_tool", "{}")

        self.assertIn("参数解析失败", invalid_json)
        self.assertEqual(unknown_tool, "未知工具 missing_tool")

    def test_validates_required_unknown_and_ranged_arguments(self) -> None:
        _, missing = chat._execute_tool("get_weather", "{}")
        _, unknown = chat._execute_tool(
            "get_weather", '{"city": "北京", "extra": true}'
        )
        _, ranged = chat._execute_tool(
            "search_web", '{"query": "Python", "count": 11}'
        )

        self.assertEqual(missing, "工具参数错误：缺少必填参数 city")
        self.assertEqual(unknown, "工具参数错误：未知参数 extra")
        self.assertEqual(ranged, "工具参数错误：count 不能大于 10")

    def test_email_requires_confirmation(self) -> None:
        email_function = Mock(return_value="邮件已发送，id=test-id")
        arguments = '{"to": "a@example.com", "subject": "测试", "body": "正文"}'

        with (
            patch.dict(chat.TOOL_FUNCTIONS, {"send_email": email_function}),
            patch("builtins.input", return_value="N"),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            _, result = chat._execute_tool("send_email", arguments)

        self.assertEqual(result, "用户取消发送，未发送任何邮件")
        email_function.assert_not_called()

    def test_email_runs_after_confirmation(self) -> None:
        email_function = Mock(return_value="邮件已发送，id=test-id")
        arguments = '{"to": "a@example.com", "subject": "测试", "body": "正文"}'

        with (
            patch.dict(chat.TOOL_FUNCTIONS, {"send_email": email_function}),
            patch("builtins.input", return_value=" y "),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            _, result = chat._execute_tool("send_email", arguments)

        self.assertEqual(result, "邮件已发送，id=test-id")
        email_function.assert_called_once_with(
            to="a@example.com", subject="测试", body="正文"
        )


class ToolLoopTests(unittest.TestCase):
    def test_appends_assistant_before_tool_result(self) -> None:
        call = _tool_call("get_weather", '{"city": "北京"}')
        tool_message = _assistant_message(tool_calls=[call])
        final_message = _assistant_message(content="北京当前天气正常。")
        create = Mock(
            side_effect=[
                SimpleNamespace(choices=[SimpleNamespace(message=tool_message)]),
                SimpleNamespace(choices=[SimpleNamespace(message=final_message)]),
            ]
        )
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        messages = chat._new_messages()
        messages.append({"role": "user", "content": "北京天气怎么样"})

        with (
            patch.dict(
                chat.TOOL_FUNCTIONS,
                {"get_weather": lambda city: f"{city}：晴，20.0℃，湿度 50%"},
            ),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            status = chat._run_tool_loop(client, "test-model", messages)

        self.assertEqual(status, 0)
        self.assertEqual(create.call_count, 2)
        self.assertEqual(
            [message["role"] for message in messages],
            ["system", "user", "assistant", "tool", "assistant"],
        )
        self.assertEqual(messages[3]["tool_call_id"], "call-1")

    def test_stops_after_maximum_tool_rounds(self) -> None:
        call = _tool_call("get_weather", '{"city": "北京"}')
        tool_message = _assistant_message(tool_calls=[call])
        response = SimpleNamespace(choices=[SimpleNamespace(message=tool_message)])
        create = Mock(return_value=response)
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        messages = chat._new_messages()
        messages.append({"role": "user", "content": "循环测试"})

        with (
            patch.dict(chat.TOOL_FUNCTIONS, {"get_weather": lambda city: city}),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            status = chat._run_tool_loop(client, "test-model", messages)

        self.assertEqual(status, 1)
        self.assertEqual(create.call_count, chat.MAX_TOOL_ROUNDS)
        self.assertIn("超过最大工具调用轮数", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
