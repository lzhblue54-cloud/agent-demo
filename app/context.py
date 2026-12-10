"""上下文工程：中英文 Token 估算、原子消息分组、工具输出截断与滚动摘要压缩。"""

import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from openai import AsyncOpenAI

SUMMARY_PREFIX = "[历史对话滚动摘要]"

SummaryFn = Callable[[str | None, list[list[dict[str, object]]]], Awaitable[str]]


@dataclass(frozen=True, slots=True)
class ContextConfig:
    """上下文窗口治理参数配置。"""

    compact_threshold_tokens: int = 6000
    keep_recent_groups: int = 3
    max_tool_output_chars: int = 3000
    summary_prefix: str = SUMMARY_PREFIX


@dataclass(frozen=True, slots=True)
class CompactionResult:
    """单次上下文压缩的执行结果统计。"""

    compacted: bool
    before_tokens: int
    after_tokens: int
    dropped_groups: int
    used_summary: bool


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def estimate_text_tokens(text: str) -> int:
    """按中英文字符密度近似估算文本 Token 数。"""
    if not text:
        return 0
    cjk_count = sum(1 for ch in text if _is_cjk_char(ch))
    other_count = len(text) - cjk_count
    return cjk_count + math.ceil(other_count / 4)


def estimate_message_tokens(message: dict[str, object]) -> int:
    """估算单条 OpenAI 格式消息的 Token 消耗（含结构基础开销）。"""
    tokens = 4
    content = message.get("content")
    if isinstance(content, str):
        tokens += estimate_text_tokens(content)
    tool_calls = message.get("tool_calls")
    if tool_calls:
        tokens += estimate_text_tokens(
            json.dumps(tool_calls, ensure_ascii=False)
        )
    return tokens


def estimate_messages_tokens(messages: list[dict[str, object]]) -> int:
    """估算整段消息历史的 Token 总量。"""
    return sum(estimate_message_tokens(msg) for msg in messages)


def truncate_tool_output(text: str, *, max_chars: int = 3000) -> str:
    """对超长工具输出按 70% 头 + 30% 尾截断，保留标题与尾部结论/报错。"""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text

    # 先按近似省略长度构建提示，再根据实际保留长度精准计算省略字符数。
    probe = f"\n\n[工具输出过长已截断：原始 {len(text)} 字符，中间省略 {len(text)} 字符]\n\n"
    if max_chars <= len(probe) + 20:
        return text[:max_chars]

    budget = max_chars - len(probe)
    head_len = int(budget * 0.7)
    tail_len = budget - head_len
    omitted = len(text) - head_len - tail_len
    marker = (
        f"\n\n[工具输出过长已截断：原始 {len(text)} 字符，中间省略 {omitted} 字符]\n\n"
    )
    head = text[:head_len]
    tail = text[-tail_len:] if tail_len > 0 else ""
    return f"{head}{marker}{tail}"


def split_message_groups(
    messages: list[dict[str, object]],
    *,
    summary_prefix: str = SUMMARY_PREFIX,
) -> tuple[list[dict[str, object]], str | None, list[list[dict[str, object]]]]:
    """提取基础 system 消息与滚动摘要，并将对话切分为不可分割的原子交互单元。"""
    base_system: list[dict[str, object]] = []
    existing_summary: str | None = None
    idx = 0

    while idx < len(messages) and messages[idx].get("role") == "system":
        msg = messages[idx]
        content = msg.get("content")
        if isinstance(content, str) and content.startswith(summary_prefix):
            body = content[len(summary_prefix) :].lstrip("\n ")
            existing_summary = body or None
        else:
            base_system.append(msg)
        idx += 1

    groups: list[list[dict[str, object]]] = []
    current_group: list[dict[str, object]] = []

    for msg in messages[idx:]:
        if msg.get("role") == "user" and current_group:
            groups.append(current_group)
            current_group = []
        current_group.append(msg)

    if current_group:
        groups.append(current_group)

    return base_system, existing_summary, groups


def validate_message_integrity(messages: list[dict[str, object]]) -> bool:
    """校验消息序列协议完整性：确保不存在孤立的 role=tool 或未闭合 tool_call_id。"""
    pending_ids: set[str] = set()

    for msg in messages:
        role = msg.get("role")
        if role == "assistant":
            if pending_ids:
                return False
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict) or not isinstance(tc.get("id"), str):
                        return False
                    pending_ids.add(tc["id"])
        elif role == "tool":
            call_id = msg.get("tool_call_id")
            if not isinstance(call_id, str) or call_id not in pending_ids:
                return False
            pending_ids.remove(call_id)
        else:
            if pending_ids:
                return False

    return not pending_ids


