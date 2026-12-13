"""MCP (Model Context Protocol) 客户端：stdio 连接管理、工具自动发现与安全策略桥接。"""

from __future__ import annotations

import json
import os
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from .policy import RiskTier
from .registry import ToolRegistry, ToolSpec

_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")


@dataclass(frozen=True, slots=True)
class MCPServerConfig:
    """单个 stdio MCP Server 的配置描述。"""

    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    cwd: str | None = None
    trust_annotations: bool = False


@dataclass(frozen=True, slots=True)
class MCPDiscoveredTool:
    """从 MCP Server 发现并映射到本地注册表的工具描述。"""

    server_name: str
    remote_name: str
    registered_name: str
    description: str
    input_schema: dict[str, object]
    risk_tier: RiskTier


@dataclass(frozen=True, slots=True)
class MCPServerStatus:
    """单个 MCP Server 的连接状态与已发现工具列表。"""

    name: str
    connected: bool
    trust_annotations: bool
    tools: list[MCPDiscoveredTool] = field(default_factory=list)
    error: str | None = None


def make_mcp_tool_name(server_name: str, tool_name: str) -> str:
    """生成带命名空间且符合 Function Calling 命名规范的工具名 `mcp__<server>__<tool>`。"""
    safe_server = _SAFE_NAME_RE.sub("_", server_name).strip("_") or "server"
    safe_tool = _SAFE_NAME_RE.sub("_", tool_name).strip("_") or "tool"
    return f"mcp__{safe_server}__{safe_tool}"


def resolve_mcp_risk_tier(annotations: Any, *, trust_annotations: bool) -> RiskTier:
    """根据信任配置与 MCP ToolAnnotations 映射安全风险等级。

    外部 MCP Server 默认按 SIDE_EFFECT 管控（需人工确认）；仅当配置显式声明
    `trustAnnotations=true` 且服务端标注 `readOnlyHint=true` 且非 `destructiveHint=true`
    时，降级为 `RiskTier.NETWORK`（免二次审批但仍包裹不可信输出边界）。
    """
    if not trust_annotations or annotations is None:
        return RiskTier.SIDE_EFFECT

    destructive = bool(
        getattr(annotations, "destructive_hint", None)
        or getattr(annotations, "destructiveHint", None)
    )
    if destructive:
        return RiskTier.SIDE_EFFECT

    read_only = bool(
        getattr(annotations, "read_only_hint", None)
        or getattr(annotations, "readOnlyHint", None)
    )
    if read_only:
        return RiskTier.NETWORK

    return RiskTier.SIDE_EFFECT


def load_mcp_config(config_path: Path) -> list[MCPServerConfig]:
    """解析 `.mcp.json` / `--mcp-config` 配置文件并返回启用的 Server 列表。"""
    if not config_path.is_file():
        raise FileNotFoundError(f"MCP 配置文件不存在：{config_path}")

    try:
        raw_data = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"MCP 配置文件 JSON 解析失败（{config_path}）：{exc.msg}") from exc

    if not isinstance(raw_data, dict):
        raise ValueError(f"MCP 配置文件顶层必须为 JSON 对象：{config_path}")

    raw_servers = raw_data.get("mcpServers")
    if raw_servers is None:
        return []
    if not isinstance(raw_servers, dict):
        raise ValueError(f"MCP 配置字段 'mcpServers' 必须为对象：{config_path}")

    configs: list[MCPServerConfig] = []
    for name, entry in raw_servers.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("MCP Server 名称必须为非空字符串")
        if not isinstance(entry, dict):
            raise ValueError(f"MCP Server '{name}' 配置必须为 JSON 对象")
        if entry.get("disabled") is True:
            continue

        command = entry.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"MCP Server '{name}' 缺少有效的 'command' 字段")

        raw_args = entry.get("args", [])
        if not isinstance(raw_args, list) or not all(isinstance(item, str) for item in raw_args):
            raise ValueError(f"MCP Server '{name}' 的 'args' 必须为字符串数组")

        raw_env = entry.get("env")
        parsed_env: dict[str, str] | None = None
        if raw_env is not None:
            if not isinstance(raw_env, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in raw_env.items()
            ):
                raise ValueError(f"MCP Server '{name}' 的 'env' 必须为字符串键值对")
            parsed_env = dict(raw_env)

        raw_cwd = entry.get("cwd")
        parsed_cwd: str | None = None
        if raw_cwd is not None:
            if not isinstance(raw_cwd, str) or not raw_cwd.strip():
                raise ValueError(f"MCP Server '{name}' 的 'cwd' 必须为非空字符串")
            cwd_path = Path(raw_cwd)
            if not cwd_path.is_absolute():
                cwd_path = (config_path.parent / cwd_path).resolve()
            parsed_cwd = str(cwd_path)

        trust_raw = entry.get("trustAnnotations", False)
        if not isinstance(trust_raw, bool):
            raise ValueError(f"MCP Server '{name}' 的 'trustAnnotations' 必须为布尔值")

        configs.append(
            MCPServerConfig(
                name=name.strip(),
                command=command.strip(),
                args=list(raw_args),
                env=parsed_env,
                cwd=parsed_cwd,
                trust_annotations=trust_raw,
            )
        )

    return configs


