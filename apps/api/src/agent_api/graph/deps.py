from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from agent_api.approvals.store import ApprovalStore
from agent_api.audit.log import AuditLog
from agent_api.domain.backend import SupportBackend
from agent_api.gateway.cache import ResponseCache
from agent_api.gateway.gateway import ModelGateway
from agent_api.guardrails.injection import InjectionScreen
from agent_api.guardrails.input import InputGuard
from agent_api.guardrails.output import OutputGuard
from agent_api.rag.retrieval import Retriever
from agent_api.tools.executor import ToolExecutor


@dataclass
class GraphDeps:
    gateway: ModelGateway
    input_guard: InputGuard
    screen: InjectionScreen
    output_guard: OutputGuard
    retriever: Retriever
    executor: ToolExecutor
    backend: SupportBackend
    approvals: ApprovalStore
    audit: AuditLog
    cache: ResponseCache
    refund_threshold: Decimal
    max_tool_calls: int = 8
    max_revisions: int = 1
    top_k: int = 4
    approval_ttl_seconds: int = 86_400
