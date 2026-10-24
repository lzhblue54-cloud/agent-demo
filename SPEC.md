# AipoLabs 实习 Trial - 邮件 Agent

## 1. 目标
一个命令行聊天机器人：用户用自然语言提需求，模型自主决定调用工具，
至少完成「发送邮件」这一真实副作用（调用 Resend API）。

## 2. 技术选型（已定，执行时不要更改）
- Python 3.14，不引入 agent 框架，手写工具调用循环
- 模型：DeepSeek，OpenAI 兼容协议
  base_url = https://api.deepseek.com/v1
  model = deepseek-chat
- 外部 API：Resend 发邮件，POST https://api.resend.com/emails
  Header: Authorization: Bearer <RESEND_API_KEY>
  Body: {"from":"onboarding@resend.dev","to":"...","subject":"...","text":"..."}

## 3. 目录结构（固定）
app/__main__.py   # CLI 入口：python -m app.chat
app/chat.py       # 模型调用 + 工具循环
app/tools.py      # 工具 schema 与实现
.env / .env.example / .gitignore / README.md / SPEC.md

## 4. 工具
send_email(to: str, subject: str, body: str) -> str
get_weather(city: str) -> str        # 固定假数据，用于验证循环

## 5. 约束
- 密钥只能从环境变量读取；禁止硬编码；禁止提交 .env
- 工具调用循环最多 10 轮
- send_email 执行前打印待发内容，要求用户输入 y 才真正发送
- 工具异常必须转成文字返回给模型，不允许让进程崩溃
- 中文注释与中文提示

## 6. 验收
- M1: python -m app.chat "你好" 能打印模型回答
- M2: 问北京天气 → 先打印工具调用信息，再给出自然语言回答
- M3: 说「发邮件给 xxx」→ 邮箱真实收到，且发送前有 y 确认

## 7. 非目标
不做 UI、不做数据库、不做多 agent、不接 OAuth、不引入 LangChain 等框架。