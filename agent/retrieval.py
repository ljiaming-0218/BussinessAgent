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


_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("尺寸", "大小", "多大", "长宽", "多宽", "多高", "多长", "直径", "外径", "内径", "折叠", "放得下", "放的下", "能放", "装得下", "装的下", "规格", "cm", "厘米"),
    ("容量", "多少升", "几升", "ml", "毫升", "能装多少"),
    ("承重", "结实", "能放多重", "承重多少", "kg", "公斤", "斤"),
    ("材质", "材料", "什么做的", "塑料", "不锈钢", "pp", "pet", "食品级", "异味"),
    ("耐温", "耐高温", "开水", "热水", "微波炉", "洗碗机", "机洗", "洗衣机", "水洗", "清洗", "保养"),
    ("安装", "免打孔", "打孔", "瓷砖", "墙面", "背胶", "粘胶"),
    ("价格", "多少钱", "几块", "怎么卖", "标价", "售价"),
    ("包邮", "邮费", "运费", "快递", "发货", "截单", "什么时候发", "几天发", "偏远", "新疆", "西藏", "青海", "宁夏", "甘肃", "内蒙", "海南"),
    ("成色", "全新", "二手", "拆封", "瑕疵", "尾单", "微瑕"),
    ("便宜", "少点", "小刀", "砍价", "优惠", "抹零", "包邮价", "多件", "买两个", "买几个", "一口价"),
)


def _normalize_text(text: str) -> str:
    return " ".join(normalize("NFKC", text).casefold().split())


def _char_bigrams(text: str) -> set[str]:
    compact = "".join(ch for ch in text if not ch.isspace())
    if len(compact) < 2:
        return set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def _score_entry(normalized_query: str, query_bigrams: set[str], entry: KnowledgeEntry) -> int:
    terms = {_normalize_text(term) for term in (*entry.keywords, *entry.aliases)}
    exact_hits = sum(term in normalized_query for term in terms if term)
    if exact_hits:
        score = exact_hits * 100
    else:
        score = 0

    entry_blob = _normalize_text(" ".join((*entry.keywords, *entry.aliases, entry.text)))
    synonym_hits = 0
    for group in _SYNONYM_GROUPS:
        if any(token in normalized_query for token in group) and any(token in entry_blob for token in group):
            synonym_hits += 1
    if synonym_hits:
        score += synonym_hits * 40

    if not score and query_bigrams:
        term_bigrams: set[str] = set()
        for term in (*entry.keywords, *entry.aliases):
            term_bigrams.update(_char_bigrams(_normalize_text(term)))
        overlap = len(query_bigrams & term_bigrams)
        if overlap >= 2:
            ratio = overlap / max(1, min(len(query_bigrams), len(term_bigrams)))
            if ratio >= 0.35:
                score += max(1, min(30, int(ratio * 30)))

    return score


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
    """Find relevant knowledge using exact keyword, synonym, and bigram hybrid matching."""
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

    query_bigrams = _char_bigrams(normalized_query)
    matches: list[tuple[int, KnowledgeEntry]] = []
    for entry in latest_by_id.values():
        if entry.scene != scene or (entry.product_id is not None and entry.product_id != product_id):
            continue
        if entry.expires_at is not None and entry.expires_at <= at:
            continue
        score = _score_entry(normalized_query, query_bigrams, entry)
        if score:
            matches.append((score, entry))

    matches.sort(key=lambda match: (match[1].product_id is None, -match[0], match[1].knowledge_id))
    return [entry for _, entry in matches[:limit]]
