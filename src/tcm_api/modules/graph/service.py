"""图谱预览：种子取自会话快照（证型 → 证据原子 → 主方），无会话时随机。"""

from ...container import Container
from ...deps import Doctor
from ...errors import ApiError
from .vis import decorate


class GraphService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def subgraph(
        self, doctor: Doctor, session_id: str | None, depth: int, limit: int
    ) -> dict:
        if not 1 <= depth <= 3 or not 10 <= limit <= 200:
            raise ApiError(422, "invalid_query", "depth 取 1–3，limit 取 10–200")
        explorer = self._container.graph_explorer
        if explorer is None:
            raise ApiError(503, "graph_unavailable", "当前部署没有图谱能力")

        seeds = self._seeds(doctor, session_id) if session_id else []
        try:
            nodes, edges = explorer.subgraph(seeds, depth, limit)
        except Exception as exc:  # Neo4j 连接/语句失败都按「图谱不可用」处理
            raise ApiError(503, "graph_unavailable", f"图谱查询失败：{exc}") from exc
        return decorate(nodes, edges)

    def _seeds(self, doctor: Doctor, session_id: str) -> list[str]:
        from ..agent.service import AgentService

        view = AgentService(self._container).session(session_id, doctor).snapshot()
        seeds: list[str] = []
        if view.diagnosis.top:
            syndrome_id = view.diagnosis.top.get("syndrome_id")
            if syndrome_id:
                seeds.append(str(syndrome_id))
        seeds.extend(
            evidence.atom_id for evidence in view.evidence
            if evidence.status == "active"
        )
        if view.formulas.primary:
            seeds.append(view.formulas.primary)
        return [seed for seed in dict.fromkeys(seeds) if seed]
