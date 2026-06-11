import json
import sqlite3
from pathlib import Path

from mempalace.codex_miner import (
    codex_miner_state_path,
    discover_session_files,
    mine_codex,
    parse_session_file,
    stable_record_hash,
    upsert_changed_records,
)


ACTIVE_ID = "11111111-1111-4111-8111-111111111111"
ARCHIVED_ID = "22222222-2222-4222-8222-222222222222"


class FakeCollection:
    def __init__(self):
        self.docs = {}
        self.metas = {}
        self.get_calls = 0
        self.upsert_calls = 0
        self.update_calls = 0
        self.deleted_ids = []

    def get(self, ids=None, where=None, limit=None, offset=0, include=None):
        self.get_calls += 1
        if ids is not None:
            result_ids = [drawer_id for drawer_id in ids if drawer_id in self.docs]
        else:
            result_ids = list(self.docs)
            if where:
                result_ids = [
                    drawer_id
                    for drawer_id in result_ids
                    if all(self.metas.get(drawer_id, {}).get(key) == value for key, value in where.items())
                ]
            if offset:
                result_ids = result_ids[offset:]
            if limit is not None:
                result_ids = result_ids[:limit]
        result = {"ids": result_ids}
        if include and "metadatas" in include:
            result["metadatas"] = [self.metas.get(drawer_id, {}) for drawer_id in result_ids]
        return result

    def upsert(self, ids, documents, metadatas):
        self.upsert_calls += 1
        for drawer_id, document, metadata in zip(ids, documents, metadatas):
            self.docs[drawer_id] = document
            self.metas[drawer_id] = metadata

    def update(self, ids, metadatas=None, documents=None):
        self.update_calls += 1
        for index, drawer_id in enumerate(ids):
            if documents is not None:
                self.docs[drawer_id] = documents[index]
            if metadatas is not None:
                self.metas[drawer_id] = metadatas[index]

    def delete(self, ids=None, where=None):
        if ids is None:
            ids = [
                drawer_id
                for drawer_id in self.docs
                if where and all(self.metas.get(drawer_id, {}).get(key) == value for key, value in where.items())
            ]
        for drawer_id in list(ids):
            self.deleted_ids.append(drawer_id)
            self.docs.pop(drawer_id, None)
            self.metas.pop(drawer_id, None)


def write_jsonl(path: Path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def session_events(session_id, cwd, user_text, assistant_text, archived=False, extra=None):
    stamp = "2026-05-26T01:02:03Z" if not archived else "2026-05-25T01:02:03Z"
    events = [
        {
            "timestamp": stamp,
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "timestamp": stamp,
                "cwd": cwd,
                "model_provider": "openai",
                "cli_version": "test-cli",
                "thread_source": "user",
            },
        },
        {
            "timestamp": stamp,
            "type": "turn_context",
            "payload": {"cwd": cwd, "model": "gpt-test", "effort": "medium"},
        },
        {
            "timestamp": stamp,
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": user_text}],
            },
        },
        {
            "timestamp": "2026-05-26T01:03:03Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": assistant_text}],
            },
        },
        {
            "timestamp": "2026-05-26T01:04:03Z",
            "type": "response_item",
            "payload": {"type": "function_call", "name": "shell", "arguments": "echo hidden"},
        },
    ]
    if extra:
        events.extend(extra)
    return events


