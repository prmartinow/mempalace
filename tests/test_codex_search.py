import json
import sqlite3
from pathlib import Path

import pytest

from mempalace.codex_search import (
    CodexFilters,
    CodexSearchError,
    list_sessions,
    read_session,
    search_sessions,
    status,
)
from mempalace.codex_repository import CodexDrawer


SESSION_ID = "33333333-3333-4333-8333-333333333333"


class FakeCodexRepository:
    def __init__(self, drawers, search_drawers=None):
        self.drawers = drawers
        self.search_result = drawers if search_drawers is None else search_drawers
        self.search_calls = []
        self.all_metadata_calls = 0

    def search_drawers(self, query: str, max_candidates: int):
        self.search_calls.append((query, max_candidates))
        return self.search_result[:max_candidates] if max_candidates > 0 else []

    def all_metadata(self):
        self.all_metadata_calls += 1
        return [drawer.metadata for drawer in self.drawers]


def write_session(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "timestamp": "2026-05-26T01:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": SESSION_ID,
                "timestamp": "2026-05-26T01:00:00Z",
                "cwd": "/work/project-alpha",
                "model_provider": "openai",
                "cli_version": "test-cli",
            },
        },
        {
            "timestamp": "2026-05-26T01:01:00Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Please add exact semantic recall."}],
            },
        },
        {
            "timestamp": "2026-05-26T01:02:00Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Semantic recall now has exact readback."}],
            },
        },
    ]
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def write_session_with_id(path: Path, session_id: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "timestamp": "2026-05-26T01:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "timestamp": "2026-05-26T01:00:00Z",
                "cwd": "/work/project-alpha",
                "model_provider": "openai",
            },
        },
        {
            "timestamp": "2026-05-26T01:01:00Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Please recover this fork."}],
            },
        },
    ]
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def make_palace(tmp_path: Path):
    palace = tmp_path / "palace"
    palace.mkdir()
    conn = sqlite3.connect(palace / "chroma.sqlite3")
    conn.executescript(
        """
        CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE segments (id TEXT PRIMARY KEY, collection TEXT NOT NULL);
        CREATE TABLE embeddings (
          id INTEGER PRIMARY KEY,
          segment_id TEXT NOT NULL,
          embedding_id TEXT NOT NULL,
          seq_id BLOB NOT NULL DEFAULT X'00',
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE embedding_metadata (
          id INTEGER NOT NULL,
          key TEXT NOT NULL,
          string_value TEXT,
          int_value INTEGER,
          float_value REAL,
          bool_value INTEGER,
          PRIMARY KEY (id, key)
        );
        CREATE VIRTUAL TABLE embedding_fulltext_search USING fts5(string_value);
        """
    )
    conn.execute("INSERT INTO collections(id, name) VALUES ('collection-1', 'mempalace_drawers')")
    conn.execute("INSERT INTO segments(id, collection) VALUES ('segment-1', 'collection-1')")
    return palace, conn


def insert_drawer(
    conn,
    row_id: int,
    session_path: Path,
    text: str,
    *,
    role="assistant",
    archived=0,
    session_id=SESSION_ID,
    created_at="2026-05-26T01:00:00Z",
    updated_at="2026-05-26T01:02:00Z",
):
    drawer_id = f"codex_test_{row_id}"
    conn.execute(
        "INSERT INTO embeddings(id, segment_id, embedding_id) VALUES (?, 'segment-1', ?)",
        (row_id, drawer_id),
    )
    conn.execute("INSERT INTO embedding_fulltext_search(rowid, string_value) VALUES (?, ?)", (row_id, text))
    metadata = {
        "chroma:document": text,
        "ingest_mode": "codex-session",
        "platform_source": "codex",
        "wing": "codex",
        "room": "session-history",
        "source": "local",
        "source_file": str(session_path),
        "session_id": session_id,
        "title": "Semantic Recall Session",
        "cwd": "/work/project-alpha",
        "created_at": created_at,
        "updated_at": updated_at,
        "role": role,
        "message_ordinal": row_id,
        "chunk_index": 0,
        "drawer_id": drawer_id,
        "archived": archived,
    }
    for key, value in metadata.items():
        if value is None:
            continue
        if isinstance(value, int):
            conn.execute("INSERT INTO embedding_metadata(id, key, int_value) VALUES (?, ?, ?)", (row_id, key, value))
        else:
            conn.execute("INSERT INTO embedding_metadata(id, key, string_value) VALUES (?, ?, ?)", (row_id, key, value))


