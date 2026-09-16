"""OpenAI 兼容的 LLM 与 Embedding 客户端（SPEC 第 2 节 / STAGE2_INTERFACES §10.1）。

所有模型名、Base URL、API Key 与向量维度只从 :mod:`app.config` 读取，不硬编码供应商
私有参数，也不在业务代码里出现 ``os.getenv``：

* :class:`OpenAICompatibleEmbedder` 实现 ``Embedder`` 端口，调用
  ``POST {OPENAI_BASE_URL}/embeddings``，返回严格 ``EMBEDDING_DIM``（1536）维向量；
* :class:`OpenAICompatibleLLM` 封装 ``langchain-openai.ChatOpenAI`` 的流式调用，
  聚合 token 增量、工具调用与 usage（含 cached tokens）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_openai import ChatOpenAI
from openai import AsyncOpenAI, BadRequestError

from app.config import settings
from app.core.errors import EmbeddingError
from app.core.ports import validate_embedding_vectors

DeltaCallback = Callable[[str], Awaitable[None]]


def content_to_text(content: Any) -> str:
    """把 LangChain / OpenAI 消息的 content（str 或内容块列表）归一为纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _extract_usage(message: AIMessage | AIMessageChunk | None) -> tuple[int, int, int]:
    """从 LangChain 消息中提取 ``(prompt_tokens, cached_tokens, completion_tokens)``。"""
    if message is None:
        return 0, 0, 0
    usage: Mapping[str, Any] = getattr(message, "usage_metadata", None) or {}
    prompt_tokens = int(usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("output_tokens") or 0)
    details = usage.get("input_token_details") or {}
    cached_tokens = int(details.get("cache_read") or 0)
    if not usage:
        # 兼容只回传 OpenAI 原生 token_usage 的供应商
        response_metadata = getattr(message, "response_metadata", None) or {}
        token_usage = response_metadata.get("token_usage") or {}
        prompt_tokens = int(token_usage.get("prompt_tokens") or 0)
        completion_tokens = int(token_usage.get("completion_tokens") or 0)
        prompt_details = token_usage.get("prompt_tokens_details") or {}
        cached_tokens = int(prompt_details.get("cached_tokens") or 0)
    return prompt_tokens, cached_tokens, completion_tokens


@dataclass
class LLMResult:
    """一次 LLM 调用的聚合结果（文本、工具调用与 token 统计）。"""

    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str | None = None


