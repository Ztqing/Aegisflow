"""敏感信息脱敏工具（CODING_STANDARDS §3 / SPEC §1.6.3 / run_traces 落库前过滤）。

规则：

* 键名命中 ``api_key`` / ``authorization`` / ``password`` / ``secret`` / ``access_token`` 等
  的字段值整体替换为 ``[REDACTED]``（注意：``prompt_tokens`` / ``cached_tokens`` /
  ``completion_tokens`` 等计数列不命中，保持原值）；
* 字符串中的 ``Bearer <token>``、数据库 DSN 里的 ``user:password@`` 与真实
  ``OPENAI_API_KEY`` 明文一律替换为占位符；
* 递归处理 dict / list / tuple，其它对象转为脱敏后的字符串。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.config import settings

REDACTED = "[REDACTED]"

# 仅匹配"凭据类"键名；不匹配单纯的 token 计数字段（prompt_tokens 等）
_SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[_-]?key|apikey|authorization|proxy-authorization|password|passwd|"
    r"secret|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
    r"cookie|set-cookie|private[_-]?key)",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+")
_DSN_CREDENTIAL_PATTERN = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<user>[^:/@\s]+):(?P<pw>[^@/\s]+)@"
)


def redact_text(text: str) -> str:
    """脱敏自由文本中的 Bearer token、DSN 密码与真实 API Key 明文。"""
    if not text:
        return text
    redacted = _BEARER_PATTERN.sub("Bearer " + REDACTED, text)
    redacted = _DSN_CREDENTIAL_PATTERN.sub(
        lambda match: f"{match.group('scheme')}{match.group('user')}:***@", redacted
    )
    api_key = settings.OPENAI_API_KEY
    if api_key and len(api_key) >= 8 and api_key != "sk-your-key" and api_key in redacted:
        redacted = redacted.replace(api_key, REDACTED)
    return redacted


def sanitize(value: Any, *, _depth: int = 0) -> Any:
    """递归脱敏任意可 JSON 化的值（dict 键名命中凭据模式时整值替换）。"""
    if _depth > 10:
        return "[TRUNCATED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _SENSITIVE_KEY_PATTERN.search(key_text):
                result[key_text] = REDACTED
            else:
                result[key_text] = sanitize(item, _depth=_depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize(item, _depth=_depth + 1) for item in value]
    return redact_text(str(value))
