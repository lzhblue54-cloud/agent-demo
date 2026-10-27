# AipoLabs 邮件 Agent

## 项目简介

一个基于 OpenAI 兼容接口的命令行助手，支持多轮对话、天气查询、
联网搜索和经人工确认后的邮件发送。

## 环境配置

1. 创建并激活 Python 3.14 虚拟环境。
2. 安装依赖：

```powershell
python -m pip install -r requirements.txt
```

3. 复制 `.env.example` 为 `.env`，并填写所需的 API 配置。

## 使用方式

单轮问答：

```powershell
python -m app.chat "问题"
```

交互式多轮对话：

```powershell
python -m app.chat
```

## 工具说明

- `get_weather`：通过 Open-Meteo 查询指定城市的当前天气。
- `send_email`：经用户确认后，通过 Resend 发送邮件。
- `search_web`：通过 Tavily Search API 联网搜索最新信息。

## 开发里程碑

- M1：单轮模型对话。
- M2：工具调用循环与天气工具。
- M3：经人工确认的邮件发送。
- M4：交互式多轮对话与上下文管理。
- 扩展：Tavily 联网搜索、Open-Meteo 实时天气。

## 测试

测试使用 Python 标准库 `unittest`，不会访问真实外部服务：

```powershell
python -m unittest discover -s tests -v
```
