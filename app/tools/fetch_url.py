"""网页抓取工具：4 层 SSRF 纵深防御（协议/DNS全IP/逐跳重定向/体积限流）与正文清洗。"""

import ipaddress
import re
import socket
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ._common import NonEmptyStr, _format_exception_detail

FETCH_TIMEOUT_SECONDS = 15.0
FETCH_MAX_BYTES = 512 * 1024
FETCH_MAX_REDIRECTS = 5
ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_CONTENT_TYPE_PREFIXES = (
    "text/",
    "application/json",
    "application/xml",
    "application/xhtml+xml",
)

ResolverFn = Callable[[str, int], list[str]]


class SSRFBlockedError(ValueError):
    """目标 URL 或重定向目标命中内网/受限地址而被安全拦截。"""


class FetchUrlArgs(BaseModel):
    """网页正文抓取工具入参。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    url: NonEmptyStr = Field(..., description="要读取正文的公网 HTTP/HTTPS 链接")
    max_chars: int = Field(
        default=3000,
        ge=200,
        le=10000,
        description="返回正文的最多字符数（200-10000）",
    )


def _default_resolve_ips(hostname: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ips.append(str(sockaddr[0]))
    return ips


def is_restricted_ip(ip_text: str) -> bool:
    """判断单个 IPv4/IPv6 地址是否属于私网、环回、链路本地等受限网段。"""
    cleaned = ip_text.split("%", 1)[0]
    addr = ipaddress.ip_address(cleaned)
    target = getattr(addr, "ipv4_mapped", None) or addr
    return (
        target.is_private
        or target.is_loopback
        or target.is_link_local
        or target.is_multicast
        or target.is_reserved
        or target.is_unspecified
    )


def validate_public_url(url: str, *, resolver: ResolverFn | None = None) -> str:
    """校验 URL 协议、凭证以及 DNS 解析后的全部 IP，阻断 SSRF 访问内网。"""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"不允许的协议: {scheme or '(空)'}")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("不允许在 URL 中携带认证凭据")
    hostname = parsed.hostname
    if not hostname:
        raise SSRFBlockedError("URL 缺少主机名")

    try:
        ipaddress.ip_address(hostname)
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False

    if is_literal_ip:
        if is_restricted_ip(hostname):
            raise SSRFBlockedError(f"禁止访问受限 IP：{hostname}")
        return url.strip()

    port = parsed.port or (443 if scheme == "https" else 80)
    resolve_fn = resolver or _default_resolve_ips
    try:
        resolved_ips = resolve_fn(hostname, port)
    except OSError as exc:
        raise SSRFBlockedError(f"域名解析失败（{hostname}）：{exc}") from exc
    if not resolved_ips:
        raise SSRFBlockedError(f"域名解析无有效地址：{hostname}")
    for ip in resolved_ips:
        if is_restricted_ip(ip):
            raise SSRFBlockedError(f"禁止访问受限 IP：{hostname} -> {ip}")

    return url.strip()


class _HTMLTextExtractor(HTMLParser):
    """提取 HTML 页面标题与可见正文，丢弃 script/style/noscript/svg 等噪音标签。"""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg"})
    _BLOCK_TAGS = frozenset(
        {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.body_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        lower = tag.lower()
        if lower in self._SKIP_TAGS:
            self._skip_depth += 1
        elif lower == "title" and self._skip_depth == 0:
            self._in_title = True
        elif lower in self._BLOCK_TAGS and self._skip_depth == 0:
            self.body_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == "title":
            self._in_title = False
        elif lower in self._BLOCK_TAGS and self._skip_depth == 0:
            self.body_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.body_parts.append(data)

    def extracted_text(self) -> str:
        title = re.sub(r"\s+", " ", "".join(self.title_parts)).strip()
        raw_body = "".join(self.body_parts)
        lines = [
            re.sub(r"[ \t]+", " ", line).strip()
            for line in raw_body.splitlines()
        ]
        cleaned_body = "\n".join(line for line in lines if line)
        if title and cleaned_body:
            return f"标题：{title}\n{cleaned_body}"
        return title or cleaned_body


def _extract_readable_text(raw_text: str, content_type: str) -> str:
    if content_type in {"text/html", "application/xhtml+xml"} or "<html" in raw_text[:500].lower():
        extractor = _HTMLTextExtractor()
        extractor.feed(raw_text)
        extractor.close()
        return extractor.extracted_text() or raw_text.strip()
    return raw_text.strip()


async def fetch_url(
    url: str,
    max_chars: int = 3000,
    *,
    client: httpx.AsyncClient | None = None,
    resolver: ResolverFn | None = None,
) -> str:
    """读取公网网页正文，强制执行 SSRF 防护、逐跳重定向校验与响应体上限控制。"""
    if not isinstance(url, str) or not url.strip():
        return "抓取失败：URL 不能为空"
    if type(max_chars) is not int or not 200 <= max_chars <= 10000:
        return "抓取失败：max_chars 必须是 200-10000 的整数"

    async def _run(http_client: httpx.AsyncClient) -> str:
        current_url = url.strip()
        for hop in range(FETCH_MAX_REDIRECTS + 1):
            current_url = validate_public_url(current_url, resolver=resolver)

            async with http_client.stream(
                "GET",
                current_url,
                follow_redirects=False,
                timeout=FETCH_TIMEOUT_SECONDS,
                headers={"User-Agent": "agent-demo-fetcher/0.4"},
            ) as response:
                location = response.headers.get("location")
                if 300 <= response.status_code < 400 and location:
                    if hop >= FETCH_MAX_REDIRECTS:
                        return f"抓取失败：重定向次数超过上限（{FETCH_MAX_REDIRECTS} 次）"
                    current_url = urljoin(current_url, location)
                    continue

                if not 200 <= response.status_code < 300:
                    return f"抓取失败：HTTP {response.status_code}"

                content_type = (
                    response.headers.get("content-type", "text/plain")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if content_type and not content_type.startswith(
                    ALLOWED_CONTENT_TYPE_PREFIXES
                ):
                    return f"抓取失败：不支持的内容类型 {content_type}"

                chunks: list[bytes] = []
                total_bytes = 0
                bytes_capped = False
                async for chunk in response.aiter_bytes():
                    remaining = FETCH_MAX_BYTES - total_bytes
                    if remaining <= 0:
                        bytes_capped = True
                        break
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        total_bytes += remaining
                        bytes_capped = True
                        break
                    chunks.append(chunk)
                    total_bytes += len(chunk)

                encoding = response.encoding or "utf-8"
                decoded = b"".join(chunks).decode(encoding, errors="replace")
                text = _extract_readable_text(decoded, content_type)
                if not text:
                    return f"抓取失败：页面无可读文本（{current_url}）"

                if len(text) > max_chars:
                    text = text[:max_chars] + f"\n[正文已截断至 {max_chars} 字符]"
                elif bytes_capped:
                    text += f"\n[响应超过 {FETCH_MAX_BYTES // 1024}KB 已截断]"

                return f"来源：{current_url}\n{text}"

        return "抓取失败：未获得有效响应"

    try:
        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS) as local_client:
            return await _run(local_client)
    except SSRFBlockedError as exc:
        return f"抓取失败：安全拦截（{exc}）"
    except Exception as exc:
        return f"抓取失败：{type(exc).__name__} {_format_exception_detail(exc)}"
