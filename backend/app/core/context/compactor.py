"""可逆指针上下文压缩（SPEC §1.6.3 / 契约 §6.2）。

流程：tiktoken ``cl100k_base`` 计数 → 超过阈值（严格 ``>``）才压缩 → 生成 <=150 token 的
确定性单行摘要 → 原文落 ``artifact_blobs``（一次事务）→ 发布 ``context_compact`` SSE →
返回固定格式 ``[ARTIFACT_REF ...]``；模型可用内置只读工具 ``read_artifact_blob``
按关键字 / 行号窗口精确回读原文。
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from typing import Any

import tiktoken
from pydantic import BaseModel
from sqlalchemy import text

from app.config import settings
from app.core.errors import ArtifactNotFound
from app.core.ports import (
    Clock,
    EventPublisher,
    RedisEventPublisher,
    SessionFactory,
    ensure_utc,
    utcnow,
)
from app.db.postgres import async_session_factory

READ_ARTIFACT_BLOB_TOOL: str = "read_artifact_blob"

# 错误码统计口径：全大写 ERR_ 开头的错误码（如 ERR_OOM_HEAP_512MB）
_ERROR_CODE_PATTERN = re.compile(r"\bERR_[A-Z0-9_]+\b")

# 单次 read_artifact_blob 返回 content 的字节安全上限；超限时在 content 末尾追加说明（不新增字段）
_MAX_READ_CONTENT_BYTES = 16 * 1024
_TRUNCATED_SUFFIX = (
    "\n[CONTENT_TRUNCATED: 超过 16384 字节上限，已截断；"
    "请用 keyword 或 offset_lines/limit_lines 缩小范围]"
)

# 内置只读工具的 Schema（ToolSchema.from_mapping 与 OpenAI function-tool 两种形态都能消费）
READ_ARTIFACT_BLOB_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "blob_id": {
            "type": "string",
            "description": "被压缩原文的 blob 标识（形如 blob_1a2b3c4d）",
        },
        "keyword": {
            "type": "string",
            "default": "",
            "description": "可选关键字（大小写不敏感的子串匹配）；为空时按行号窗口回读",
        },
        "offset_lines": {
            "type": "integer",
            "default": 0,
            "description": "候选行窗口的起始偏移（0 起始，负值按 0）",
        },
        "limit_lines": {
            "type": "integer",
            "default": 40,
            "description": "候选行窗口最多返回的行数（负值按 0）",
        },
    },
    "required": ["blob_id"],
}
READ_ARTIFACT_BLOB_SCHEMA: dict[str, Any] = {
    "tool_name": READ_ARTIFACT_BLOB_TOOL,
    "description": (
        "按 blob_id 回读被指针压缩的原始工具输出；可用 keyword 做大小写不敏感的子串定位，"
        "或用 offset_lines/limit_lines 按行号窗口读取。"
    ),
    "parameters": READ_ARTIFACT_BLOB_PARAMETERS,
}

_INSERT_BLOB_SQL = """
INSERT INTO artifact_blobs
  (blob_id, thread_id, source_tool, summary_text, raw_content,
   raw_tokens, compressed_tokens, created_at)
VALUES
  (:blob_id, :thread_id, :source_tool, :summary_text, :raw_content,
   :raw_tokens, :compressed_tokens, :now)