def insert_project_drawer(conn, row_id: int, text: str):
    conn.execute(
        "INSERT INTO embeddings(id, segment_id, embedding_id) VALUES (?, 'segment-1', ?)",
        (row_id, f"project_test_{row_id}"),
    )
    conn.execute("INSERT INTO embedding_fulltext_search(rowid, string_value) VALUES (?, ?)", (row_id, text))
    conn.execute(
        "INSERT INTO embedding_metadata(id, key, string_value) VALUES (?, 'ingest_mode', 'project')",
        (row_id,),
    )


def test_codex_search_read_status_use_repository_interface(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    metadata = {
        "chroma:document": "Semantic repository boundary keeps exact readback working.",
        "ingest_mode": "codex-session",
        "wing": "codex",
        "room": "session-history",
        "source": "local",
        "source_file": str(session_path),
        "session_id": SESSION_ID,
        "title": "Repository Boundary Session",
        "cwd": "/work/project-alpha",
        "created_at": "2026-05-26T01:00:00Z",
        "updated_at": "2026-05-26T01:02:00Z",
        "role": "assistant",
        "message_ordinal": 2,
        "chunk_index": 0,
        "drawer_id": "repo_boundary_drawer",
        "archived": 0,
    }
    repo = FakeCodexRepository(
        [CodexDrawer(row_id=1, metadata=metadata, text=metadata["chroma:document"])]
    )

    searched = search_sessions(
        "semantic readback",
        "/unused-palace",
        CodexFilters(archived="any"),
        repository=repo,
    )
    listed = list_sessions("/unused-palace", CodexFilters(archived="any"), repository=repo)
    checked = status("/unused-palace", CodexFilters(archived="any"), repository=repo)
    read = read_session("/unused-palace", SESSION_ID, repository=repo)

    assert repo.search_calls == [("semantic readback", 50_000)]
    assert repo.all_metadata_calls == 3
    assert searched["results"][0]["session_id"] == SESSION_ID
    assert listed["sessions"][0]["title"] == "Repository Boundary Session"
    assert checked["sessions"] == 1
    assert read["session"]["session_id"] == SESSION_ID
    assert [message["role"] for message in read["messages"]] == ["user", "assistant"]


def test_codex_search_includes_supplemental_mempalace_search_hits(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    metadata = {
        "chroma:document": "Codex session memory\nsession_id: {sid}\n\nSemantic-only planning note.".format(
            sid=SESSION_ID
        ),
        "ingest_mode": "codex-session",
        "wing": "codex",
        "room": "session-history",
        "source": "local",
        "source_file": str(session_path),
        "session_id": SESSION_ID,
        "title": "Semantic Supplemental Session",
        "cwd": "/work/project-alpha",
        "created_at": "2026-05-26T01:00:00Z",
        "updated_at": "2026-05-26T01:02:00Z",
        "role": "assistant",
        "message_ordinal": 2,
        "chunk_index": 0,
        "drawer_id": "semantic_supplemental_drawer",
        "archived": 0,
    }
    repo = FakeCodexRepository(
        [CodexDrawer(row_id=1, metadata=metadata, text=metadata["chroma:document"])],
        search_drawers=[],
    )

    def fake_supplemental_search(query, palace_path, filters, limit, collection_name):
        return {
            "results": [
                {
                    "text": metadata["chroma:document"],
                    "source_file": session_path.name,
                    "similarity": 0.82,
                    "matched_via": "drawer+closet",
                }
            ]
        }

    result = search_sessions(
        "natural language planning request",
        "/unused-palace",
        CodexFilters(archived="any"),
        repository=repo,
        supplemental_search=fake_supplemental_search,
    )

    assert [item["session_id"] for item in result["results"]] == [SESSION_ID]
    assert result["results"][0]["score"] >= 0.82
    assert result["results"][0]["matches"][0]["matched_via"] == "drawer+closet"
    assert repo.search_calls == [("natural language planning request", 50_000)]
    assert repo.all_metadata_calls == 1


def test_codex_search_skips_supplemental_for_exact_uuid(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    metadata = {
        "chroma:document": "Exact UUID lookup should stay deterministic.",
        "ingest_mode": "codex-session",
        "wing": "codex",
        "room": "session-history",
        "source": "local",
        "source_file": str(session_path),
        "session_id": SESSION_ID,
        "title": "Exact UUID Session",
        "cwd": "/work/project-alpha",
        "created_at": "2026-05-26T01:00:00Z",
        "updated_at": "2026-05-26T01:02:00Z",
        "role": "assistant",
        "message_ordinal": 2,
        "chunk_index": 0,
        "drawer_id": "exact_uuid_drawer",
        "archived": 0,
    }
    repo = FakeCodexRepository([CodexDrawer(row_id=1, metadata=metadata, text=metadata["chroma:document"])])
    supplemental_calls = 0

    def supplemental_search(query, palace_path, filters, limit, collection_name):
        nonlocal supplemental_calls
        supplemental_calls += 1
        raise AssertionError("exact UUID lookups should not invoke semantic search")

    result = search_sessions(
        SESSION_ID,
        "/unused-palace",
        CodexFilters(archived="any"),
        repository=repo,
        supplemental_search=supplemental_search,
    )

    assert supplemental_calls == 0
    assert repo.search_calls == []
    assert result["results"][0]["session_id"] == SESSION_ID
    assert result["results"][0]["matches"][0]["matched_via"] == "filename"


def test_codex_search_and_list_use_mempalace_sqlite(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", role="assistant")
    insert_drawer(conn, 2, session_path, "Unrelated text", role="user")
    conn.commit()
    conn.close()

    result = search_sessions(
        "semantic readback",
        str(palace),
        CodexFilters(project="project-alpha", archived="exclude"),
        collection_name="mempalace_drawers",
    )
    assert result["results"][0]["session_id"] == SESSION_ID
    assert result["results"][0]["resume_command"] == f"codex resume {SESSION_ID}"
    assert result["results"][0]["matches"][0]["role"] == "assistant"

    listed = list_sessions(str(palace), CodexFilters(), collection_name="mempalace_drawers")
    assert listed["count"] == 1
    assert listed["sessions"][0]["title"] == "Semantic Recall Session"


def test_codex_search_prefers_literal_phrase_over_noisy_fts_hits(tmp_path):
    target_query = "Also include our current session to this history document"
    noise_session_id = "44444444-4444-4444-8444-444444444444"
    noise_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{noise_session_id}.jsonl"
    target_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session_with_id(noise_path, noise_session_id)
    write_session(target_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(
        conn,
        1,
        noise_path,
        "Also include our current planning notes and session history references.",
        role="user",
        session_id=noise_session_id,
    )
    insert_drawer(conn, 2, target_path, f"{target_query}.", role="user")
    conn.commit()
    conn.close()

    result = search_sessions(
        target_query,
        str(palace),
        CodexFilters(role="user", archived="any"),
        collection_name="mempalace_drawers",
        max_candidates=1,
    )

    assert [item["session_id"] for item in result["results"]] == [SESSION_ID]
    assert target_query in result["results"][0]["matches"][0]["snippet"]


def test_codex_search_fetches_fts_first_then_filters_codex_rows(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_project_drawer(conn, 1, "Semantic project notes are not Codex session evidence.")
    insert_drawer(conn, 2, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    result = search_sessions(
        "semantic",
        str(palace),
        CodexFilters(archived="any"),
        collection_name="mempalace_drawers",
        max_candidates=1,
    )

    assert [item["session_id"] for item in result["results"]] == [SESSION_ID]


def test_codex_search_does_not_lose_hits_behind_non_codex_fts_rows(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    for row_id in range(1, 21005):
        insert_project_drawer(conn, row_id, "Semantic project notes are not Codex session evidence.")
    insert_drawer(conn, 21005, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    result = search_sessions(
        "semantic",
        str(palace),
        CodexFilters(archived="any"),
        collection_name="mempalace_drawers",
        max_candidates=1,
    )

    assert [item["session_id"] for item in result["results"]] == [SESSION_ID]


def test_codex_search_zero_candidates_returns_no_results(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    result = search_sessions(
        "semantic",
        str(palace),
        CodexFilters(archived="any"),
        collection_name="mempalace_drawers",
        max_candidates=0,
    )

    assert result["results"] == []


def test_codex_search_finds_short_identifier_with_punctuation(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Chromium automation used CB.js for exact browser control.", role="assistant")
    insert_drawer(
        conn,
        2,
        session_path,
        "This unrelated Codex drawer mentions marketplace_probe.js only.",
        role="assistant",
        session_id="44444444-4444-4444-8444-444444444444",
    )
    conn.commit()
    conn.close()

    result = search_sessions(
        "CB.js",
        str(palace),
        CodexFilters(archived="any"),
        collection_name="mempalace_drawers",
    )

    assert [item["session_id"] for item in result["results"]] == [SESSION_ID]
    assert "CB.js" in result["results"][0]["matches"][0]["snippet"]


def test_codex_read_parses_raw_session_file(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    result = read_session(str(palace), SESSION_ID)
    assert result["session"]["session_id"] == SESSION_ID
    assert [message["role"] for message in result["messages"]] == ["user", "assistant"]
    assert "exact semantic recall" in result["messages"][0]["text"]


def test_codex_search_and_read_resolve_filename_uuid_when_session_meta_differs(tmp_path):
    filename_session_id = "55555555-5555-4555-8555-555555555555"
    embedded_session_id = "66666666-6666-4666-8666-666666666666"
    session_path = (
        tmp_path
        / ".codex"
        / "sessions"
        / "2026"
        / "05"
        / "26"
        / f"rollout-2026-05-26T01-00-00-{filename_session_id}.jsonl"
    )
    write_session_with_id(session_path, embedded_session_id)
    palace, conn = make_palace(tmp_path)
    insert_drawer(
        conn,
        1,
        session_path,
        "Forked rollout drawer indexed under the embedded session id.",
        role="assistant",
        session_id=embedded_session_id,
    )
    conn.commit()
    conn.close()

    searched = search_sessions(
        filename_session_id,
        str(palace),
        CodexFilters(archived="any"),
        collection_name="mempalace_drawers",
    )
    read = read_session(str(palace), filename_session_id)

    assert searched["results"][0]["session_id"] == filename_session_id
    assert searched["results"][0]["matches"][0]["matched_via"] == "filename"
    assert read["session"]["session_id"] == filename_session_id


def test_codex_read_non_positive_message_limit_is_unlimited(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    result = read_session(str(palace), SESSION_ID, limit_messages=-1)

    assert [message["role"] for message in result["messages"]] == ["user", "assistant"]


def test_codex_date_filters_exclude_undated_legacy_drawers(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(
        conn,
        1,
        session_path,
        "Semantic undated legacy drawer",
        session_id="undated-session",
        created_at=None,
        updated_at=None,
    )
    insert_drawer(
        conn,
        2,
        session_path,
        "Semantic dated drawer",
        session_id="dated-session",
        updated_at="2026-05-26T01:02:00Z",
    )
    conn.commit()
    conn.close()

    result = search_sessions(
        "semantic",
        str(palace),
        CodexFilters(since="2026-05-01", archived="any"),
        collection_name="mempalace_drawers",
    )

    assert [item["session_id"] for item in result["results"]] == ["dated-session"]


def test_codex_date_filters_reject_invalid_bounds(tmp_path):
    session_path = tmp_path / ".codex" / "sessions" / "2026" / "05" / "26" / f"rollout-{SESSION_ID}.jsonl"
    write_session(session_path)
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    with pytest.raises(CodexSearchError, match="invalid date bound"):
        list_sessions(str(palace), CodexFilters(since="not-a-date"), collection_name="mempalace_drawers")


def test_codex_status_reports_missing_files(tmp_path):
    session_path = tmp_path / "missing.jsonl"
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", role="assistant")
    conn.commit()
    conn.close()

    result = status(str(palace), CodexFilters(archived="any"), collection_name="mempalace_drawers")
    assert result["sessions"] == 1
    assert result["missing_source_files"] == 1


def test_codex_status_does_not_count_rows_without_session_id(tmp_path):
    session_path = tmp_path / "session.jsonl"
    palace, conn = make_palace(tmp_path)
    insert_drawer(conn, 1, session_path, "Semantic recall now has exact readback.", session_id=None)
    conn.commit()
    conn.close()

    result = status(str(palace), CodexFilters(archived="any"), collection_name="mempalace_drawers")

    assert result["drawers"] == 1
    assert result["sessions"] == 0
    assert "No Codex session drawers found in MemPalace" in result["warnings"]
