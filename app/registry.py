"""基于 Pydantic v2 的工具注册表、JSON Schema 自动导出与强类型校验。"""

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from .events import ApprovalHandler
from .policy import PolicyDecision, PolicyEngine, RiskTier

ToolFunction = Callable[..., Awaitable[str] | str]

_FAILURE_PREFIXES = (
    "发送失败",
    "查询失败",
    "搜索失败",
    "抓取失败",
    "MCP 工具失败",
    "工具执行失败",
    "工具执行被拒绝",
    "用户取消",
    "[dry-run]",
)


def _strip_titles(node: object) -> object:
    """递归移除 Pydantic JSON Schema 中的冗余 title 字段，保持 Schema 简洁。"""
    if isinstance(node, dict):
        return {
            key: _strip_titles(value)
            for key, value in node.items()
            if key != "title"
        }
    if isinstance(node, list):
        return [_strip_titles(item) for item in node]
    return node


def _format_validation_error(exc: ValidationError) -> str:
    """将 Pydantic ValidationError 翻译为模型可自愈理解的中文参数错误。"""
    errors = exc.errors()
    missing = [
        str(err["loc"][0])
        for err in errors
        if err.get("type") == "missing" and err.get("loc")
    ]
    if missing:
        return f"工具参数错误：缺少必填参数 {', '.join(missing)}"

    extra = [
        str(err["loc"][0])
        for err in errors
        if err.get("type") == "extra_forbidden" and err.get("loc")
    ]
    if extra:
        return f"工具参数错误：未知参数 {', '.join(extra)}"

    first = errors[0]
    field = ".".join(str(part) for part in first.get("loc", ())) or "参数"
    err_type = first.get("type", "")
    ctx = first.get("ctx") or {}

    if err_type in {"string_too_short", "string_type"}:
        return f"工具参数错误：{field} 必须是非空字符串"
    if err_type in {"int_type", "int_parsing"}:
        return f"工具参数错误：{field} 必须是整数"
    if err_type == "greater_than_equal":
        return f"工具参数错误：{field} 不能小于 {ctx.get('ge')}"
    if err_type == "less_than_equal":
        return f"工具参数错误：{field} 不能大于 {ctx.get('le')}"
    return f"工具参数错误：{field} {first.get('msg', '校验失败')}"


def _validate_json_schema_arguments(
    schema: dict[str, object], parsed: dict[str, object]
) -> str | None:
    """使用工具声明的原生 JSON Schema 校验参数字典，失败时返回可读中文提示。"""
    from jsonschema import exceptions as jsonschema_exceptions
    from jsonschema import validators

    try:
        validator_cls = validators.validator_for(schema)
        validator = validator_cls(schema)
        errors = sorted(
            validator.iter_errors(parsed),
            key=lambda err: [str(part) for part in err.absolute_path],
        )
    except jsonschema_exceptions.SchemaError as exc:
        return f"工具参数 Schema 无效：{exc.message}"

    if not errors:
        return None

    details: list[str] = []
    for err in errors:
        path = ".".join(str(part) for part in err.absolute_path) or "arguments"
        details.append(f"{path}: {err.message}")
    return f"参数校验失败（{'; '.join(details)}）"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """单个工具的元信息、参数 Schema（Pydantic 或原生 JSON Schema）、风险等级与执行函数。"""

    name: str
    description: str
    args_model: type[BaseModel] | None
    func: ToolFunction
    requires_approval: bool = False
    risk_tier: RiskTier | None = None
    json_schema: dict[str, object] | None = None
    untrusted_output: bool = False

    def __post_init__(self) -> None:
        if self.args_model is None and self.json_schema is None:
            raise ValueError(f"ToolSpec '{self.name}' 需要提供 args_model 或 json_schema")

    @property
    def effective_risk_tier(self) -> RiskTier:
        """优先返回显式风险等级，未指定时按 requires_approval 兼容推导。"""
        if self.risk_tier is not None:
            return self.risk_tier
        return RiskTier.SIDE_EFFECT if self.requires_approval else RiskTier.READ_ONLY

    def to_openai_schema(self) -> dict[str, object]:
        """自动导出兼容 OpenAI Function Calling 的工具 JSON Schema。"""
        if self.json_schema is not None:
            cleaned = _strip_titles(self.json_schema)
            assert isinstance(cleaned, dict)
            cleaned.setdefault("type", "object")
            cleaned.setdefault("properties", {})
        elif self.args_model is not None:
            raw_schema = self.args_model.model_json_schema()
            cleaned = _strip_titles(raw_schema)
            assert isinstance(cleaned, dict)
            cleaned.setdefault("additionalProperties", False)
        else:
            raise ValueError(f"ToolSpec '{self.name}' 缺少参数 Schema 定义")

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": cleaned,
            },
        }