class OpenAICompatibleLLM:
    """基于 ``ChatOpenAI`` 的流式对话客户端（模型与端点全部来自 settings）。"""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        temperature: float = 0.0,
        timeout: float = 90.0,
        max_retries: int = 1,
    ) -> None:
        self.model = model or settings.LLM_MODEL
        self._llm = ChatOpenAI(
            model=self.model,
            api_key=api_key or settings.OPENAI_API_KEY,
            base_url=base_url or settings.OPENAI_BASE_URL,
            temperature=temperature,
            streaming=True,
            stream_usage=True,
            max_retries=max_retries,
            timeout=timeout,
        )

    @staticmethod
    def _normalize_tool_calls(raw_calls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for index, call in enumerate(raw_calls):
            name = str(call.get("name") or "")
            if not name:
                continue
            args = call.get("args")
            normalized.append(
                {
                    "name": name,
                    "args": dict(args) if isinstance(args, Mapping) else {},
                    "id": str(call.get("id") or f"call_{index}"),
                    "type": "tool_call",
                }
            )
        return normalized

    async def stream_chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: str | None = None,
        on_delta: DeltaCallback | None = None,
    ) -> LLMResult:
        """流式调用 LLM：逐段回调 ``on_delta``，返回聚合后的文本 / 工具调用 / usage。"""
        runnable: Any = self._llm
        if tools:
            if tool_choice is not None:
                runnable = self._llm.bind_tools(list(tools), tool_choice=tool_choice)
            else:
                runnable = self._llm.bind_tools(list(tools))

        aggregated: AIMessageChunk | None = None
        content_parts: list[str] = []
        async for chunk in runnable.astream(list(messages)):
            aggregated = chunk if aggregated is None else aggregated + chunk
            text = content_to_text(chunk.content)
            if text:
                content_parts.append(text)
                if on_delta is not None:
                    await on_delta(text)

        prompt_tokens, cached_tokens, completion_tokens = _extract_usage(aggregated)
        raw_tool_calls = list(getattr(aggregated, "tool_calls", None) or []) if aggregated else []
        finish_reason: str | None = None
        if aggregated is not None:
            response_metadata = aggregated.response_metadata or {}
            raw_finish = response_metadata.get("finish_reason")
            finish_reason = str(raw_finish) if raw_finish is not None else None
        return LLMResult(
            content="".join(content_parts),
            tool_calls=self._normalize_tool_calls(raw_tool_calls),
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            completion_tokens=completion_tokens,
            finish_reason=finish_reason,
        )

    async def invoke(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float | None = None,
    ) -> LLMResult:
        """非流式调用（用于 memory_writer 的结构化抽取）。"""
        runnable: Any = self._llm
        if temperature is not None:
            runnable = self._llm.bind(temperature=temperature)
        response: AIMessage = await runnable.ainvoke(list(messages))
        prompt_tokens, cached_tokens, completion_tokens = _extract_usage(response)
        return LLMResult(
            content=content_to_text(response.content),
            tool_calls=self._normalize_tool_calls(getattr(response, "tool_calls", None) or []),
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            completion_tokens=completion_tokens,
            finish_reason=None,
        )


class OpenAICompatibleEmbedder:
    """实现 ``Embedder`` 端口的 OpenAI 兼容 Embedding 客户端。"""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        dimensions: int | None = None,
        batch_size: int = 32,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.model = model or settings.EMBEDDING_MODEL
        self.dimensions = dimensions if dimensions is not None else settings.EMBEDDING_DIM
        self._batch_size = max(1, int(batch_size))
        self._client = client or AsyncOpenAI(
            api_key=api_key or settings.OPENAI_API_KEY,
            base_url=base_url or settings.OPENAI_BASE_URL,
            max_retries=2,
            timeout=60.0,
        )

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        try:
            response = await self._client.embeddings.create(
                model=self.model, input=batch, dimensions=self.dimensions
            )
        except BadRequestError as exc:
            # 部分兼容端点不支持 dimensions 参数（模型原生维度即 1536）：仅当报错明确
            # 指向 dimensions 时回退为不带该参数的调用，再交由维度校验把关。
            if "dimension" not in str(exc).lower():
                raise EmbeddingError(
                    f"embedding request rejected: {type(exc).__name__}",
                    detail={"model": self.model},
                ) from exc
            try:
                response = await self._client.embeddings.create(model=self.model, input=batch)
            except Exception as retry_exc:
                raise EmbeddingError(
                    f"embedding request failed: {type(retry_exc).__name__}",
                    detail={"model": self.model},
                ) from retry_exc
        except Exception as exc:
            raise EmbeddingError(
                f"embedding request failed: {type(exc).__name__}",
                detail={"model": self.model},
            ) from exc
        ordered = sorted(response.data, key=lambda item: int(item.index))
        return [[float(value) for value in item.embedding] for item in ordered]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """批量计算 Embedding；返回条数、维度与有限性由 ``validate_embedding_vectors`` 校验。"""
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            vectors.extend(await self._embed_batch(batch))
        return validate_embedding_vectors(
            vectors, expected_count=len(texts), expected_dim=self.dimensions
        )

    async def aclose(self) -> None:
        await self._client.close()


__all__ = [
    "LLMResult",
    "OpenAICompatibleEmbedder",
    "OpenAICompatibleLLM",
    "content_to_text",
]
