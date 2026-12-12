"""fetch_url 网页正文提取与 SSRF 纵深防御单元测试。"""

import httpx
import pytest

from app.tools import fetch_url


def _public_resolver(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


@pytest.mark.asyncio
async def test_fetch_url_extracts_html_text_strips_scripts_and_truncates() -> None:
    html = (
        "<html><head><title>测试页面</title>"
        "<style>body{color:red;}</style></head>"
        "<body><script>alert('xss')</script>"
        "<h1>主标题</h1><p>" + ("有效正文内容。" * 60) + "</p></body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text=html,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_url(
            "https://example.com/article",
            max_chars=240,
            client=client,
            resolver=_public_resolver,
        )

    assert result.startswith("来源：https://example.com/article\n标题：测试页面\n主标题")
    assert "alert('xss')" not in result
    assert "color:red" not in result
    assert "[正文已截断至 240 字符]" in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ssrf_url",
    [
        "http://127.0.0.1:8080/admin",
        "http://[::1]/secret",
        "http://[::ffff:127.0.0.1]/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.8/internal",
        "http://192.168.1.1/",
        "http://0.0.0.0:8000/",
        "http://user:pass@example.com/secret",
        "file:///C:/Windows/win.ini",
        "ftp://example.com/file",
    ],
)
async def test_fetch_url_blocks_direct_ssrf_schemes_and_restricted_ips(
    ssrf_url: str,
) -> None:
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, text="should never execute")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_url(ssrf_url, client=client, resolver=_public_resolver)

    assert called is False
    assert result.startswith("抓取失败：安全拦截")


@pytest.mark.asyncio
async def test_fetch_url_blocks_hostname_resolving_to_private_ip() -> None:
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, text="internal")

    def evil_dns(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.5"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_url(
            "https://rebind.attacker.test/api",
            client=client,
            resolver=evil_dns,
        )

    assert called is False
    assert "抓取失败：安全拦截" in result
    assert "10.0.0.5" in result


@pytest.mark.asyncio
async def test_fetch_url_blocks_302_redirect_into_cloud_metadata_or_private_ip() -> None:
    visited_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        visited_urls.append(str(request.url))
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_url(
            "https://public.example.com/jump",
            client=client,
            resolver=_public_resolver,
        )

    assert visited_urls == ["https://public.example.com/jump"]
    assert "抓取失败：安全拦截" in result
    assert "169.254.169.254" in result


@pytest.mark.asyncio
async def test_fetch_url_rejects_excessive_redirects_binary_and_caps_oversized_body() -> None:
    def loop_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://example.com/next"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(loop_handler)) as client:
        loop_res = await fetch_url(
            "https://example.com/start", client=client, resolver=_public_resolver
        )
    assert "重定向次数超过上限" in loop_res

    def binary_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/octet-stream"},
            content=b"\x00\x01\x02\x03",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(binary_handler)) as client:
        bin_res = await fetch_url(
            "https://example.com/file.bin", client=client, resolver=_public_resolver
        )
    assert "不支持的内容类型 application/octet-stream" in bin_res

    def huge_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain; charset=utf-8"},
            text="A" * (700 * 1024),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(huge_handler)) as client:
        huge_res = await fetch_url(
            "https://example.com/huge.txt",
            max_chars=10000,
            client=client,
            resolver=_public_resolver,
        )
    assert huge_res.startswith("来源：https://example.com/huge.txt\n")
    assert "[正文已截断至 10000 字符]" in huge_res
