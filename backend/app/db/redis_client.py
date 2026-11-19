"""Redis 原子操作层：分布式锁 / 滑动窗口限流 / 语义查询缓存 / SSE 事件缓冲。

严格实现 docs/contracts/DATA_MODEL.md §2 的四类 key 模板，key 统一带 ``settings.REDIS_KEY_PREFIX``
（``aegis:``）前缀：

* 分布式锁 ``aegis:lock:{domain_id}:{entity_key}``，TTL 30s，``SET NX EX`` +
  Lua 校验 token 后 ``DEL``；
* 滑动窗口限流 ``aegis:rl:{client_id}``，TTL 60s，``ZREMRANGEBYSCORE`` →
  ``ZCARD`` → ``ZADD``；
* 语义查询缓存 ``aegis:cache:{domain_id}:{sha256}``，TTL 600s，
  版本号 ``aegis:ver:{domain_id}`` 做批量失效；
* SSE 事件缓冲 ``aegis:stream:{thread_id}``，TTL 3600s，``XADD`` + ``XRANGE`` 断线补发。

错误语义：本模块**不抛业务异常类**（Stage 1 不新增错误类型文件），一律用返回值表达失败：
锁被占返回 ``None``，释放失败返回 ``False``，缓存未命中返回 ``None``。
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis

from app.config import settings

# ---------------------------------------------------------------------------- 客户端单例

_redis_client: Redis | None = None


def get_redis() -> Redis:
    """返回进程内唯一的异步 Redis 客户端（首次调用时惰性创建）。

    ``decode_responses=True``：本层的锁 token、缓存 envelope、SSE 字段全是文本，
    统一解码成 ``str`` 可避免调用方反复 ``.decode()``。
    """
    global _redis_client
    if _redis_client is None:
        _redis_client = Redis.from_url(
            settings.REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
            health_check_interval=30,
        )
    return _redis_client


async def close_redis() -> None:
    """关闭连接池并在 FastAPI ``lifespan`` 退出阶段重置单例。"""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


# ---------------------------------------------------------------------------- key 构造


def lock_key(domain_id: str, entity_key: str) -> str:
    """``aegis:lock:{domain_id}:{entity_key}``"""
    return f"{settings.REDIS_KEY_PREFIX}lock:{domain_id}:{entity_key}"


def rate_limit_key(client_id: str) -> str:
    """``aegis:rl:{client_id}``"""
    return f"{settings.REDIS_KEY_PREFIX}rl:{client_id}"


def semantic_cache_key(domain_id: str, query: str) -> str:
    """``aegis:cache:{domain_id}:{sha256}``

    sha256 的输入同时包含 ``domain_id`` 与 ``query``：同一句问话在不同行业场景下
    召回的记忆与 SOP 完全不同，若只对 query 取哈希会串场景命中错误答案。
    """
    digest = hashlib.sha256(f"{domain_id}\x1f{query}".encode()).hexdigest()
    return f"{settings.REDIS_KEY_PREFIX}cache:{domain_id}:{digest}"


def domain_version_key(domain_id: str) -> str:
    """``aegis:ver:{domain_id}``"""
    return f"{settings.REDIS_KEY_PREFIX}ver:{domain_id}"


def stream_key(thread_id: str) -> str:
    """``aegis:stream:{thread_id}``"""
    return f"{settings.REDIS_KEY_PREFIX}stream:{thread_id}"


# ---------------------------------------------------------------------------- 1. 分布式锁

# 释放锁必须"先比对再删除"：若客户端 A 的锁因 TTL 到期被自动释放、又被客户端 B 抢到，
# A 执行完直接 DEL 会误删 B 的锁。Lua 脚本在 Redis 单线程内原子完成比对 + 删除，
# 这是 docs/conventions/CODING.md §1.2 明确要求的写法。
_LOCK_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


async def acquire_lock(domain_id: str, entity_key: str, ttl: int = 30) -> str | None:
    """尝试获取写工具分布式锁。

    ``SET key token NX EX ttl``：``NX`` 保证只有第一个持有者成功，``EX`` 兜底
    防死锁（进程崩溃时锁不会永久占住）。返回持有凭证 token；被占用返回 ``None``。
    """
    token = uuid.uuid4().hex
    acquired = await get_redis().set(lock_key(domain_id, entity_key), token, nx=True, ex=ttl)
    return token if acquired else None


async def release_lock(domain_id: str, entity_key: str, token: str) -> bool:
    """按 token 校验后释放锁。token 不匹配（锁已过期并被他人持有）时返回 ``False``。"""
    released = await get_redis().eval(
        _LOCK_RELEASE_LUA,
        1,
        lock_key(domain_id, entity_key),
        token,
    )
    return int(released) == 1


@asynccontextmanager
async def redis_lock(
    domain_id: str,
    entity_key: str,
    ttl: int = settings.LOCK_TTL_SEC,
) -> AsyncIterator[str | None]:
    """``async with`` 形式的锁，``try/finally`` 保证任何异常路径都会释放（CODING_STANDARDS 1.2）。

    用法::

        async with redis_lock("it_ops", "payment-svc") as token:
            if token is None:
                return LOCK_CONFLICT            # 锁被其他并发会话占用
            await do_write()
    """
    token = await acquire_lock(domain_id, entity_key, ttl=ttl)
    try:
        yield token
    finally:
        # 未拿到锁（token is None）时不能调 release，否则会删掉别人的锁
        if token is not None:
            await release_lock(domain_id, entity_key, token)


# ---------------------------------------------------------------------------- 2. 滑动窗口限流


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """限流判定结果。``retry_after_sec`` 仅在 ``allowed=False`` 时有意义（≥1 秒）。"""

    allowed: bool
    remaining: int
    retry_after_sec: int
    limit: int


async def _redis_now() -> float:
    """取 Redis 服务端时间（秒，含小数）。

    限流窗口的边界必须由**单一时钟源**决定：若各应用实例用本机 ``time.time()``，
    时钟漂移会让同一窗口在不同实例上算出不同的 ``now - window``，从而漏限或误限。
    """
    seconds, micros = await get_redis().time()
    return float(int(seconds)) + float(int(micros)) / 1_000_000


async def check_rate_limit(
    client_id: str,
    limit: int | None = None,
    window_sec: int | None = None,
) -> RateLimitResult:
    """ZSET 滑动窗口限流（DATA_MODEL §2）。

    步骤与顺序严格按规范：``ZREMRANGEBYSCORE`` 清理窗口外旧记录 → ``ZCARD`` 判超限
    → 未超限则 ``ZADD`` 新记录并 ``EXPIRE``。分数用 Redis 时间戳，成员值额外带
    uuid 后缀，避免同一微秒内的两次请求被 ZSET 去重成一条（那会少记一次请求）。
    """
    client = get_redis()
    rpm = limit if limit is not None else settings.RATE_LIMIT_RPM
    window = window_sec if window_sec is not None else settings.RATE_LIMIT_WINDOW_SEC
    key = rate_limit_key(client_id)

    now = await _redis_now()

    # 清理与计数放在同一个事务性 pipeline 里，减少一次 RTT
    pipe = client.pipeline(transaction=True)
    pipe.zremrangebyscore(key, 0, now - window)
    pipe.zcard(key)
    results = await pipe.execute()
    current = int(results[1])

    if current >= rpm:
        # 窗口内已满：用窗口内最早那条记录的分数推算最早释放名额的时刻
        oldest = await client.zrange(key, 0, 0, withscores=True)
        if oldest:
            retry_after = max(1, math.ceil(float(oldest[0][1]) + window - now))
        else:
            retry_after = window
        return RateLimitResult(
            allowed=False,
            remaining=0,
            retry_after_sec=retry_after,
            limit=rpm,
        )

    member = f"{now:.6f}-{uuid.uuid4().hex}"
    write_pipe = client.pipeline(transaction=True)
    write_pipe.zadd(key, {member: now})
    # TTL 与窗口等长：窗口整体滑走后 key 自动消失，不会留下无界增长的 ZSET
    write_pipe.expire(key, window)
    await write_pipe.execute()

    return RateLimitResult(
        allowed=True,
        remaining=max(0, rpm - current - 1),
        retry_after_sec=0,
        limit=rpm,
    )


# ---------------------------------------------------------------------------- 3. 语义查询缓存
#
# 只对"纯只读问答"缓存（DATA_MODEL §2）。失效机制不靠遍历删 key，而是靠版本号：
# 任何 memories 写入 / knowledge 更新都 ``INCR aegis:ver:{domain_id}``，
# 旧缓存条目内嵌的 version 与新版本不一致即视为未命中，从而一次 INCR 完成批量失效。


async def get_domain_version(domain_id: str) -> int:
    """读取场景缓存版本号；从未递增过时视为 0。"""
    raw = await get_redis().get(domain_version_key(domain_id))
    return int(raw) if raw is not None else 0


async def bump_domain_version(domain_id: str) -> int:
    """递增场景缓存版本号，使该场景下所有已缓存问答立即失效。返回新版本号。"""
    return int(await get_redis().incr(domain_version_key(domain_id)))


async def get_semantic_cache(domain_id: str, query: str) -> Any | None:
    """读缓存。返回缓存 payload；未命中 / 版本过期 / 内容损坏一律返回 ``None``。"""
    raw = await get_redis().get(semantic_cache_key(domain_id, query))
    if raw is None:
        return None
    try:
        envelope: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError:
        # 缓存内容被写坏（例如旧版本格式）时按未命中处理，让上层重算并覆写
        return None
    if int(envelope.get("version", -1)) != await get_domain_version(domain_id):
        # 版本号不一致 ⇒ 该场景的 memories/knowledge 已更新，旧答案必须作废
        return None
    return envelope.get("payload")


async def set_semantic_cache(
    domain_id: str,
    query: str,
    payload: Any,
    ttl: int | None = None,
) -> None:
    """写缓存，条目内嵌当前版本号，供读取时校验。"""
    version = await get_domain_version(domain_id)
    envelope = json.dumps(
        {"version": version, "domain_id": domain_id, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
    )
    await get_redis().set(
        semantic_cache_key(domain_id, query),
        envelope,
        ex=ttl if ttl is not None else settings.SEMANTIC_CACHE_TTL_SEC,
    )


# ---------------------------------------------------------------------------- 4. SSE 事件缓冲

# 用 Lua 一次性完成"取服务端时间 → 推导单调递增 entry id → XADD → EXPIRE"。
# 这样 SSE 的 `id:` 字段与 Redis entry id 严格相等：浏览器把收到的 id 原样回传为
# `Last-Event-ID`，服务端就能用 `XRANGE (id +` 精确补发，不会漏发也不会重发。
_STREAM_PUBLISH_LUA = """
local t = redis.call('TIME')
local ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local seq = 0
local last = redis.call('XREVRANGE', KEYS[1], '+', '-', 'COUNT', 1)
if last[1] then
    local last_id = last[1][1]
    local sep = string.find(last_id, '-', 1, true)
    local last_ms = tonumber(string.sub(last_id, 1, sep - 1))
    local last_seq = tonumber(string.sub(last_id, sep + 1))
    if last_ms and last_ms >= ms then
        -- 同一毫秒内的连续事件：沿用毫秒并递增序号，保证 entry id 严格单调
        ms = last_ms
        seq = (last_seq or 0) + 1
    end
