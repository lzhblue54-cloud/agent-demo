"""工具包公共类型校验与异常文本格式化辅助。"""

from typing import Annotated

from pydantic import StringConstraints

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _format_exception_detail(exc: Exception) -> str:
    detail = str(exc).strip().replace("\n", " ")[:200]
    return detail or "无详细信息"
