"""模型可调用的工具 schema 与实现。"""

import os

import requests

WEATHER_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "查询指定城市的当前天气",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名称"},
            },
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}

SEND_EMAIL_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "send_email",
        "description": "发送一封邮件（需要用户明确给出收件人、主题、正文）",
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "收件人邮箱"},
                "subject": {"type": "string", "description": "邮件主题"},
                "body": {"type": "string", "description": "邮件正文"},
            },
            "required": ["to", "subject", "body"],
            "additionalProperties": False,
        },
    },
}

SEARCH_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_web",
        "description": "联网搜索，返回网页标题、链接和内容摘要；适合查询最新信息",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "count": {
                    "type": "integer",
                    "description": "返回结果数量",
                    "default": 5,
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}


def send_email(to: str, subject: str, body: str) -> str:
    """通过 Resend API 发送邮件，并将所有异常转换为文本。"""
    api_key = os.getenv("RESEND_API_KEY")
    if not api_key:
        return "发送失败：未配置 RESEND_API_KEY"

    try:
        response = requests.post(
            "https://api.resend.com/emails",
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
            timeout=20,
        )
        if 200 <= response.status_code < 300:
            message_id = response.json().get("id", "")
            return f"邮件已发送，id={message_id}"
        response_text = response.text[:200]
        return f"发送失败：HTTP {response.status_code} {response_text}"
    except Exception as exc:
        detail = str(exc).strip().replace("\n", " ")[:200]
        return f"发送失败：{type(exc).__name__} {detail or '无详细信息'}"


def get_weather(city: str) -> str:
    """通过 Open-Meteo 查询指定城市的当前天气。"""
    weather_descriptions = {
        0: "晴",
        1: "主要晴朗",
        2: "多云",
        3: "阴",
        45: "雾",
        48: "雾",
        51: "毛毛雨",
        53: "毛毛雨",
        55: "毛毛雨",
        61: "雨",
        63: "雨",
        65: "雨",
        71: "雪",
        73: "雪",
        75: "雪",
        80: "阵雨",
        81: "阵雨",
        82: "阵雨",
        95: "雷暴",
        96: "雷暴伴冰雹",
        99: "雷暴伴冰雹",
    }

    try:
        geocoding_response = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={
                "name": city,
                "count": 1,
                "language": "zh",
                "format": "json",
            },
            timeout=15,
        )
        geocoding_response.raise_for_status()
        results = geocoding_response.json().get("results", [])
        if not results:
            return f"查询失败：找不到城市 {city}"

        location = results[0]
        location_name = location["name"]
        latitude = location["latitude"]
        longitude = location["longitude"]

        weather_response = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": latitude,
                "longitude": longitude,
                "current": (
                    "temperature_2m,relative_humidity_2m,weather_code"
                ),
                "timezone": "auto",
            },
            timeout=15,
        )
        weather_response.raise_for_status()
        current = weather_response.json()["current"]
        temperature = float(current["temperature_2m"])
        humidity = current["relative_humidity_2m"]
        weather_code = int(current["weather_code"])
        description = weather_descriptions.get(
            weather_code, f"未知天气({weather_code})"
        )
        return f"{location_name}：{description}，{temperature:.1f}℃，湿度 {humidity}%"
    except Exception as exc:
        detail = str(exc).strip().replace("\n", " ")[:200]
        return f"查询失败：{type(exc).__name__} {detail or '无详细信息'}"


def search_web(query: str, count: int = 5) -> str:
    """通过 Tavily Search API 搜索网页并返回格式化结果。"""
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        return "搜索失败：未配置 TAVILY_API_KEY"

    try:
        response = requests.post(
            "https://api.tavily.com/search",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={"query": query, "max_results": count},
            timeout=20,
        )
        if not 200 <= response.status_code < 300:
            return f"搜索失败：HTTP {response.status_code} {response.text[:200]}"

        # Tavily 可能为随机字符串返回低相关页面，过滤明显不相关的结果。
        results = [
            result
            for result in response.json().get("results", [])
            if result.get("score", 0) >= 0.1
        ]
        if not results:
            return "没有找到相关结果"

        formatted_results = []
        for index, result in enumerate(results, start=1):
            title = str(result.get("title") or "")
            url = str(result.get("url") or "")
            summary = str(result.get("content") or "")[:200]
            formatted_results.append(f"{index}. {title}\n{url}\n{summary}")
        return "\n\n".join(formatted_results)
    except Exception as exc:
        detail = str(exc).strip().replace("\n", " ")[:200]
        return f"搜索失败：{type(exc).__name__} {detail or '无详细信息'}"