end
local entry_id = string.format('%d-%d', ms, seq)
redis.call('XADD', KEYS[1], entry_id, 'event', ARGV[1], 'data', ARGV[2], 'id', entry_id)
redis.call('EXPIRE', KEYS[1], ARGV[3])
return entry_id
"""


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """一条 SSE 事件。字段名与 API_SSE §3 的 ``event`` / ``data`` 以及 ``Last-Event-ID`` 对齐。"""

    id: str
    event: str
    data: str


async def publish_stream_event(thread_id: str, event: str, data: Any) -> str:
    """向 ``aegis:stream:{thread_id}`` 追加一条事件，返回 entry id（即 SSE 的 ``id:``）。

    ``data`` 允许传 dict/list，内部统一 ``json.dumps``（``sort_keys=True`` 保证同内容
    序列化结果稳定，便于前端 diff 与断线补发比对）。
    """
    if isinstance(data, str):
        payload = data
    else:
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    entry_id = await get_redis().eval(
        _STREAM_PUBLISH_LUA,
        1,
        stream_key(thread_id),
        event,
        payload,
        settings.SSE_STREAM_TTL_SEC,
    )
    return str(entry_id)


async def read_stream_events(
    thread_id: str,
    last_event_id: str | None = None,
    count: int = 100,
) -> list[StreamEvent]:
    """读取事件列表，支持断线补发。

    * ``last_event_id is None``：从最早一条开始取（首次连接或全量回放）；
    * ``last_event_id`` 非空：取**严格大于**该 id 的后续事件（``XRANGE (id +``），
      对应客户端重连时携带的 ``Last-Event-ID``。

    需要"追新"而非"回放"时，调用方可在拿到结果后用 ``XREAD`` 从末尾 id 继续阻塞读。
    """
    key = stream_key(thread_id)
    minimum = f"({last_event_id}" if last_event_id else "-"
    entries = await get_redis().xrange(key, min=minimum, max="+", count=count)
    events: list[StreamEvent] = []
    for entry_id, fields in entries:
        events.append(
            StreamEvent(
                id=str(fields.get("id", entry_id)),
                event=str(fields.get("event", "message")),
                data=str(fields.get("data", "")),
            )
        )
    return events