def make_codex_home(base: Path):
    home = base / "codex-home"
    active_path = home / "sessions" / "2026" / "05" / "26" / f"rollout-2026-05-26T01-02-03-{ACTIVE_ID}.jsonl"
    archived_path = home / "archived_sessions" / f"rollout-2026-05-25T01-02-03-{ARCHIVED_ID}.jsonl"
    write_jsonl(
        active_path,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "Please build semantic recall for Codex session search.",
            "The implementation should combine exact readback with MemPalace memory.",
        ),
    )
    write_jsonl(
        archived_path,
        session_events(
            ARCHIVED_ID,
            "/work/project-beta",
            "Archive-only question about diagnostics.",
            "Doctor output should report parser warnings and coverage.",
            archived=True,
        ),
    )
    (home / "session_index.jsonl").write_text(
        json.dumps({"id": ACTIVE_ID, "thread_name": "Index Thread Name", "updated_at": "2026-05-26T02:00:00Z"})
        + "\n",
        encoding="utf-8",
    )
    state = sqlite3.connect(home / "state_5.sqlite")
    state.execute(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY,
            rollout_path TEXT NOT NULL,
            created_at_ms INTEGER,
            updated_at_ms INTEGER,
            source TEXT NOT NULL,
            model_provider TEXT NOT NULL,
            cwd TEXT NOT NULL,
            title TEXT NOT NULL,
            tokens_used INTEGER NOT NULL DEFAULT 0,
            archived INTEGER NOT NULL DEFAULT 0,
            git_sha TEXT,
            git_branch TEXT,
            cli_version TEXT NOT NULL DEFAULT '',
            first_user_message TEXT NOT NULL DEFAULT '',
            model TEXT,
            reasoning_effort TEXT,
            thread_source TEXT,
            preview TEXT NOT NULL DEFAULT ''
        )
        """
    )
    state.execute(
        """
        INSERT INTO threads(
            id, rollout_path, created_at_ms, updated_at_ms, source, model_provider, cwd, title,
            tokens_used, archived, git_sha, git_branch, cli_version, first_user_message,
            model, reasoning_effort, thread_source, preview
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ACTIVE_ID,
            str(active_path),
            1770000000000,
            1770000100000,
            "vscode",
            "openai",
            "/state/project-alpha",
            "State Title Wins",
            123,
            0,
            "abc123",
            "main",
            "state-cli",
            "State first user message",
            "gpt-state",
            "high",
            "user",
            "State preview",
        ),
    )
    state.commit()
    state.close()
    return home, active_path, archived_path


def test_codex_discovery_and_parser(tmp_path):
    home, active_path, archived_path = make_codex_home(tmp_path)
    discovered = discover_session_files(home, archived="any")
    assert discovered == [(archived_path, True), (active_path, False)]

    parsed = parse_session_file(active_path, archived=False)
    assert parsed.session_id == ACTIVE_ID
    assert parsed.cwd == "/work/project-alpha"
    assert [message.role for message in parsed.messages] == ["user", "assistant", "tool"]
    assert [message.role for message in parsed.messages if message.is_indexed] == ["user", "assistant"]


def test_codex_parser_falls_back_to_event_msg_transcripts(tmp_path):
    home = tmp_path / "codex-home"
    event_path = home / "sessions" / "2026" / "05" / "26" / f"rollout-2026-05-26T01-02-03-{ACTIVE_ID}.jsonl"
    write_jsonl(
        event_path,
        [
            {
                "timestamp": "2026-05-26T01:02:03Z",
                "type": "session_meta",
                "payload": {"id": ACTIVE_ID, "timestamp": "2026-05-26T01:02:03Z", "cwd": "/work/project-alpha"},
            },
            {
                "timestamp": "2026-05-26T01:02:30Z",
                "type": "response_item",
                "payload": {"type": "message", "role": "system", "content": [{"type": "input_text", "text": "skip"}]},
            },
            {
                "timestamp": "2026-05-26T01:03:03Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "Please find the older transfer session."},
            },
            {
                "timestamp": "2026-05-26T01:04:03Z",
                "type": "event_msg",
                "payload": {"type": "agent_message", "message": "The transfer used rsync and resumable checks."},
            },
        ],
    )

    parsed = parse_session_file(event_path, archived=False)

    assert [message.role for message in parsed.messages] == ["user", "assistant"]
    assert [message.text for message in parsed.messages] == [
        "Please find the older transfer session.",
        "The transfer used rsync and resumable checks.",
    ]
    assert parsed.first_user_message == "Please find the older transfer session."


def test_mine_codex_uses_mempalace_incremental_upserts(tmp_path, monkeypatch):
    home, active_path, _ = make_codex_home(tmp_path)
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    first = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert first["files_processed"] == 1
    assert first["drawers_upserted"] == 2
    assert first["drawers_added"] == 2
    assert all(meta["ingest_mode"] == "codex-session" for meta in drawers.metas.values())
    assert all(meta["resume_command"] == f"codex resume {ACTIVE_ID}" for meta in drawers.metas.values())
    assert all(meta["first_user_message"] == "State first user message" for meta in drawers.metas.values())
    assert all(meta["tokens_used"] == 123 for meta in drawers.metas.values())
    stale_id = "codex_stale_short_message"
    drawers.docs[stale_id] = "old bridge drawer"
    drawers.metas[stale_id] = {
        "source_file": str(active_path),
        "platform_source": "codex",
        "agent": "codex-search-skill",
    }
    drawers.get_calls = 0

    second = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert second["files_skipped"] == 1
    assert second["drawers_upserted"] == 0
    assert drawers.get_calls == 0

    extra = [
        {
            "timestamp": "2026-05-26T01:05:03Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "A new answer arrives later with enough detail to become a MemPalace drawer."}],
            },
        }
    ]
    write_jsonl(
        active_path,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "Please build semantic recall for Codex session search.",
            "The implementation should combine exact readback with MemPalace memory.",
            extra=extra,
        ),
    )
    changed = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert changed["files_processed"] == 1
    assert changed["drawers_added"] == 1
    assert changed["drawers_skipped_unchanged"] == 2
    assert stale_id in drawers.deleted_ids


