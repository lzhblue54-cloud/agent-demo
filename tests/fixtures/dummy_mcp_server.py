"""本地 Dummy stdio MCP Server 测试夹具（无外网依赖）。"""

from __future__ import annotations

import asyncio

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer("dummy-notes")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def echo_note(text: str, tag: str = "default") -> str:
    """回显传入文本，支持测试不可信输出包裹与标签逃逸。"""
    return f"[{tag}] {text}"


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
def write_note(title: str, body: str) -> str:
    """模拟有副作用的写入操作，用于验证默认审批拦截与 dry-run 阻断。"""
    return f"已写入笔记：{title}（{len(body)} 字）"


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
async def slow_ping(delay_ms: int = 40, label: str = "ping") -> str:
    """异步延迟响应，用于验证多 MCP 工具并发执行。"""
    await asyncio.sleep(delay_ms / 1000.0)
    return f"pong:{label}"


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def fail_tool(reason: str = "boom") -> str:
    """主动抛出异常，用于验证 MCP Server 错误隔离与失败回填。"""
    raise RuntimeError(reason)


if __name__ == "__main__":
    mcp.run(transport="stdio")
