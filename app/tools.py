"""天气工具 schema 与工具实现。"""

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


def send_email(to: str, subject: str, body: str) -> str:
    """发送邮件工具占位实现。"""
    # TODO(M3): 增加发送前确认并调用 Resend API。
    return "send_email 工具待实现。"


def get_weather(city: str) -> str:
    """返回用于验证工具调用流程的固定假天气数据。"""
    if not isinstance(city, str):
        raise TypeError("city 必须是字符串")
    return f"{city}：晴，25℃，湿度 40%"