def test_mine_codex_reprocesses_state_metadata_changes(tmp_path, monkeypatch):
    home, _, _ = make_codex_home(tmp_path)
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    first = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert first["files_processed"] == 1

    state = sqlite3.connect(home / "state_5.sqlite")
    state.execute("UPDATE threads SET title = ? WHERE id = ?", ("Renamed State Title", ACTIVE_ID))
    state.commit()
    state.close()

    changed = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert changed["files_processed"] == 1
    assert changed["drawers_upserted"] == 2
    assert all(meta["title"] == "Renamed State Title" for meta in drawers.metas.values())

    drawers.get_calls = 0
    skipped = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert skipped["files_skipped"] == 1
    assert skipped["drawers_upserted"] == 0
    assert drawers.get_calls == 0


def test_mine_codex_treats_state_db_read_error_as_transient(tmp_path, monkeypatch):
    home, _, _ = make_codex_home(tmp_path)
    palace = tmp_path / "palace"
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    first = mine_codex(
        codex_home=str(home),
        palace_path=str(palace),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert first["files_processed"] == 1
    assert all(meta["title"] == "State Title Wins" for meta in drawers.metas.values())

    monkeypatch.setattr(
        "mempalace.codex_miner.load_state_threads",
        lambda _root: ({}, str(home / "state_5.sqlite"), "database is locked"),
    )
    drawers.get_calls = 0
    second = mine_codex(
        codex_home=str(home),
        palace_path=str(palace),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert second["files_skipped"] == 1
    assert second["drawers_upserted"] == 0
    assert second["warnings"] == ["database is locked"]
    assert drawers.get_calls == 0
    assert all(meta["title"] == "State Title Wins" for meta in drawers.metas.values())


def test_mine_codex_defers_changed_file_when_state_db_locked(tmp_path, monkeypatch):
    home, active_path, _ = make_codex_home(tmp_path)
    palace = tmp_path / "palace"
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    first = mine_codex(
        codex_home=str(home),
        palace_path=str(palace),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert first["files_processed"] == 1
    original_docs = dict(drawers.docs)
    original_metas = {drawer_id: dict(meta) for drawer_id, meta in drawers.metas.items()}

    write_jsonl(
        active_path,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "Please build semantic recall for Codex session search.",
            "The implementation should combine exact readback with MemPalace memory.",
            extra=[
                {
                    "timestamp": "2026-05-26T01:05:03Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "New locked-state content should wait."}],
                    },
                }
            ],
        ),
    )
    monkeypatch.setattr(
        "mempalace.codex_miner.load_state_threads",
        lambda _root: ({}, str(home / "state_5.sqlite"), "database is locked"),
    )
    drawers.get_calls = 0
    second = mine_codex(
        codex_home=str(home),
        palace_path=str(palace),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert second["files_processed"] == 0
    assert second["files_skipped"] == 1
    assert second["drawers_upserted"] == 0
    assert second["warnings"] == ["database is locked"]
    assert drawers.get_calls == 0
    assert drawers.docs == original_docs
    assert drawers.metas == original_metas


def test_mine_codex_defers_initial_index_when_state_db_locked(tmp_path, monkeypatch):
    home, _, _ = make_codex_home(tmp_path)
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)
    monkeypatch.setattr(
        "mempalace.codex_miner.load_state_threads",
        lambda _root: ({}, str(home / "state_5.sqlite"), "database is locked"),
    )

    result = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert result["files_processed"] == 0
    assert result["files_skipped"] == 1
    assert result["drawers_upserted"] == 0
    assert result["warnings"] == ["database is locked"]
    assert drawers.get_calls == 0
    assert drawers.docs == {}


def test_mine_codex_remembers_files_with_no_indexed_messages(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    empty_session = home / "sessions" / "2026" / "05" / "26" / f"rollout-2026-05-26T01-02-03-{ACTIVE_ID}.jsonl"
    write_jsonl(
        empty_session,
        [
            {
                "timestamp": "2026-05-26T01:02:03Z",
                "type": "session_meta",
                "payload": {
                    "id": ACTIVE_ID,
                    "timestamp": "2026-05-26T01:02:03Z",
                    "cwd": "/work/project-alpha",
                },
            },
            {
                "timestamp": "2026-05-26T01:03:03Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "<environment_context>ignored</environment_context>"}],
                },
            },
        ],
    )
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    first = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    second = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert first["files_processed"] == 1
    assert first["drawers_upserted"] == 0
    assert second["files_processed"] == 0
    assert second["files_skipped"] == 1


def test_mine_codex_indexes_short_meaningful_turns(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    short_session = home / "sessions" / "2026" / "05" / "26" / f"rollout-2026-05-26T01-02-03-{ACTIVE_ID}.jsonl"
    write_jsonl(
        short_session,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "say: hellooo",
            "hellooo",
        ),
    )
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    result = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert result["drawers_upserted"] == 2
    assert any("say: hellooo" in doc for doc in drawers.docs.values())
    assert any("hellooo" in doc for doc in drawers.docs.values())


def test_mine_codex_reprocesses_stale_zero_record_state_after_schema_change(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    palace = tmp_path / "palace"
    short_session = home / "sessions" / "2026" / "05" / "26" / f"rollout-2026-05-26T01-02-03-{ACTIVE_ID}.jsonl"
    write_jsonl(
        short_session,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "say: hellooo",
            "hellooo",
        ),
    )
    stat = short_session.stat()
    state_path = codex_miner_state_path(str(palace), home, "local", "codex", "session-history")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "files": {
                    str(short_session): {
                        "source_mtime": stat.st_mtime,
                        "source_size": stat.st_size,
                        "session_id": ACTIVE_ID,
                        "record_count": 0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    drawers = FakeCollection()
    drawers.docs["legacy"] = "legacy skipped marker"
    drawers.metas["legacy"] = {
        "ingest_mode": "codex-session",
        "source_file": str(short_session),
        "source_mtime": stat.st_mtime,
    }
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    result = mine_codex(
        codex_home=str(home),
        palace_path=str(palace),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert result["files_processed"] == 1
    assert result["drawers_upserted"] == 2
    assert "legacy" in drawers.deleted_ids


def test_mine_codex_mtime_fallback_is_scoped(tmp_path, monkeypatch):
    home, active_path, _ = make_codex_home(tmp_path)
    stat = active_path.stat()
    drawers = FakeCollection()
    drawers.docs["other-scope"] = "already mined in another source"
    drawers.metas["other-scope"] = {
        "ingest_mode": "codex-session",
        "source": "remote",
        "wing": "codex",
        "room": "session-history",
        "source_file": str(active_path),
        "source_mtime": stat.st_mtime,
    }
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    result = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        source_name="local",
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert result["files_processed"] == 1
    assert result["drawers_upserted"] == 2
    assert "other-scope" in drawers.docs


def test_codex_upsert_refreshes_same_content_when_source_file_changes():
    collection = FakeCollection()
    drawer_id = "codex_same_content"
    document = "same content"
    metadata = {"input_hash": "same-hash", "source_file": "/new/session.jsonl"}
    collection.docs[drawer_id] = document
    collection.metas[drawer_id] = {"input_hash": "same-hash", "source_file": "/old/session.jsonl"}

    upserted, added, skipped = upsert_changed_records(collection, [(drawer_id, document, metadata)])

    assert (upserted, added, skipped) == (1, 0, 0)
    assert collection.metas[drawer_id]["source_file"] == "/new/session.jsonl"
    assert collection.update_calls == 1
    assert collection.upsert_calls == 0


def test_codex_upsert_refreshes_metadata_only_changes():
    collection = FakeCollection()
    drawer_id = "codex_same_content"
    document = "same content"
    metadata = {
        "input_hash": "same-hash",
        "sync_hash": "new-sync",
        "source_file": "/same/session.jsonl",
        "title": "New title",
    }
    collection.docs[drawer_id] = document
    collection.metas[drawer_id] = {
        "input_hash": "same-hash",
        "sync_hash": "old-sync",
        "source_file": "/same/session.jsonl",
        "title": "Old title",
    }

    upserted, added, skipped = upsert_changed_records(collection, [(drawer_id, document, metadata)])

    assert (upserted, added, skipped) == (1, 0, 0)
    assert collection.metas[drawer_id]["title"] == "New title"
    assert collection.update_calls == 1
    assert collection.upsert_calls == 0


def test_codex_upsert_refreshes_legacy_records_without_sync_hash():
    collection = FakeCollection()
    drawer_id = "codex_legacy"
    document = "same content"
    metadata = {
        "input_hash": "same-hash",
        "sync_hash": "new-sync",
        "source_file": "/same/session.jsonl",
        "title": "New title",
    }
    collection.docs[drawer_id] = document
    collection.metas[drawer_id] = {
        "input_hash": "same-hash",
        "source_file": "/same/session.jsonl",
        "title": "Old title",
    }

    upserted, added, skipped = upsert_changed_records(collection, [(drawer_id, document, metadata)])

    assert (upserted, added, skipped) == (1, 0, 0)
    assert collection.metas[drawer_id]["sync_hash"] == "new-sync"
    assert collection.update_calls == 1
    assert collection.upsert_calls == 0


def test_codex_sync_hash_ignores_source_mtime_only_changes():
    document = "same content"
    metadata = {
        "source_file": "/same/session.jsonl",
        "source_mtime": 100.0,
        "title": "Same title",
    }
    changed = dict(metadata)
    changed["source_mtime"] = 200.0

    assert stable_record_hash(document, metadata) == stable_record_hash(document, changed)


def test_codex_sync_hash_ignores_session_updated_at_only_changes():
    document = "same content"
    metadata = {
        "source_file": "/same/session.jsonl",
        "updated_at": "2026-05-26T01:02:00Z",
        "title": "Same title",
    }
    changed = dict(metadata)
    changed["updated_at"] = "2026-05-26T01:05:00Z"

    assert stable_record_hash(document, metadata) == stable_record_hash(document, changed)


def test_mine_codex_deletes_stale_ids_after_source_path_changes(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    old_path = home / "sessions" / "2026" / "05" / "26" / f"rollout-old-{ACTIVE_ID}.jsonl"
    new_path = home / "sessions" / "2026" / "05" / "27" / f"rollout-new-{ACTIVE_ID}.jsonl"
    extra = [
        {
            "timestamp": "2026-05-26T01:05:03Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "A third answer exists only in the old path and contains enough detail to become a distinct MemPalace drawer during the first mining pass."}],
            },
        }
    ]
    write_jsonl(
        old_path,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "Please build semantic recall for Codex session search.",
            "The implementation should combine exact readback with MemPalace memory.",
            extra=extra,
        ),
    )
    drawers = FakeCollection()
    closets = FakeCollection()
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    first = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )
    assert first["drawers_upserted"] == 3
    assert any(meta["source_file"] == str(old_path) for meta in closets.metas.values())

    old_path.unlink()
    write_jsonl(
        new_path,
        session_events(
            ACTIVE_ID,
            "/work/project-alpha",
            "Please build semantic recall for Codex session search.",
            "The implementation should combine exact readback with MemPalace memory.",
        ),
    )
    second = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert second["drawers_deleted_stale"] == 1
    assert len(drawers.docs) == 2
    assert all(meta["source_file"] == str(new_path) for meta in drawers.metas.values())
    assert all(meta["source_file"] == str(new_path) for meta in closets.metas.values())


def test_mine_codex_closet_purge_is_scoped(tmp_path, monkeypatch):
    home, active_path, _ = make_codex_home(tmp_path)
    drawers = FakeCollection()
    closets = FakeCollection()
    closets.docs["other-closet"] = "other scope closet"
    closets.metas["other-closet"] = {
        "ingest_mode": "codex-session",
        "wing": "other-wing",
        "room": "session-history",
        "source": "local",
        "source_file": str(active_path),
    }
    monkeypatch.setattr("mempalace.codex_miner.get_collection", lambda palace_path: drawers)
    monkeypatch.setattr("mempalace.codex_miner.get_closets_collection", lambda palace_path: closets)

    result = mine_codex(
        codex_home=str(home),
        palace_path=str(tmp_path / "palace"),
        wing="codex",
        room="session-history",
        archived="exclude",
    )

    assert result["closets_written"] > 0
    assert "other-closet" in closets.docs
