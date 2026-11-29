"""对外错误信息脱敏：避免 API key、联系邮箱随异常进入前端或 MCP 响应。

httpx 的 HTTPStatusError 文本会带完整请求 URL，若查询参数里有
``api_key`` 或 ``mailto``，直接把异常字符串返回给客户端就等于泄露凭据。
这里只做“展示层”脱敏，服务端日志仍保留原始异常，便于排查。
"""
from __future__ import annotations

import re

# 覆盖本项目实际使用的敏感查询参数，以及常见的 token 命名。
_SECRET_QUERY = re.compile(
    r"(?i)\b(api[_-]?key|apikey|access[_-]?token|token|mailto|email|authorization)"
    r"\s*=\s*([^&\s'\"<>]+)"
)


def redact_secrets(text: object) -> str:
    """把形如 ``api_key=xxx``、``mailto=xxx`` 的值替换成 ``***``。"""
    if not isinstance(text, str):
        text = str(text)
    return _SECRET_QUERY.sub(lambda m: f"{m.group(1)}=***", text)