class ToolRegistry:
    """集中管理工具注册、Schema 导出、参数校验与异步安全执行。"""

    def __init__(self, specs: list[ToolSpec] | None = None) -> None:
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs or []:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        """注册一个工具定义。"""
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        """按名称查找工具定义。"""
        return self._specs.get(name)

    def schemas(self) -> list[dict[str, object]]:
        """返回全部已注册工具的 OpenAI JSON Schema 列表。"""
        return [spec.to_openai_schema() for spec in self._specs.values()]

    def validate(
        self, name: str, raw_arguments: str
    ) -> tuple[str, dict[str, object] | None, str | None]:
        """解析原始 JSON 字符串并使用 Pydantic 模型校验参数。"""
        try:
            parsed = json.loads(raw_arguments)
        except (json.JSONDecodeError, TypeError) as exc:
            return raw_arguments, None, f"参数解析失败：{exc}"

        display_arguments = json.dumps(parsed, ensure_ascii=False)
        if not isinstance(parsed, dict):
            return display_arguments, None, "工具参数错误：参数必须是 JSON 对象"

        spec = self.get(name)
        if spec is None:
            return display_arguments, None, f"未知工具 {name}"

        if spec.args_model is not None:
            try:
                validated = spec.args_model.model_validate(parsed)
            except ValidationError as exc:
                return display_arguments, None, _format_validation_error(exc)

            return display_arguments, validated.model_dump(exclude_none=True), None

        if spec.json_schema is not None:
            error_msg = _validate_json_schema_arguments(spec.json_schema, parsed)
            if error_msg is not None:
                return display_arguments, None, error_msg
            return display_arguments, dict(parsed), None

        return display_arguments, None, f"工具 {name} 缺少参数 Schema 定义"

    async def invoke_validated(
        self, spec: ToolSpec, validated_args: dict[str, object]
    ) -> tuple[str, bool]:
        """执行已通过校验的工具函数，并将任意异常隔离为可读中文文本。"""
        try:
            outcome = spec.func(**validated_args)
            if inspect.isawaitable(outcome):
                result = await outcome
            else:
                result = await asyncio.to_thread(spec.func, **validated_args)
        except Exception as exc:
            detail = str(exc).strip().replace("\n", " ")[:200]
            return f"工具执行失败（{type(exc).__name__}）：{detail or '无详细信息'}", False

        ok = not result.startswith(_FAILURE_PREFIXES)
        return result, ok

    async def execute(
        self,
        name: str,
        raw_arguments: str,
        *,
        approval_handler: ApprovalHandler | None = None,
        approval_lock: asyncio.Lock | None = None,
        on_approval_required: Callable[[dict[str, object]], None] | None = None,
        policy_engine: PolicyEngine | None = None,
    ) -> tuple[str, str, bool]:
        """完整执行一次工具调用：JSON 解析 -> Pydantic 校验 -> 策略裁决 -> 异步调用。"""
        display_arguments, validated_args, error = self.validate(name, raw_arguments)
        if error is not None or validated_args is None:
            return display_arguments, error or "工具参数错误", False

        spec = self.get(name)
        assert spec is not None

        active_policy = policy_engine or PolicyEngine()
        decision = active_policy.evaluate(spec.effective_risk_tier)

        if decision is PolicyDecision.DRY_RUN_BLOCK:
            return (
                display_arguments,
                active_policy.format_dry_run_message(name, validated_args),
                False,
            )

        if decision is PolicyDecision.REQUIRE_APPROVAL:
            if approval_handler is None:
                return display_arguments, "工具执行被拒绝：未配置人工确认处理器", False

            async def _ask_approval() -> bool:
                if on_approval_required is not None:
                    on_approval_required(validated_args)
                return await approval_handler(name, validated_args)

            if approval_lock is not None:
                async with approval_lock:
                    approved = await _ask_approval()
            else:
                approved = await _ask_approval()

            if not approved:
                cancel_msg = (
                    "用户取消发送，未发送任何邮件"
                    if name == "send_email"
                    else f"用户取消执行工具 {name}"
                )
                return display_arguments, cancel_msg, False

        result, ok = await self.invoke_validated(spec, validated_args)
        return display_arguments, result, ok