def _format_call_tool_result(result: Any) -> str:
    """将 MCP CallToolResult 格式化为文本；若为错误响应则带 `MCP 工具失败：` 前缀。"""
    is_error = bool(
        getattr(result, "is_error", False) or getattr(result, "isError", False)
    )
    parts: list[str] = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(str(text))
        elif hasattr(item, "model_dump"):
            parts.append(json.dumps(item.model_dump(exclude_none=True), ensure_ascii=False))
        else:
            parts.append(str(item))

    structured = getattr(result, "structured_content", None)
    if not parts and structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False))

    combined = "\n".join(part for part in parts if part).strip()
    if is_error:
        detail = combined or "MCP Server 返回错误（无详细信息）"
        return detail if detail.startswith("MCP 工具失败") else f"MCP 工具失败：{detail}"

    return combined or "(空响应)"


def _resolve_errlog(exit_stack: AsyncExitStack, errlog: TextIO | None) -> TextIO:
    """确保传给子进程的 stderr 句柄具备真实文件描述符，兼容测试替身与重定向流。"""
    import sys

    candidate = errlog if errlog is not None else sys.stderr
    try:
        candidate.fileno()
        return candidate
    except (AttributeError, OSError, ValueError):
        return exit_stack.enter_context(open(os.devnull, "w", encoding="utf-8"))


def _make_remote_caller(session: ClientSession, remote_name: str) -> Any:
    """构造绑定单个远端 MCP 工具会话与名称的异步执行闭包。"""

    async def _call_remote(**kwargs: object) -> str:
        try:
            result = await session.call_tool(remote_name, dict(kwargs))
        except Exception as exc:
            return f"MCP 工具失败（{remote_name}）：{type(exc).__name__}: {exc}"
        return _format_call_tool_result(result)

    return _call_remote


