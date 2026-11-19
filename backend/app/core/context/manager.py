"""KV-Cache 友好上下文中间件（SPEC §1.6.3 / 契约 §6.1）。

组装规则（强约束）：

* ``Message[0]`` 只由该 domain 的静态 ``system_prefix`` + 固定工具使用规范组成，逐字节稳定，
  严禁注入当前时间、会话 ID、随机数或任何动态召回内容；
* 工具 Schema 按 ``function.name`` 升序，``json.dumps(..., sort_keys=True)`` 确定性序列化；
  阶段工具掩码只限制当前暴露的工具，不触碰历史消息里引用过的工具定义；
* 历史消息严格 Append-only：原样深拷贝、保留报错的工具消息、不重排不截断；
* 末尾动态尾注承载当前 UTC 时间、本轮召回的记忆、SOP 片段与用户输入。
"""

from __future__ import annotations

import copy
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.core.errors import AegisError, ErrorCode
from app.core.ports import Clock, canonical_json, ensure_utc, utcnow

ChatMessage = dict[str, Any]

# 模块级固定常量：只包含工具使用规范，不含时间 / 会话 / 随机内容
TOOL_USAGE_RULES: str = """工具使用规范：
1. 只依据本轮召回的双时态记忆、SOP 文档片段、历史工具结果与系统提供的数据作答，不臆造事实。
2. 调用任何工具前，先确认其前置只读依赖已在本会话中成功执行；
   提示 PRECONDITION_VIOLATION 时先补齐前置工具再重试。
3. 写操作失败会触发 Saga 自动回滚；高危不可逆操作必须等待人工审批结果，不得假定已被批准。
4. 工具结果被替换为 [ARTIFACT_REF ...] 时，表示完整原文已存入可逆指针；
   需要精确行时调用 read_artifact_blob(blob_id, keyword, offset, limit) 回读，
   不要要求重新输出完整日志。
5. 历史中被压缩的指针与报错消息保持原样，不要删除、改写或重排。"""


class ToolSchema(BaseModel):
    """单个工具的确定性 schema（冻结模型）。"""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    description: str = ""
    parameters: dict[str, Any] = {}

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | ToolSchema) -> ToolSchema:
        """接受两种形态：``{"tool_name"|"name", "description", "parameters"|"inputSchema"}``。

        MCP ``list_tools`` 返回的 ``Tool.model_dump()``（``name / description / inputSchema``）
        同样适用；``parameters`` 做深拷贝，避免与调用方共享嵌套字典。
        """
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS,
                f"tool schema must be a mapping, got {type(raw).__name__}",
            )
        name = raw.get("tool_name") or raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS, "tool schema requires a non-empty tool_name/name"
            )
        description = raw.get("description") or ""
        parameters = raw.get("parameters")
        if parameters is None:
            parameters = raw.get("inputSchema")
        if parameters is None:
            parameters = {}
        if not isinstance(parameters, Mapping):
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS,
                f"tool schema parameters must be a mapping for tool {name}",
            )
        return cls(
            tool_name=name,
            description=str(description),
            parameters=copy.deepcopy(dict(parameters)),
        )


@dataclass(frozen=True)
class ContextBundle:
    """一次上下文组装的完整结果：消息、确定性工具列表及其序列化文本。"""

    messages: list[ChatMessage]
    tools: list[dict[str, Any]]
    tools_json: str


def _get_field(item: Any, key: str) -> Any:
    """统一读取映射键或对象属性（``MemoryHit`` / 文档检索结果 / 普通 dict 均可用）。"""
    if isinstance(item, Mapping):
        return item.get(key)
    return getattr(item, key, None)