"""

_SELECT_BLOB_SQL = """
SELECT raw_content FROM artifact_blobs WHERE blob_id = :blob_id
"""

# 进程内编码器缓存：cl100k_base 加载开销大，按 encoding_name 复用
_ENCODING_CACHE: dict[str, tiktoken.Encoding] = {}


def _get_encoding(encoding_name: str) -> tiktoken.Encoding:
    encoding = _ENCODING_CACHE.get(encoding_name)
    if encoding is None:
        encoding = tiktoken.get_encoding(encoding_name)
        _ENCODING_CACHE[encoding_name] = encoding
    return encoding


class CompactResult(BaseModel):
    """一次压缩判定结果；未压缩时 ``text`` 即原文、``compressed_tokens == raw_tokens``。"""

    text: str
    compacted: bool
    blob_id: str | None = None
    raw_tokens: int
    compressed_tokens: int
    summary: str | None = None


def format_artifact_ref(
    *,
    blob_id: str,
    tool_name: str,
    raw_tokens: int,
    compressed_tokens: int,
    summary_text: str,
) -> str:
    """生成 SPEC §1.6.3 固定格式的单行 ARTIFACT_REF 文本（不含任何换行）。"""
    return (
        f'[ARTIFACT_REF id="{blob_id}" tool="{tool_name}" '
        f"raw_tokens={raw_tokens} compressed_tokens={compressed_tokens} "
        f'summary="{summary_text}" '
        f'hint="Call read_artifact_blob(blob_id, keyword, offset, limit) '
        f'if exact lines are needed."]'
    )


def resolve_artifact_text(result: Mapping[str, Any] | None, observation: str) -> str:
    """落盘/摘要用的可读原文投影。

    1) ``result`` 中 ``raw_text`` 为非空 str → 规范化换行（``\\r\\n`` / ``\\r`` → ``\\n``）后返回；
    2) 否则 ``lines`` 为非空且全为 str 的 list → ``"\\n".join(lines)``；
    3) 否则原样返回 canonical observation（普通结构化结果、无行式内容的工具行为不变）。

    投影为空字符串或空列表视为没有投影，不把空白落盘。
    """
    if isinstance(result, Mapping):
        raw_text = result.get("raw_text")
        if isinstance(raw_text, str) and raw_text.strip():
            return raw_text.replace("\r\n", "\n").replace("\r", "\n")
        lines = result.get("lines")
        if (
            isinstance(lines, list)
            and len(lines) > 0
            and all(isinstance(item, str) for item in lines)
        ):
            return "\n".join(lines)
    return observation


def _decode_blob_lines(raw_content: str) -> list[str]:
    """把落盘原文还原为物理行（只读兼容，不重写历史数据）。

    - 新格式（多行可读原文）：直接 ``splitlines()``；
    - 旧格式（单行 canonical JSON 对象）：若含非空全字符串 ``lines`` 数组则展开为该数组；
      否则若有非空字符串 ``raw_text`` 则按其物理行展开；其余单行内容保持单行；
    - 任何解析失败/异常均不抛出，退回原有单行行为。
    """
    lines = raw_content.splitlines()
    if len(lines) != 1:
        return lines
    stripped = lines[0].strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return lines
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return lines
    if not isinstance(parsed, dict):
        return lines
    nested = parsed.get("lines")
    if isinstance(nested, list) and nested and all(isinstance(item, str) for item in nested):
        return list(nested)
    raw_text = parsed.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        return raw_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    return lines


class ContextCompactor:
    """可逆指针压缩器：阈值判定、摘要生成、原文落盘、事件推送与回读。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        event_publisher: EventPublisher | None = None,
        clock: Clock = utcnow,
        threshold_tokens: int | None = None,
        encoding_name: str = "cl100k_base",
    ) -> None:
        self._session_factory = session_factory
        self._event_publisher = (
            event_publisher if event_publisher is not None else RedisEventPublisher()
        )
        self._clock = clock
        self._threshold_tokens = (
            threshold_tokens if threshold_tokens is not None else settings.COMPACT_THRESHOLD_TOKENS
        )
        self._encoding = _get_encoding(encoding_name)

    # ------------------------------------------------------------------ token 计数

    def count_tokens(self, text: str) -> int:
        """等价于 ``len(cl100k_base.encode(text, disallowed_special=()))``。"""
        return len(self._encoding.encode(text, disallowed_special=()))

    # ------------------------------------------------------------------ 摘要

    def build_summary(self, raw_text: str, *, max_tokens: int = 150) -> str:
        """确定性单行摘要：总行数 + 错误码统计 + 首尾非空关键行，<= ``max_tokens``。"""
        lines = raw_text.splitlines()
        non_empty = [line.strip() for line in lines if line.strip()]
        first_line = non_empty[0] if non_empty else ""
        last_line = non_empty[-1] if non_empty else ""
        ranked_codes = sorted(
            Counter(_ERROR_CODE_PATTERN.findall(raw_text)).items(),
            key=lambda item: (-item[1], item[0]),
        )

        budget = max(1, int(max_tokens))
        # 预算不足时优先缩短 first/last 文本，再减少 codes 条数，最后才整体截断
        first_last_limits: tuple[int | None, ...] = (None, 80, 60, 40, 24, 16, 10, 6, 0)
        code_counts: list[int] = []
        if ranked_codes:
            code_counts.append(len(ranked_codes))
            if len(ranked_codes) > 1:
                code_counts.append(1)
        else:
            code_counts.append(0)

        for code_count in code_counts:
            selected_codes = ranked_codes[:code_count]
            for limit in first_last_limits:
                candidate = self._compose_summary(
                    total_lines=len(lines),
                    codes=selected_codes,
                    first_text=(
                        _clean_line(first_line) if limit is None else _clip(first_line, limit)
                    ),
                    last_text=(
                        _clean_line(last_line) if limit is None else _clip(last_line, limit)
                    ),
                )
                if self.count_tokens(candidate) <= budget:
                    return candidate

        # 极端预算兜底：只保留必要字段（lines + 至少 1 个错误码）并整体截断
        minimal = self._compose_summary(
            total_lines=len(lines),
            codes=ranked_codes[:1],
            first_text="",
            last_text="",
        )
        return self._truncate_to_tokens(minimal, budget)

    @staticmethod
    def _compose_summary(
        *,
        total_lines: int,
        codes: list[tuple[str, int]],
        first_text: str,
        last_text: str,
    ) -> str:
        parts = [f"lines={total_lines}"]
        if codes:
            parts.append("codes=" + ",".join(f"{code}={count}" for code, count in codes))
        parts.append(f"first={first_text}; last={last_text}")
        return "; ".join(parts)

    def _truncate_to_tokens(self, text_value: str, max_tokens: int) -> str:
        tokens = self._encoding.encode(text_value, disallowed_special=())
        if len(tokens) <= max_tokens:
            return text_value
        truncated = self._encoding.decode(tokens[:max_tokens], errors="ignore")
        return truncated.replace("\n", " ").replace('"', "'")

    # ------------------------------------------------------------------ 压缩与落盘

    async def compact_tool_output(
        self,
        *,
        thread_id: str,
        tool_name: str,
        raw_content: str,
        artifact_text: str | None = None,
    ) -> CompactResult:
        """超过阈值时把原文落 ``artifact_blobs`` 并返回 ARTIFACT_REF；等于阈值不压缩。

        ``raw_content`` 是模型实际观测文本，也是阈值与 ``raw_tokens`` 的口径；
        ``artifact_text`` 是可选的可读投影（缺省/空白时回退 ``raw_content``），
        用于落盘的 ``raw_content`` 与摘要 ``summary_text``。
        """
        raw_tokens = self.count_tokens(raw_content)
        if raw_tokens <= self._threshold_tokens:
            return CompactResult(
                text=raw_content,
                compacted=False,
                blob_id=None,
                raw_tokens=raw_tokens,
                compressed_tokens=raw_tokens,
                summary=None,
            )

        blob_id = f"blob_{uuid.uuid4().hex[:8]}"
        stored_text = (
            artifact_text
            if artifact_text is not None and artifact_text.strip() != ""
            else raw_content
        )
        summary_text = self.build_summary(stored_text)
        compressed_tokens = self.count_tokens(summary_text)
        ref_text = format_artifact_ref(
            blob_id=blob_id,
            tool_name=tool_name,
            raw_tokens=raw_tokens,
            compressed_tokens=compressed_tokens,
            summary_text=summary_text,
        )
        now = ensure_utc(self._clock())
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(_INSERT_BLOB_SQL),
                    {
                        "blob_id": blob_id,
                        "thread_id": thread_id,
                        "source_tool": tool_name,
                        "summary_text": summary_text,
                        "raw_content": stored_text,
                        "raw_tokens": raw_tokens,
                        "compressed_tokens": compressed_tokens,
                        "now": now,
                    },
                )
        await self._event_publisher.publish(
            thread_id,
            "context_compact",
            {
                "blob_id": blob_id,
                "tool": tool_name,
                "raw_tokens": raw_tokens,
                "compressed_tokens": compressed_tokens,
                "summary": summary_text,
            },
        )
        return CompactResult(
            text=ref_text,
            compacted=True,
            blob_id=blob_id,
            raw_tokens=raw_tokens,
            compressed_tokens=compressed_tokens,
            summary=summary_text,
        )

    # ------------------------------------------------------------------ 回读

    async def read_artifact_blob(
        self,
        blob_id: str,
        keyword: str = "",
        offset_lines: int = 0,
        limit_lines: int = 40,
    ) -> str:
        """按 blob_id 回读原文：返回 JSON 字符串（``sort_keys=True`` 确定性序列化）。"""
        async with self._session_factory() as session:
            result = await session.execute(text(_SELECT_BLOB_SQL), {"blob_id": blob_id})
            row = result.first()
        if row is None:
            raise ArtifactNotFound(f"blob not found: {blob_id}")

        lines = _decode_blob_lines(str(row[0]))
        total_lines = len(lines)
        if keyword:
            folded = keyword.casefold()
            matched_indices = [
                index for index, line in enumerate(lines) if folded in line.casefold()
            ]
            matched_lines = [index + 1 for index in matched_indices]
            candidates = matched_indices
        else:
            matched_lines = []
            candidates = list(range(total_lines))

        offset = max(0, int(offset_lines))
        limit = max(0, int(limit_lines))
        selected_indices = candidates[offset : offset + limit]
        line_numbers = [index + 1 for index in selected_indices]
        content = "\n".join(lines[index] for index in selected_indices)
        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_READ_CONTENT_BYTES:
            content = (
                encoded[:_MAX_READ_CONTENT_BYTES].decode("utf-8", errors="ignore")
                + _TRUNCATED_SUFFIX
            )
        payload: Mapping[str, Any] = {
            "blob_id": blob_id,
            "total_lines": total_lines,
            "keyword": keyword,
            "offset_lines": offset,
            "limit_lines": limit,
            "matched_lines": matched_lines,
            "line_numbers": line_numbers,
            "content": content,
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _clean_line(text_value: str) -> str:
    """单行化 + 双引号替换为单引号（摘要内不含 ``\\n`` 与 ``"``）。"""
    return " ".join(text_value.split()).replace('"', "'")


def _clip(text_value: str, limit: int) -> str:
    """把关键行截短到 ``limit`` 个字符（0 表示不保留正文内容）。"""
    cleaned = _clean_line(text_value)
    if limit <= 0:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip() + "..."