def _format_groups_for_summary(groups: list[list[dict[str, object]]]) -> str:
    """将待压缩的原子交互单元序列化为紧凑可读文本，供摘要模型提取要点。"""
    lines: list[str] = []
    for index, group in enumerate(groups, start=1):
        lines.append(f"--- 对话轮次 {index} ---")
        for msg in group:
            role = str(msg.get("role", ""))
            content = msg.get("content")
            if role == "assistant" and msg.get("tool_calls"):
                calls = msg.get("tool_calls")
                lines.append(f"[assistant tool_calls] {json.dumps(calls, ensure_ascii=False)}")
                if isinstance(content, str) and content:
                    lines.append(f"[assistant] {content}")
            elif role == "tool":
                lines.append(f"[tool:{msg.get('tool_call_id', '')}] {content}")
            else:
                lines.append(f"[{role}] {content}")
    return "\n".join(lines)


def build_llm_summarizer(client: AsyncOpenAI, model: str) -> SummaryFn:
    """构建调用底层 LLM 生成结构化滚动摘要的异步函数。"""

    async def _summarize(
        existing_summary: str | None,
        older_groups: list[list[dict[str, object]]],
    ) -> str:
        transcript = _format_groups_for_summary(older_groups)
        parts = []
        if existing_summary:
            parts.append(f"【已有历史摘要】\n{existing_summary}")
        parts.append(f"【新增待压缩对话】\n{transcript}")
        prompt = (
            "请将以下早期对话压缩为紧凑的中文滚动摘要（控制在 300 字以内），"
            "必须保留以下三类关键信息：\n"
            "1. 用户核心目标、偏好与未完成约束；\n"
            "2. 已通过工具查明的客观事实、关键数值与来源链接；\n"
            "3. 已执行或被用户明确取消的副作用操作（如发送邮件及收件人），防止后续重复执行。\n\n"
            + "\n\n".join(parts)
        )
        response = await client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "你是一个严谨的对话上下文压缩助手，"
                        "只提炼客观事实与操作状态，不编造信息。"
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            stream=False,
        )
        content = response.choices[0].message.content
        return (content or "").strip()

    return _summarize


async def compact_messages(
    messages: list[dict[str, object]],
    *,
    config: ContextConfig | None = None,
    summarizer: SummaryFn | None = None,
    force: bool = False,
) -> tuple[list[dict[str, object]], CompactionResult]:
    """按原子交互单元执行 Token 预算检查与滚动摘要压缩（摘要失败自动安全降级）。"""
    cfg = config or ContextConfig()
    before_tokens = estimate_messages_tokens(messages)

    if not force and before_tokens <= cfg.compact_threshold_tokens:
        return list(messages), CompactionResult(
            compacted=False,
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            dropped_groups=0,
            used_summary=False,
        )

    base_system, existing_summary, groups = split_message_groups(
        messages, summary_prefix=cfg.summary_prefix
    )

    if force:
        if len(groups) <= 1:
            return list(messages), CompactionResult(
                compacted=False,
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                dropped_groups=0,
                used_summary=False,
            )
        effective_keep = min(max(1, cfg.keep_recent_groups), len(groups) - 1)
    else:
        effective_keep = max(1, cfg.keep_recent_groups)
        if len(groups) <= effective_keep:
            return list(messages), CompactionResult(
                compacted=False,
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                dropped_groups=0,
                used_summary=False,
            )

    older_groups = groups[:-effective_keep]
    recent_groups = groups[-effective_keep:]

    used_summary = False
    summary_body = existing_summary

    if summarizer is not None:
        try:
            generated = (await summarizer(existing_summary, older_groups)).strip()
            if generated:
                summary_body = generated
                used_summary = True
        except Exception:
            # 摘要模型异常时降级为按原子边界直接裁剪早期组，确保主流程不断裂。
            used_summary = False

    rebuilt: list[dict[str, object]] = list(base_system)
    if summary_body:
        rebuilt.append(
            {
                "role": "system",
                "content": f"{cfg.summary_prefix}\n{summary_body}",
            }
        )
    for group in recent_groups:
        rebuilt.extend(group)

    after_tokens = estimate_messages_tokens(rebuilt)
    return rebuilt, CompactionResult(
        compacted=True,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        dropped_groups=len(older_groups),
        used_summary=used_summary,
    )