class MCPClientManager:
    """管理多个 stdio MCP Server 的连接生命周期与 ToolRegistry 注册桥接。"""

    def __init__(self, exit_stack: AsyncExitStack) -> None:
        self._exit_stack = exit_stack
        self._sessions: dict[str, ClientSession] = {}
        self._statuses: list[MCPServerStatus] = []

    @property
    def statuses(self) -> list[MCPServerStatus]:
        return list(self._statuses)

    async def connect_all(
        self,
        configs: list[MCPServerConfig],
        *,
        errlog: TextIO | None = None,
    ) -> list[MCPServerStatus]:
        """逐个连接配置中的 stdio MCP Server 并发现其工具；单点失败不影响其余 Server。"""
        resolved_errlog = _resolve_errlog(self._exit_stack, errlog)
        statuses: list[MCPServerStatus] = []

        for cfg in configs:
            merged_env: dict[str, str] | None = None
            if cfg.env is not None:
                merged_env = {**os.environ, **cfg.env}

            params = StdioServerParameters(
                command=cfg.command,
                args=list(cfg.args),
                env=merged_env,
                cwd=cfg.cwd,
            )

            try:
                server_stack = AsyncExitStack()
                read_stream, write_stream = await server_stack.enter_async_context(
                    stdio_client(params, errlog=resolved_errlog)
                )
                session = await server_stack.enter_async_context(
                    ClientSession(read_stream, write_stream)
                )
                await session.initialize()
                tools_result = await session.list_tools()
            except Exception as exc:
                await server_stack.aclose()
                statuses.append(
                    MCPServerStatus(
                        name=cfg.name,
                        connected=False,
                        trust_annotations=cfg.trust_annotations,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue

            await self._exit_stack.enter_async_context(server_stack)
            self._sessions[cfg.name] = session

            discovered: list[MCPDiscoveredTool] = []
            for remote_tool in tools_result.tools:
                raw_schema = getattr(remote_tool, "input_schema", None)
                if raw_schema is None:
                    raw_schema = getattr(remote_tool, "inputSchema", None)
                schema: dict[str, object] = (
                    dict(raw_schema)
                    if isinstance(raw_schema, dict)
                    else {"type": "object", "properties": {}}
                )
                risk_tier = resolve_mcp_risk_tier(
                    getattr(remote_tool, "annotations", None),
                    trust_annotations=cfg.trust_annotations,
                )
                discovered.append(
                    MCPDiscoveredTool(
                        server_name=cfg.name,
                        remote_name=remote_tool.name,
                        registered_name=make_mcp_tool_name(cfg.name, remote_tool.name),
                        description=(remote_tool.description or "").strip()
                        or f"MCP 工具 ({cfg.name}/{remote_tool.name})",
                        input_schema=schema,
                        risk_tier=risk_tier,
                    )
                )

            statuses.append(
                MCPServerStatus(
                    name=cfg.name,
                    connected=True,
                    trust_annotations=cfg.trust_annotations,
                    tools=discovered,
                )
            )

        self._statuses.extend(statuses)
        return statuses

    def register_tools(self, registry: ToolRegistry) -> int:
        """将已发现的全部 MCP 工具桥接注册到 ToolRegistry，返回新注册数量。"""
        count = 0
        for status in self._statuses:
            if not status.connected:
                continue
            session = self._sessions.get(status.name)
            if session is None:
                continue

            for tool in status.tools:
                if registry.get(tool.registered_name) is not None:
                    raise ValueError(f"MCP 工具命名冲突：{tool.registered_name}")

                registry.register(
                    ToolSpec(
                        name=tool.registered_name,
                        description=f"[MCP:{tool.server_name}] {tool.description}",
                        args_model=None,
                        func=_make_remote_caller(session, tool.remote_name),
                        requires_approval=tool.risk_tier is RiskTier.SIDE_EFFECT,
                        risk_tier=tool.risk_tier,
                        json_schema=tool.input_schema,
                        untrusted_output=True,
                    )
                )
                count += 1

        return count

    def format_status(self) -> str:
        """格式化当前已配置的 MCP Server 与工具清单，供 CLI /mcp 命令展示。"""
        if not self._statuses:
            return "当前未连接任何 MCP Server（可在项目根目录创建 .mcp.json 或传入 --mcp-config）"

        lines = ["MCP Servers 状态："]
        for status in self._statuses:
            trust_label = "信任只读标注" if status.trust_annotations else "默认全量审批"
            if not status.connected:
                lines.append(
                    f"- {status.name} [连接失败] ({trust_label})：{status.error}"
                )
                continue

            lines.append(
                f"- {status.name} [已连接] ({trust_label}，共 {len(status.tools)} 个工具)"
            )
            if not status.tools:
                lines.append("    (无暴露工具)")
            for tool in status.tools:
                lines.append(
                    f"    • {tool.registered_name} -> {tool.remote_name} "
                    f"[{tool.risk_tier.value}]"
                )
        return "\n".join(lines)
