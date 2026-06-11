import re
from pathlib import Path

from mempalace.codex_repository import CodexDrawer
from mempalace.codex_search import CodexFilters, search_sessions


SCENARIO_DOC = Path(__file__).resolve().parents[1] / "docs" / "mempalace-real-life-qa-scenarios.md"


class GoldenRepository:
    def __init__(self, drawers):
        self.drawers = drawers

    def search_drawers(self, query: str, max_candidates: int):
        return self.drawers[:max_candidates] if max_candidates > 0 else []

    def all_metadata(self):
        return [drawer.metadata for drawer in self.drawers]


def load_p0_golden_queries():
    text = SCENARIO_DOC.read_text(encoding="utf-8")
    section = text.split("## Suggested P0 Golden Queries", 1)[1].split("##", 1)[0]
    queries = []
    current = None
    for line in section.splitlines():
        query_match = re.match(r"\d+\.\s+`(.+)`", line.strip())
        if query_match:
            current = {"query": query_match.group(1), "expected": ""}
            queries.append(current)
            continue
        expected_match = re.match(r"-\s+Expected:\s+(.+)", line.strip())
        if expected_match and current is not None:
            current["expected"] = expected_match.group(1)
    return queries


def make_golden_repository(golden_queries):
    drawers = []
    for index, item in enumerate(golden_queries, start=1):
        session_id = f"golden-{index:02d}"
        text = (
            f"Golden Codex session evidence. Query shape: {item['query']}. "
            f"Expected evidence: {item['expected']}. "
            f"Source paths, services, artifacts, and commands are preserved verbatim."
        )
        metadata = {
            "chroma:document": text,
            "ingest_mode": "codex-session",
            "wing": "codex",
            "room": "session-history",
            "source": "golden",
            "source_file": f"/tmp/mempalace-golden/session-{index:02d}.jsonl",
            "session_id": session_id,
            "title": item["expected"],
            "cwd": f"/work/golden/{index:02d}",
            "created_at": f"2026-06-03T00:{index:02d}:00Z",
            "updated_at": f"2026-06-03T00:{index:02d}:30Z",
            "role": "assistant",
            "message_ordinal": 1,
            "chunk_index": 0,
            "drawer_id": f"golden_drawer_{index:02d}",
            "archived": 0,
        }
        drawers.append(CodexDrawer(row_id=index, metadata=metadata, text=text))

    noise_metadata = {
        "chroma:document": "Generic Codex session memory with common words but no golden artifact.",
        "ingest_mode": "codex-session",
        "wing": "codex",
        "room": "session-history",
        "source": "golden",
        "source_file": "/tmp/mempalace-golden/noise.jsonl",
        "session_id": "golden-noise",
        "title": "Generic noise",
        "cwd": "/work/golden/noise",
        "created_at": "2026-06-03T01:00:00Z",
        "updated_at": "2026-06-03T01:00:30Z",
        "role": "assistant",
        "message_ordinal": 1,
        "chunk_index": 0,
        "drawer_id": "golden_noise",
        "archived": 0,
    }
    drawers.append(CodexDrawer(row_id=len(drawers) + 1, metadata=noise_metadata, text=noise_metadata["chroma:document"]))
    return GoldenRepository(drawers)


def test_real_life_p0_golden_queries_have_expected_recall_at_5_and_mrr():
    golden_queries = load_p0_golden_queries()
    assert len(golden_queries) >= 10
    assert all(item["query"] and item["expected"] for item in golden_queries)
    repository = make_golden_repository(golden_queries)

    ranks = []
    for index, item in enumerate(golden_queries, start=1):
        expected_session = f"golden-{index:02d}"
        result = search_sessions(
            item["query"],
            "/unused-palace",
            CodexFilters(archived="any", source="golden", limit=5),
            repository=repository,
        )
        result_ids = [row["session_id"] for row in result["results"]]
        assert expected_session in result_ids[:5], item["query"]
        ranks.append(result_ids.index(expected_session) + 1)

    recall_at_5 = sum(1 for rank in ranks if rank <= 5) / len(ranks)
    mrr = sum(1 / rank for rank in ranks) / len(ranks)
    assert recall_at_5 == 1.0
    assert mrr >= 0.95
