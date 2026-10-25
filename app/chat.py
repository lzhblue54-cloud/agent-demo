"""命令行聊天入口，支持天气工具调用循环。"""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import APIConnectionError, AuthenticationError, OpenAI, RateLimitError

from .tools import WEATHER_TOOL_SCHEMA, get_weather


def _execute_tool(name: str, raw_arguments: str) -> tuple[str, str]:
    """解析并执行工具，返回用于日志的参数和给模型的结果文本。"""
    try:
        arguments = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError) as exc:
        return raw_arguments, f"参数解析失败：{exc}"

    display_arguments = json.dumps(arguments, ensure_ascii=False)
    if not isinstance(arguments, dict):
        return display_arguments, "工具参数错误：参数必须是 JSON 对象"
    if name != "get_weather":
        return display_arguments, f"工具错误：未知工具 {name}"

    try:
        city = arguments["city"]
        result = get_weather(city)
        return display_arguments, result
    except Exception as exc:
        detail = str(exc).strip().replace("\n", " ")[:200]
        return display_arguments, f"工具执行失败（{type(exc).__name__}）：{detail or '无详细信息'}"


def _configure_stdout() -> None:
    """尽可能将控制台输出切换为 UTF-8，避免中文乱码。"""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            # 某些被重定向或包装的输出流不支持重新配置编码。
            pass


def main() -> int:
    """读取一条用户输入，运行最多十轮模型与工具交互。"""
    _configure_stdout()

    if len(sys.argv) < 2:
        print('用法：python -m app.chat "你的问题"')
        return 2

    # 从当前文件位置推导项目根目录，加载根目录下的 .env。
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

    messages = [{"role": "user", "content": " ".join(sys.argv[1:])}]
    try:
        client = OpenAI(
            api_key=required["LLM_API_KEY"],
            base_url=required["LLM_BASE_URL"],
        )
        for _ in range(10):
            response = client.chat.completions.create(
                model=required["MODEL"],
                messages=messages,
                tools=[WEATHER_TOOL_SCHEMA],
            )
            assistant_message = response.choices[0].message
            tool_calls = assistant_message.tool_calls

            if not tool_calls:
                print(assistant_message.content or "")
                return 0

            # 先把 assistant 的原始 tool-call 消息加入历史，再加入工具结果。
            messages.append(assistant_message.model_dump(exclude_unset=True))
            for tool_call in tool_calls:
                tool_name = tool_call.function.name
                raw_arguments = tool_call.function.arguments
                display_arguments, tool_result = _execute_tool(
                    tool_name, raw_arguments
                )
                print(
                    f"[tool] {tool_name}({display_arguments}) -> {tool_result}"
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": tool_result,
                    }
                )

        print("超过最大工具调用轮数，已中断")
        return 1
    except AuthenticationError:
        print("认证失败，请检查 LLM_API_KEY")
    except APIConnectionError:
        print("无法连接模型服务，请检查网络或 LLM_BASE_URL")
    except RateLimitError:
        print("请求过于频繁或额度不足")
    except Exception as exc:
        # 保留诊断信息，同时限制长度，避免输出过长的异常内容。
        detail = str(exc).strip().replace("\n", " ")[:200]
        print(f"发生错误（{type(exc).__name__}）：{detail or '无详细信息'}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