class ContextManager:
    """KV-Cache 友好上下文中间件（纯内存类，不依赖数据库 / Redis）。"""

    def __init__(
        self,
        *,
        domain_prefixes: Mapping[str, str] | None = None,
        tool_catalog: Mapping[str, Sequence[ToolSchema | Mapping[str, Any]]] | None = None,
        tool_usage_rules: str = TOOL_USAGE_RULES,
        clock: Clock = utcnow,
    ) -> None:
        self._domain_prefixes: dict[str, str] = dict(domain_prefixes or {})
        self._tool_catalog: dict[str, list[ToolSchema]] = {
            domain_id: [ToolSchema.from_mapping(tool) for tool in tools]
            for domain_id, tools in (tool_catalog or {}).items()
        }
        self._tool_usage_rules = tool_usage_rules
        self._clock = clock

    # ------------------------------------------------------------------ 目录管理

    def set_domain_prefix(self, domain_id: str, system_prefix: str) -> None:
        """注册 / 更新某 domain 的静态 system 前缀。"""
        self._domain_prefixes[domain_id] = system_prefix

    def set_domain_tools(
        self, domain_id: str, tools: Sequence[ToolSchema | Mapping[str, Any]]
    ) -> None:
        """注册 / 替换某 domain 的工具目录（不影响历史消息与已有上下文）。"""
        self._tool_catalog[domain_id] = [ToolSchema.from_mapping(tool) for tool in tools]

    def _require_prefix(self, domain_id: str) -> str:
        prefix = self._domain_prefixes.get(domain_id)
        if prefix is None:
            raise AegisError(ErrorCode.DOMAIN_NOT_FOUND, f"domain not registered: {domain_id}")
        return prefix

    def _require_catalog(self, domain_id: str) -> list[ToolSchema]:
        catalog = self._tool_catalog.get(domain_id)
        if catalog is None:
            raise AegisError(ErrorCode.DOMAIN_NOT_FOUND, f"domain not registered: {domain_id}")
        return catalog

    # ------------------------------------------------------------------ 静态前缀

    def build_system_message(self, domain_id: str) -> ChatMessage:
        """``Message[0]``：仅静态前缀 + 工具使用规范，逐字节稳定。"""
        prefix = self._require_prefix(domain_id)
        content = f"{prefix.rstrip()}\n\n{self._tool_usage_rules.strip()}"
        return {"role": "system", "content": content}

    # ------------------------------------------------------------------ 工具 Schema

    def masked_tool_names(
        self, domain_id: str, allowed_tools: Collection[str] | None = None
    ) -> list[str]:
        """当前阶段允许暴露的工具名（升序）；掩码与目录求交集，不修改目录。"""
        names = {schema.tool_name for schema in self._require_catalog(domain_id)}
        if allowed_tools is not None:
            names &= set(allowed_tools)
        return sorted(names)

    def build_tool_schemas(
        self, domain_id: str, allowed_tools: Collection[str] | None = None
    ) -> list[dict[str, Any]]:
        """确定性 OpenAI function-tool 列表（按 ``function.name`` 升序）。"""
        by_name = {schema.tool_name: schema for schema in self._require_catalog(domain_id)}
        schemas: list[dict[str, Any]] = []
        for name in self.masked_tool_names(domain_id, allowed_tools):
            schema = by_name[name]
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": schema.tool_name,
                        "description": schema.description,
                        "parameters": copy.deepcopy(schema.parameters),
                    },
                }
            )
        return schemas

    def serialize_tool_schemas(self, schemas: Sequence[Mapping[str, Any]]) -> str:
        """按 ``function.name`` 升序后 ``json.dumps(ensure_ascii=False, sort_keys=True)``。"""
        ordered = sorted(
            (dict(schema) for schema in schemas),
            key=lambda schema: str(schema.get("function", {}).get("name", "")),
        )
        return canonical_json(ordered)

    # ------------------------------------------------------------------ 动态尾注

    def render_tail_note(
        self,
        *,
        now: datetime,
        memories: Sequence[Mapping[str, Any] | Any] = (),
        docs: Sequence[Mapping[str, Any] | Any] = (),
        current_input: str,
    ) -> str:
        """渲染当前轮动态尾注（固定四段：时间 / 记忆 / SOP 片段 / 用户输入）。"""
        timestamp = ensure_utc(now).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines: list[str] = [
            f"[当前 UTC 时间] {timestamp}",
            "[本轮召回的双时态记忆]",
        ]
        memory_lines = [self._render_memory(item) for item in memories]
        lines.extend(memory_lines or ["- (无)"])
        lines.append("[本轮召回的 SOP 文档片段]")
        doc_lines = [self._render_doc(item) for item in docs]
        lines.extend(doc_lines or ["- (无)"])
        lines.append("[用户当前输入]")
        lines.append(current_input)
        return "\n".join(lines)

    @staticmethod
    def _render_memory(item: Mapping[str, Any] | Any) -> str:
        entity_key = _get_field(item, "entity_key")
        content = _get_field(item, "content")
        if entity_key is None and content is None:
            return str(item)
        return f"- ({entity_key}) {content}"

    @staticmethod
    def _render_doc(item: Mapping[str, Any] | Any) -> str:
        filename = _get_field(item, "filename")
        doc_id = _get_field(item, "doc_id")
        snippet = (
            _get_field(item, "child_content")
            or _get_field(item, "content")
            or _get_field(item, "parent_content")
        )
        if filename is None and doc_id is None and snippet is None:
            return str(item)
        label = filename or doc_id or "doc"
        return f"- ({label}) {snippet or ''}"

    # ------------------------------------------------------------------ 消息组装

    def build_messages(
        self,
        *,
        domain_id: str,
        history: Sequence[ChatMessage] = (),
        current_input: str,
        memories: Sequence[Mapping[str, Any] | Any] = (),
        docs: Sequence[Mapping[str, Any] | Any] = (),
        now: datetime | None = None,
    ) -> list[ChatMessage]:
        """``[system, *history 深拷贝, user 尾注]``；历史含 system 角色抛 ``INVALID_HISTORY``。"""
        system_message = self.build_system_message(domain_id)
        history_list = list(history)
        for message in history_list:
            if not isinstance(message, Mapping):
                raise AegisError(
                    ErrorCode.INVALID_HISTORY,
                    f"history message must be a mapping, got {type(message).__name__}",
                )
            if message.get("role") == "system":
                raise AegisError(
                    ErrorCode.INVALID_HISTORY,
                    "history must not contain system messages; Message[0] is reserved "
                    "for the static system prefix",
                )
        tail_note = self.render_tail_note(
            now=now if now is not None else self._clock(),
            memories=memories,
            docs=docs,
            current_input=current_input,
        )
        messages: list[ChatMessage] = [system_message]
        messages.extend(copy.deepcopy(history_list))
        messages.append({"role": "user", "content": tail_note})
        return messages

    def build_context(
        self,
        *,
        domain_id: str,
        history: Sequence[ChatMessage] = (),
        current_input: str,
        memories: Sequence[Mapping[str, Any] | Any] = (),
        docs: Sequence[Mapping[str, Any] | Any] = (),
        allowed_tools: Collection[str] | None = None,
        now: datetime | None = None,
    ) -> ContextBundle:
        """组装消息 + 当前阶段暴露的工具 Schema（与 ``build_messages`` 完全一致）。"""
        messages = self.build_messages(
            domain_id=domain_id,
            history=history,
            current_input=current_input,
            memories=memories,
            docs=docs,
            now=now,
        )
        tools = self.build_tool_schemas(domain_id, allowed_tools)
        return ContextBundle(
            messages=messages,
            tools=tools,
            tools_json=self.serialize_tool_schemas(tools),
        )
