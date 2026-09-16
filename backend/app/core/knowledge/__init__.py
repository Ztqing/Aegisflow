"""知识库混合检索模块（Stage 3 新增辅助模块：父子文档 RAG 的检索侧）。"""

from app.core.knowledge.retriever import KnowledgeHit, KnowledgeRetriever

__all__ = ["KnowledgeHit", "KnowledgeRetriever"]
