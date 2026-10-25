"""命令行单轮聊天入口。"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import APIConnectionError, AuthenticationError, OpenAI, RateLimitError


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
    """读取一条用户输入，调用模型并返回进程退出码。"""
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

    user_message = " ".join(sys.argv[1:])
    try:
        client = OpenAI(
            api_key=required["LLM_API_KEY"],
            base_url=required["LLM_BASE_URL"],
        )
        response = client.chat.completions.create(
            model=required["MODEL"],
            messages=[{"role": "user", "content": user_message}],
        )
        print(response.choices[0].message.content or "")
        return 0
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
