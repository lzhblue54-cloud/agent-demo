"""邮件发送工具：基于 Resend API 的副作用操作（严禁自动重试）。"""

import os

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ._common import NonEmptyStr, _format_exception_detail

RESEND_API_URL = "https://api.resend.com/emails"
EMAIL_TIMEOUT_SECONDS = 20.0


class SendEmailArgs(BaseModel):
    """发送邮件工具入参。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    to: NonEmptyStr = Field(..., description="收件人邮箱")
    subject: NonEmptyStr = Field(..., description="邮件主题")
    body: NonEmptyStr = Field(..., description="邮件正文")


async def send_email(
    to: str,
    subject: str,
    body: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> str:
    """通过 Resend API 异步发送邮件，并将所有异常转换为可读文本。"""
    api_key = os.getenv("RESEND_API_KEY")
    if not api_key:
        return "发送失败：未配置 RESEND_API_KEY"
    if not all(isinstance(value, str) and value.strip() for value in (to, subject, body)):
        return "发送失败：收件人、主题和正文不能为空"

    async def _post(http_client: httpx.AsyncClient) -> str:
        # 发信属于不可逆外部副作用，严禁在超时或 5xx 时自动重试，避免重复投递邮件。
        response = await http_client.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "from": "onboarding@resend.dev",
                "to": to,
                "subject": subject,
                "text": body,
            },
            timeout=EMAIL_TIMEOUT_SECONDS,
        )
        if 200 <= response.status_code < 300:
            message_id = response.json().get("id")
            if not message_id:
                return "发送失败：响应中缺少邮件 id"
            return f"邮件已发送，id={message_id}"
        return f"发送失败：HTTP {response.status_code} {response.text[:200]}"

    try:
        if client is not None:
            return await _post(client)
        async with httpx.AsyncClient(timeout=EMAIL_TIMEOUT_SECONDS) as local_client:
            return await _post(local_client)
    except Exception as exc:
        return f"发送失败：{type(exc).__name__} {_format_exception_detail(exc)}"
