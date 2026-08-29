"""AegisFlow 核心引擎层。

本包只放与传输层无关的领域代码（记忆引擎、Saga 协调器、上下文中间件、入库流水线），
依赖方向严格为：``errors`` / ``ports`` / ``app.config`` / ``app.db`` -> 业务子包；
禁止反向 import ``app.api``、``app.graph`` 与 LangGraph / LangChain 依赖。
"""

from __future__ import annotations
