from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from unicodedata import normalize

from schemas.agent_decision import AgentScene


@dataclass(frozen=True)
class KnowledgeEntry:
    """One version of a shop's knowledge entry, with a stable ID and aware timestamps."""

    knowledge_id: str
    shop_id: str
    scene: AgentScene
    text: str
    source: str
    version: int
    effective_at: datetime
    product_id: str | None = None
    expires_at: datetime | None = None
    keywords: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()

    @property
    def evidence_id(self) -> str:
        return f"{self.knowledge_id}:v{self.version}"


def _normalize_text(text: str) -> str:
    return " ".join(normalize("NFKC", text).casefold().split())


def retrieve_knowledge(
    query: str,
    entries: Iterable[KnowledgeEntry],
    *,
    shop_id: str,
    scene: AgentScene,
    product_id: str | None = None,
    at: datetime | None = None,
    limit: int = 3,
) -> list[KnowledgeEntry]:
    """Find relevant knowledge using the shop and product from the trusted session context."""
    normalized_query = _normalize_text(query)
    if not normalized_query or limit <= 0:
        return []

    at = at if at is not None else datetime.now(UTC)
    latest_by_id: dict[str, KnowledgeEntry] = {}
    for entry in entries:
        if entry.shop_id != shop_id or entry.effective_at > at:
            continue
        latest = latest_by_id.get(entry.knowledge_id)
        if latest is None or entry.version > latest.version:
            latest_by_id[entry.knowledge_id] = entry

    matches: list[tuple[int, KnowledgeEntry]] = []
    for entry in latest_by_id.values():
        if entry.scene != scene or (entry.product_id is not None and entry.product_id != product_id):
            continue
        if entry.expires_at is not None and entry.expires_at <= at:
            continue
        terms = {_normalize_text(term) for term in (*entry.keywords, *entry.aliases)}
        score = sum(term in normalized_query for term in terms if term)
        if score:
            matches.append((score, entry))

    matches.sort(key=lambda match: (match[1].product_id is None, -match[0], match[1].knowledge_id))
    return [entry for _, entry in matches[:limit]]
