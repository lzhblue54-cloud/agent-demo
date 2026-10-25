"""命令行聊天入口。"""

import os


def main() -> int:
    """检查运行所需配置并返回进程退出码。"""
    # TODO(M0): 后续实现模型调用与工具调用循环。
    if not os.environ.get("LLM_API_KEY"):
        print("缺少环境变量 LLM_API_KEY，请先配置后再运行。")
        return 1

    # TODO(M1): 接入模型并输出聊天回答。
    print("聊天功能待实现。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
