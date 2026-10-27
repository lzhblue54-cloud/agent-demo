"""外部工具的无网络单元测试。"""

import os
import unittest
from unittest.mock import Mock, patch

import requests

from app import tools


class SendEmailTests(unittest.TestCase):
    def test_requires_api_key(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            result = tools.send_email("a@example.com", "主题", "正文")

        self.assertEqual(result, "发送失败：未配置 RESEND_API_KEY")

    def test_sends_text_body_and_returns_id(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {"id": "mail-id"}
        with (
            patch.dict(os.environ, {"RESEND_API_KEY": "test-key"}),
            patch("app.tools.requests.post", return_value=response) as post,
        ):
            result = tools.send_email("a@example.com", "主题", "正文")

        self.assertEqual(result, "邮件已发送，id=mail-id")
        self.assertEqual(post.call_args.kwargs["json"]["text"], "正文")
        self.assertNotIn("body", post.call_args.kwargs["json"])
        self.assertEqual(post.call_args.kwargs["timeout"], 20)

    def test_success_response_without_id_is_not_reported_as_sent(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {}
        with (
            patch.dict(os.environ, {"RESEND_API_KEY": "test-key"}),
            patch("app.tools.requests.post", return_value=response),
        ):
            result = tools.send_email("a@example.com", "主题", "正文")

        self.assertEqual(result, "发送失败：响应中缺少邮件 id")

    def test_returns_http_error_text(self) -> None:
        response = Mock(status_code=401, text="invalid key")
        with (
            patch.dict(os.environ, {"RESEND_API_KEY": "bad-key"}),
            patch("app.tools.requests.post", return_value=response),
        ):
            result = tools.send_email("a@example.com", "主题", "正文")

        self.assertEqual(result, "发送失败：HTTP 401 invalid key")


class WeatherTests(unittest.TestCase):
    def test_queries_geocoding_then_current_weather(self) -> None:
        geocoding = Mock()
        geocoding.raise_for_status.return_value = None
        geocoding.json.return_value = {
            "results": [{"name": "北京", "latitude": 39.9, "longitude": 116.4}]
        }
        weather = Mock()
        weather.raise_for_status.return_value = None
        weather.json.return_value = {
            "current": {
                "temperature_2m": 18.26,
                "relative_humidity_2m": 52,
                "weather_code": 2,
            }
        }

        with patch("app.tools.requests.get", side_effect=[geocoding, weather]) as get:
            result = tools.get_weather("北京")

        self.assertEqual(result, "北京：多云，18.3℃，湿度 52%")
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[0].kwargs["timeout"], 15)
        self.assertEqual(get.call_args_list[1].kwargs["timeout"], 15)

    def test_handles_missing_city_and_timeout(self) -> None:
        no_city = Mock()
        no_city.raise_for_status.return_value = None
        no_city.json.return_value = {"results": []}
        with patch("app.tools.requests.get", return_value=no_city):
            missing_result = tools.get_weather("不存在的城市")
        with patch("app.tools.requests.get", side_effect=requests.Timeout("超时")):
            timeout_result = tools.get_weather("北京")

        self.assertEqual(missing_result, "查询失败：找不到城市 不存在的城市")
        self.assertIn("查询失败：Timeout", timeout_result)


class SearchTests(unittest.TestCase):
    def test_formats_relevant_results_and_truncates_summary(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {
            "results": [
                {
                    "title": "标题",
                    "url": "https://example.com",
                    "content": "摘" * 250,
                    "score": 0.9,
                }
            ]
        }
        with (
            patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}),
            patch("app.tools.requests.post", return_value=response) as post,
        ):
            result = tools.search_web("Python", count=3)

        self.assertTrue(result.startswith("1. 标题\nhttps://example.com\n"))
        self.assertEqual(len(result.splitlines()[2]), 200)
        self.assertEqual(
            post.call_args.kwargs["json"], {"query": "Python", "max_results": 3}
        )
        self.assertEqual(post.call_args.kwargs["timeout"], 20)

    def test_filters_irrelevant_results_and_validates_count(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {
            "results": [
                {
                    "title": "无关内容",
                    "url": "https://example.com",
                    "content": "无关",
                    "score": 0.05,
                }
            ]
        }
        with (
            patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}),
            patch("app.tools.requests.post", return_value=response),
        ):
            no_result = tools.search_web("随机字符串")
            invalid_count = tools.search_web("Python", count=11)

        self.assertEqual(no_result, "没有找到相关结果")
        self.assertEqual(invalid_count, "搜索失败：count 必须是 1-10 的整数")

    def test_returns_http_error_text(self) -> None:
        response = Mock(status_code=401, text="invalid key")
        with (
            patch.dict(os.environ, {"TAVILY_API_KEY": "bad-key"}),
            patch("app.tools.requests.post", return_value=response),
        ):
            result = tools.search_web("Python")

        self.assertEqual(result, "搜索失败：HTTP 401 invalid key")


if __name__ == "__main__":
    unittest.main()
