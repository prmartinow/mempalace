"""Mine OpenAI Codex session history into MemPalace.

This module ports the Codex-specific parts of the Codex Session Search skill:
session discovery, Codex JSONL parsing, and Codex provenance metadata. Storage,
chunking, embeddings, upsert skipping, and palace structure stay in MemPalace.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Callable, Optional, Sequence

from .config import MempalaceConfig
from .miner import (
    _build_drawer_metadata,
    _resolve_max_chunks_per_file,
    chunk_text,
)
from .palace import (
    NORMALIZE_VERSION,
    build_closet_lines,
    get_closets_collection,
    get_collection,
    mine_lock,
    mine_palace_lock,
    upsert_closet_lines,
)

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
MAX_TOOL_TEXT_CHARS = 20000
MAX_RAW_JSON_CHARS = 50000
DRAWER_UPSERT_BATCH_SIZE = 1000
CODEX_MINER_STATE_VERSION = 3


@dataclass
class CodexMessage:
    ordinal: int
    event_type: str
    role: str
    timestamp: Optional[str]
    text: str
    raw_json: str
    is_indexed: bool


@dataclass
class CodexSession:
    session_id: str
    file_path: str
    archived: bool
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    cwd: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    cli_version: Optional[str] = None
    thread_source: Optional[str] = None
    title: Optional[str] = None
    thread_name: Optional[str] = None
    first_user_message: Optional[str] = None
    preview: Optional[str] = None
    tokens_used: Optional[int] = None
    git_branch: Optional[str] = None
    git_sha: Optional[str] = None
    messages: list[CodexMessage] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)


@dataclass
class CodexSourceState:
    entry: Optional[dict[str, Any]]
    has_entry: bool
    session_id: str
    metadata_hash: str
    matches: bool


def expand_path(value: str | Path) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(value)))).resolve()


def utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def codex_miner_state_path(
    palace_path: str,
    codex_home: Path,
    source_name: str,
    wing: str,
    room: str,
) -> Path:
    palace = expand_path(palace_path)
    state_root = palace.parent / "state"
    key = sha256_text(
        "\0".join(
            [
                str(palace),
                str(expand_path(codex_home)),
                source_name,
                wing,
                room,
            ]
        )
    )[:24]
    return state_root / f"codex_miner_{key}.json"


def load_codex_miner_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": CODEX_MINER_STATE_VERSION, "files": {}}
    if not isinstance(data, dict):
        return {"version": CODEX_MINER_STATE_VERSION, "files": {}}
    files = data.get("files")
    if not isinstance(files, dict):
        data["files"] = {}
    data["version"] = CODEX_MINER_STATE_VERSION
    return data


def save_codex_miner_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def codex_external_metadata_hash(
    session_id: Optional[str],
    session_index: dict[str, Any],
    state_threads: dict[str, dict[str, Any]],
) -> str:
    if not session_id:
        return ""
    payload = {
        "session_index": session_index.get(session_id) or {},
        "state_thread": state_threads.get(session_id) or {},
    }
    if not payload["session_index"] and not payload["state_thread"]:
        return ""
    return sha256_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    )


def codex_state_entry_matches(
    entry: dict[str, Any],
    source_mtime: float,
    source_size: int,
    metadata_hash: str = "",
) -> bool:
    if entry.get("record_version") != CODEX_MINER_STATE_VERSION:
        return False
    try:
        stored_mtime = float(entry.get("source_mtime"))
        stored_size = int(entry.get("source_size"))
    except (TypeError, ValueError):
        return False
    source_matches = stored_size == int(source_size) and abs(stored_mtime - float(source_mtime)) < 0.001
    if not source_matches:
        return False
    if "metadata_hash" in entry:
        return str(entry.get("metadata_hash") or "") == str(metadata_hash or "")
    return True


def update_codex_miner_state(
    state: dict[str, Any],
    source_file: str,
    source_mtime: float,
    source_size: int,
    session_id: Optional[str],
    record_count: int,
    metadata_hash: str = "",
) -> bool:
    files = state.setdefault("files", {})
    if not isinstance(files, dict):
        files = {}
        state["files"] = files
    entry = {
        "source_mtime": float(source_mtime),
        "source_size": int(source_size),
        "session_id": session_id or "",
        "record_count": int(record_count),
        "record_version": CODEX_MINER_STATE_VERSION,
        "metadata_hash": metadata_hash or "",
        "checked_at": utc_iso(),
    }
    if files.get(source_file) == entry:
        return False
    files[source_file] = entry
    return True


def parse_iso(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return epoch_to_iso(value)
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def epoch_to_iso(value: int | float) -> Optional[str]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    if number > 10_000_000_000_000:
        number = number / 1_000_000.0
    elif number > 10_000_000_000:
        number = number / 1000.0
    try:
        return datetime.fromtimestamp(number, timezone.utc).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        return None


def file_time_iso(path: Path, field: str) -> Optional[str]:
    stat = path.stat()
    value = stat.st_ctime if field == "ctime" else stat.st_mtime
    return epoch_to_iso(value)


def compact_text(text: Optional[str], limit: int = 240) -> Optional[str]:
    if not text:
        return None
    collapsed = re.sub(r"\s+", " ", text).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def truncate_storage_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 40].rstrip() + f"\n...[truncated {len(text) - limit + 40} chars]"


def meaningful_user_text(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if stripped.startswith("<environment_context>") or stripped.startswith("<goal_context>"):
        return False
    return True


def session_id_from_path(path: Path) -> str:
    match = UUID_RE.search(path.name)
    if match:
        return match.group(0)
    return path.stem


def text_from_content(content: Any) -> str:
    parts: list[str] = []

    def walk(value: Any) -> None:
        if value is None:
            return
        if isinstance(value, str):
            parts.append(value)
            return
        if isinstance(value, list):
            for item in value:
                walk(item)
            return
        if isinstance(value, dict):
            for key in ("text", "input_text", "output_text"):
                text = value.get(key)
                if isinstance(text, str):
                    parts.append(text)
                    return
            if isinstance(value.get("content"), (list, dict, str)):
                walk(value.get("content"))

    walk(content)
    return "\n".join(part.strip() for part in parts if part and part.strip()).strip()


def compact_raw_record(obj: dict[str, Any], payload: dict[str, Any], original_chars: Optional[int]) -> str:
    compact = {
        "timestamp": obj.get("timestamp"),
        "type": obj.get("type"),
        "payload_type": payload.get("type"),
        "payload_role": payload.get("role"),
        "payload_name": payload.get("name"),
        "truncated": True,
        "original_chars": original_chars,
    }
    return json.dumps(compact, ensure_ascii=False, sort_keys=True)


def raw_json_for_storage(obj: dict[str, Any]) -> str:
    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
    for key in ("output", "arguments", "input"):
        value = payload.get(key)
        if isinstance(value, str) and len(value) > MAX_RAW_JSON_CHARS:
            return compact_raw_record(obj, payload, len(value))
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    if len(raw) <= MAX_RAW_JSON_CHARS:
        return raw
    return compact_raw_record(obj, payload, len(raw))


def compact_tool_text(payload: dict[str, Any]) -> str:
    if "name" in payload and "arguments" in payload:
        return truncate_storage_text(f"{payload.get('name')} {payload.get('arguments')}", MAX_TOOL_TEXT_CHARS)
    if "name" in payload and "input" in payload:
        return truncate_storage_text(f"{payload.get('name')} {payload.get('input')}", MAX_TOOL_TEXT_CHARS)
    if "output" in payload:
        output = payload.get("output")
        if isinstance(output, str):
            return truncate_storage_text(output, MAX_TOOL_TEXT_CHARS)
        return truncate_storage_text(json.dumps(output, ensure_ascii=False, sort_keys=True), MAX_TOOL_TEXT_CHARS)
    return truncate_storage_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), MAX_TOOL_TEXT_CHARS)


def discover_session_files(root: Path, archived: str = "any") -> list[tuple[Path, bool]]:
    files: list[tuple[Path, bool]] = []
    sessions_dir = root / "sessions"
    if archived in {"any", "exclude"} and sessions_dir.exists():
        files.extend((path, False) for path in sessions_dir.glob("*/*/*/*.jsonl") if path.is_file())
    archived_dir = root / "archived_sessions"
    if archived in {"any", "only"} and archived_dir.exists():
        files.extend((path, True) for path in archived_dir.glob("*.jsonl") if path.is_file())
    return sorted(files, key=lambda item: str(item[0]))


def discover_state_db(root: Path) -> Optional[Path]:
    candidates: list[Path] = []
    env_sqlite_home = os.environ.get("CODEX_SQLITE_HOME")
    if env_sqlite_home:
        env_path = expand_path(env_sqlite_home)
        if env_path.is_dir():
            candidates.extend(env_path.glob("state_*.sqlite"))
        elif env_path.name.startswith("state_") and env_path.suffix == ".sqlite":
            candidates.append(env_path)
    config = root / "config.toml"
    if config.exists():
        try:
            for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith("sqlite_home") and "=" in stripped:
                    value = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    sqlite_home = expand_path(value)
                    if sqlite_home.is_dir():
                        candidates.extend(sqlite_home.glob("state_*.sqlite"))
        except OSError:
            pass
    candidates.extend(root.glob("state_*.sqlite"))
    candidates.extend((root / "sqlite").glob("state_*.sqlite"))
    existing = [path for path in candidates if path.exists()]
    if not existing:
        return None
    return max(existing, key=lambda path: path.stat().st_mtime_ns)


def load_session_index(root: Path) -> dict[str, dict[str, Any]]:
    path = root / "session_index.jsonl"
    data: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return data
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                sid = item.get("id") or item.get("session_id")
                if sid:
                    data[str(sid)] = item
    except OSError:
        return data
    return data


def sqlite_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def load_state_threads(root: Path) -> tuple[dict[str, dict[str, Any]], Optional[str], Optional[str]]:
    db = discover_state_db(root)
    if not db:
        return {}, None, None
    try:
        state = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        state.execute("PRAGMA query_only = ON")
        state.execute("PRAGMA busy_timeout = 5000")
        state.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        return {}, str(db), str(exc)
    try:
        columns = sqlite_columns(state, "threads")
        wanted = [
            "id",
            "rollout_path",
            "created_at",
            "updated_at",
            "created_at_ms",
            "updated_at_ms",
            "source",
            "model_provider",
            "cwd",
            "title",
            "tokens_used",
            "archived",
            "archived_at",
            "git_sha",
            "git_branch",
            "cli_version",
            "first_user_message",
            "model",
            "reasoning_effort",
            "thread_source",
            "preview",
        ]
        select_cols = [col for col in wanted if col in columns]
        if not select_cols:
            return {}, str(db), "threads table missing expected columns"
        rows = state.execute(f"SELECT {', '.join(select_cols)} FROM threads").fetchall()
        return {str(row["id"]): dict(row) for row in rows if row["id"]}, str(db), None
    except sqlite3.Error as exc:
        return {}, str(db), str(exc)
    finally:
        state.close()


def state_db_error_is_transient(error: Optional[str]) -> bool:
    if not error:
        return False
    lowered = error.lower()
    return "locked" in lowered or "busy" in lowered


def parse_session_file(path: Path, archived: bool) -> CodexSession:
    session_id = session_id_from_path(path)
    filename_has_session_id = bool(UUID_RE.search(path.name))
    parsed = CodexSession(session_id=session_id, file_path=str(path), archived=archived)
    event_fallback_messages: list[CodexMessage] = []
    response_message_seen = False
    updated_at: Optional[str] = None
    ordinal = 0
    raw_first_timestamp: Optional[str] = None

    def process_raw_line(line_number: int, raw_line: str, is_final: bool) -> None:
        nonlocal ordinal, raw_first_timestamp, response_message_seen, updated_at
        has_newline = raw_line.endswith("\n")
        line = raw_line.rstrip("\n")
        if not line:
            return
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            if is_final and not has_newline:
                parsed.parse_warnings.append(f"{path}:{line_number}: skipped truncated final JSON line: {exc}")
                return
            raise ValueError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        event_type = str(obj.get("type") or "")
        timestamp = parse_iso(obj.get("timestamp"))
        if timestamp:
            raw_first_timestamp = raw_first_timestamp or timestamp
            updated_at = timestamp
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}

        if event_type == "session_meta":
            sid = payload.get("id")
            if sid and not filename_has_session_id:
                parsed.session_id = str(sid)
            parsed.created_at = parse_iso(payload.get("timestamp")) or parsed.created_at
            parsed.cwd = payload.get("cwd") or parsed.cwd
            parsed.provider = payload.get("model_provider") or parsed.provider
            parsed.cli_version = payload.get("cli_version") or parsed.cli_version
            parsed.thread_source = payload.get("thread_source") or parsed.thread_source
            return

        if event_type == "turn_context":
            parsed.cwd = payload.get("cwd") or parsed.cwd
            parsed.model = payload.get("model") or parsed.model
            parsed.reasoning_effort = payload.get("effort") or payload.get("model_reasoning_effort") or parsed.reasoning_effort
            return

        role = "event"
        text = ""
        is_indexed = False
        response_type = payload.get("type")
        if event_type == "response_item" and response_type == "message":
            role = str(payload.get("role") or "message")
            if role not in {"user", "assistant"}:
                return
            response_message_seen = True
            event_fallback_messages.clear()
            text = text_from_content(payload.get("content"))
            is_indexed = bool(text.strip()) and (role == "assistant" or meaningful_user_text(text))
        elif event_type == "response_item" and response_type in {
            "function_call",
            "function_call_output",
            "custom_tool_call",
            "custom_tool_call_output",
        }:
            role = "tool"
            text = compact_tool_text(payload)
        elif event_type == "event_msg" and payload.get("type") in {"user_message", "agent_message"}:
            if response_message_seen:
                return
            message = payload.get("message")
            if not isinstance(message, str):
                return
            fallback_role = "user" if payload.get("type") == "user_message" else "assistant"
            fallback_text = message.strip()
            if not fallback_text:
                return
            event_fallback_messages.append(
                CodexMessage(
                    ordinal=len(event_fallback_messages) + 1,
                    event_type=event_type,
                    role=fallback_role,
                    timestamp=timestamp,
                    text=fallback_text,
                    raw_json=raw_json_for_storage(obj),
                    is_indexed=fallback_role == "assistant" or meaningful_user_text(fallback_text),
                )
            )
            return
        else:
            return

        ordinal += 1
        parsed.messages.append(
            CodexMessage(
                ordinal=ordinal,
                event_type=event_type,
                role=role,
                timestamp=timestamp,
                text=text,
                raw_json=raw_json_for_storage(obj),
                is_indexed=is_indexed,
            )
        )
        if role == "user" and meaningful_user_text(text) and not parsed.first_user_message:
            parsed.first_user_message = compact_text(text, 500)

    with path.open("rb") as handle:
        previous_line_number: Optional[int] = None
        previous_raw_line: Optional[str] = None
        for line_number, raw_bytes in enumerate(handle, 1):
            raw_line = raw_bytes.decode("utf-8", errors="replace")
            if previous_raw_line is not None and previous_line_number is not None:
                process_raw_line(previous_line_number, previous_raw_line, False)
            previous_line_number = line_number
            previous_raw_line = raw_line
        if previous_raw_line is not None and previous_line_number is not None:
            process_raw_line(previous_line_number, previous_raw_line, True)

    if not response_message_seen and event_fallback_messages:
        parsed.messages = event_fallback_messages
    parsed.created_at = parsed.created_at or raw_first_timestamp or file_time_iso(path, "mtime")
    parsed.updated_at = updated_at or parsed.created_at
    if not parsed.first_user_message:
        for msg in parsed.messages:
            if msg.role == "user" and meaningful_user_text(msg.text):
                parsed.first_user_message = compact_text(msg.text, 500)
                break
    if not parsed.title and parsed.first_user_message:
        parsed.title = compact_text(parsed.first_user_message, 80)
    return parsed


def merge_metadata(parsed: CodexSession, session_index: dict[str, Any], state_row: dict[str, Any]) -> CodexSession:
    index_item = session_index.get(parsed.session_id) or {}
    if index_item:
        parsed.thread_name = index_item.get("thread_name") or parsed.thread_name
        parsed.title = index_item.get("title") or parsed.title
        parsed.updated_at = parse_iso(index_item.get("updated_at")) or parsed.updated_at

    if state_row:
        parsed.title = state_row.get("title") or parsed.title
        parsed.thread_name = parsed.thread_name or state_row.get("title")
        parsed.cwd = state_row.get("cwd") or parsed.cwd
        parsed.provider = state_row.get("model_provider") or state_row.get("source") or parsed.provider
        parsed.model = state_row.get("model") or parsed.model
        parsed.reasoning_effort = state_row.get("reasoning_effort") or parsed.reasoning_effort
        parsed.cli_version = state_row.get("cli_version") or parsed.cli_version
        parsed.thread_source = state_row.get("thread_source") or parsed.thread_source
        parsed.first_user_message = state_row.get("first_user_message") or parsed.first_user_message
        parsed.preview = state_row.get("preview") or parsed.preview
        parsed.tokens_used = state_row.get("tokens_used") if state_row.get("tokens_used") is not None else parsed.tokens_used
        parsed.git_branch = state_row.get("git_branch") or parsed.git_branch
        parsed.git_sha = state_row.get("git_sha") or parsed.git_sha
        parsed.archived = bool(state_row.get("archived")) or parsed.archived
        parsed.created_at = parse_iso(state_row.get("created_at_ms")) or parse_iso(state_row.get("created_at")) or parsed.created_at
        parsed.updated_at = parse_iso(state_row.get("updated_at_ms")) or parse_iso(state_row.get("updated_at")) or parsed.updated_at

    if not parsed.title:
        parsed.title = parsed.thread_name or compact_text(parsed.first_user_message, 80) or parsed.session_id
    parsed.title = compact_text(parsed.title, 200)
    parsed.thread_name = compact_text(parsed.thread_name, 200)
    parsed.first_user_message = compact_text(parsed.first_user_message, 1000)
    parsed.preview = compact_text(parsed.preview, 1000)
    return parsed


def codex_drawer_id(source_name: str, session_id: str, message_ordinal: int, chunk_index: int) -> str:
    stable = "\0".join([source_name, session_id, str(message_ordinal), str(chunk_index)])
    return "codex_" + sha256_text(stable)[:48]


def codex_document(session: CodexSession, message: CodexMessage, chunk_text_value: str, source_name: str, chunk_index: int) -> str:
    title = session.title or session.thread_name or ""
    lines = [
        "Codex session memory",
        f"source: {source_name}",
        f"session_id: {session.session_id}",
        f"message_ordinal: {message.ordinal}",
        f"chunk_index: {chunk_index}",
        f"title: {title}",
        f"cwd: {session.cwd or ''}",
        f"role: {message.role}",
        f"resume_command: codex resume {session.session_id}",
        "",
        chunk_text_value,
    ]
    return "\n".join(lines).strip()


def add_metadata_value(metadata: dict[str, Any], key: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        metadata[key] = value
        return
    if isinstance(value, int):
        metadata[key] = value
        return
    text = str(value)
    if text:
        metadata[key] = text


def stable_record_hash(document: str, metadata: dict[str, Any]) -> str:
    stable_metadata = dict(metadata)
    stable_metadata.pop("filed_at", None)
    stable_metadata.pop("source_mtime", None)
    stable_metadata.pop("updated_at", None)
    stable_metadata.pop("codex_chunk_id", None)
    stable_metadata.pop("sync_hash", None)
    stable = {"document": document, "metadata": stable_metadata}
    return sha256_text(json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def session_records(
    session: CodexSession,
    source_name: str,
    wing: str,
    room: str,
    agent: str,
    source_mtime: Optional[float],
    chunk_size: int,
    chunk_overlap: int,
    min_chunk_size: int,
    max_chunks_per_file: Optional[int],
) -> list[tuple[str, str, dict[str, Any]]]:
    records: list[tuple[str, str, dict[str, Any]]] = []
    effective_cap = _resolve_max_chunks_per_file(max_chunks_per_file)
    for message in session.messages:
        if not message.is_indexed:
            continue
        chunks = chunk_text(
            message.text,
            session.file_path,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            min_chunk_size=min_chunk_size,
        )
        if effective_cap > 0 and len(records) + len(chunks) > effective_cap:
            raise ValueError(
                f"{session.file_path} produced more than {effective_cap} Codex chunks; "
                "raise --max-chunks-per-file or set it to 0 to disable"
            )
        for chunk in chunks:
            chunk_index = int(chunk["chunk_index"])
            drawer_id = codex_drawer_id(source_name, session.session_id, int(message.ordinal), chunk_index)
            document = codex_document(session, message, chunk["content"], source_name, chunk_index)
            metadata = _build_drawer_metadata(
                wing,
                room,
                session.file_path,
                chunk_index,
                agent,
                chunk["content"],
                source_mtime,
                line_start=chunk.get("line_start"),
                line_end=chunk.get("line_end"),
                content_date=(message.timestamp or session.updated_at or session.created_at or "").split("T", 1)[0] or None,
            )
            metadata.update(
                {
                    "ingest_mode": "codex-session",
                    "platform_source": "codex",
                    "source": source_name,
                    "source_file": session.file_path,
                    "session_id": session.session_id,
                    "message_ordinal": int(message.ordinal),
                    "role": message.role,
                    "archived": bool(session.archived),
                    "resume_command": f"codex resume {session.session_id}",
                    "drawer_id": drawer_id,
                    "normalize_version": NORMALIZE_VERSION,
                }
            )
            for key, value in (
                ("title", session.title),
                ("thread_name", session.thread_name),
                ("cwd", session.cwd),
                ("created_at", session.created_at),
                ("updated_at", session.updated_at),
                ("message_timestamp", message.timestamp),
                ("provider", session.provider),
                ("model", session.model),
                ("reasoning_effort", session.reasoning_effort),
                ("cli_version", session.cli_version),
                ("thread_source", session.thread_source),
                ("first_user_message", session.first_user_message),
                ("preview", session.preview),
                ("tokens_used", session.tokens_used),
                ("git_branch", session.git_branch),
                ("git_sha", session.git_sha),
            ):
                add_metadata_value(metadata, key, value)
            metadata["input_hash"] = sha256_text(document)
            metadata["sync_hash"] = stable_record_hash(document, metadata)
            records.append((drawer_id, document, metadata))
    return records


def codex_mined_mtimes(collection, source_name: str, wing: str, room: str) -> dict[str, float]:
    mined: dict[str, float] = {}
    offset = 0
    while True:
        batch = collection.get(
            where={"ingest_mode": "codex-session"},
            limit=1000,
            offset=offset,
            include=["metadatas"],
        )
        ids = batch.get("ids") or []
        metas = batch.get("metadatas") or []
        for meta in metas:
            meta = meta or {}
            if not metadata_scope_matches(meta, source_name, wing, room):
                continue
            src = meta.get("source_file")
            mtime = meta.get("source_mtime")
            if src and mtime is not None:
                mined[src] = float(mtime)
        if not ids:
            break
        offset += len(ids)
    return mined


def existing_metadata_by_id(collection, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 1000):
        batch_ids = list(ids[start : start + 1000])
        result = collection.get(ids=batch_ids, include=["metadatas"])
        result_ids = result.get("ids") or []
        metas = result.get("metadatas") or []
        for index, drawer_id in enumerate(result_ids):
            out[drawer_id] = metas[index] if index < len(metas) and isinstance(metas[index], dict) else {}
    return out


def is_codex_session_metadata(meta: dict[str, Any]) -> bool:
    return (
        meta.get("ingest_mode") == "codex-session"
        or meta.get("platform_source") == "codex"
        or meta.get("agent") == "codex-search-skill"
        or meta.get("added_by") == "codex-search-skill"
    )


def codex_ids_for_source(collection, source_file: str, source_name: str, wing: str, room: str) -> set[str]:
    ids: set[str] = set()
    offset = 0
    while True:
        batch = collection.get(where={"source_file": source_file}, limit=1000, offset=offset, include=["metadatas"])
        batch_ids = batch.get("ids") or []
        metas = batch.get("metadatas") or []
        for drawer_id, meta in zip(batch_ids, metas):
            meta = meta or {}
            if is_codex_session_metadata(meta) and metadata_scope_matches(meta, source_name, wing, room):
                ids.add(drawer_id)
        if not batch_ids:
            break
        offset += len(batch_ids)
    return ids


def metadata_scope_matches(meta: dict[str, Any], source_name: str, wing: str, room: str) -> bool:
    for key, expected in (("source", source_name), ("wing", wing), ("room", room)):
        value = meta.get(key)
        if value and value != expected:
            return False
    return True


def codex_ids_for_session(collection, session_id: str, source_name: str, wing: str, room: str) -> set[str]:
    ids: set[str] = set()
    offset = 0
    while True:
        batch = collection.get(where={"session_id": session_id}, limit=1000, offset=offset, include=["metadatas"])
        batch_ids = batch.get("ids") or []
        metas = batch.get("metadatas") or []
        for drawer_id, meta in zip(batch_ids, metas):
            meta = meta or {}
            if is_codex_session_metadata(meta) and metadata_scope_matches(meta, source_name, wing, room):
                ids.add(drawer_id)
        if not batch_ids:
            break
        offset += len(batch_ids)
    return ids


def codex_source_files_for_session(collection, session_id: str, source_name: str, wing: str, room: str) -> set[str]:
    source_files: set[str] = set()
    offset = 0
    while True:
        batch = collection.get(where={"session_id": session_id}, limit=1000, offset=offset, include=["metadatas"])
        batch_ids = batch.get("ids") or []
        metas = batch.get("metadatas") or []
        for meta in metas:
            meta = meta or {}
            source_file = meta.get("source_file")
            if (
                source_file
                and is_codex_session_metadata(meta)
                and metadata_scope_matches(meta, source_name, wing, room)
            ):
                source_files.add(str(source_file))
        if not batch_ids:
            break
        offset += len(batch_ids)
    return source_files


def codex_closet_ids_for_source(closets_col, source_file: str, source_name: str, wing: str, room: str) -> set[str]:
    ids: set[str] = set()
    offset = 0
    while True:
        batch = closets_col.get(where={"source_file": source_file}, limit=1000, offset=offset, include=["metadatas"])
        batch_ids = batch.get("ids") or []
        metas = batch.get("metadatas") or []
        for closet_id, meta in zip(batch_ids, metas):
            meta = meta or {}
            if is_codex_session_metadata(meta) and metadata_scope_matches(meta, source_name, wing, room):
                ids.add(closet_id)
        if not batch_ids:
            break
        offset += len(batch_ids)
    return ids


def purge_codex_file_closets(closets_col, source_file: str, source_name: str, wing: str, room: str) -> None:
    stale_ids = codex_closet_ids_for_source(closets_col, source_file, source_name, wing, room)
    if stale_ids:
        closets_col.delete(ids=sorted(stale_ids))


def record_is_unchanged(existing_meta: dict[str, Any], metadata: dict[str, Any]) -> bool:
    existing_sync_hash = existing_meta.get("sync_hash")
    if existing_sync_hash:
        return existing_sync_hash == metadata.get("sync_hash")
    return False


def record_is_metadata_only_change(existing_meta: dict[str, Any], metadata: dict[str, Any]) -> bool:
    return bool(existing_meta.get("input_hash")) and existing_meta.get("input_hash") == metadata.get("input_hash")


def upsert_changed_records(
    collection,
    records: list[tuple[str, str, dict[str, Any]]],
    progress: Optional[Callable[[str], None]] = None,
) -> tuple[int, int, int]:
    if not records:
        return 0, 0, 0
    if progress:
        progress(f"read existing metadata for {len(records)} candidate drawers")
    existing = existing_metadata_by_id(collection, [record[0] for record in records])
    upsert_records: list[tuple[str, str, dict[str, Any]]] = []
    metadata_update_records: list[tuple[str, dict[str, Any]]] = []
    skipped = 0
    added = 0
    for drawer_id, document, metadata in records:
        existing_meta = existing.get(drawer_id)
        if existing_meta and record_is_unchanged(existing_meta, metadata):
            skipped += 1
            continue
        if existing_meta and record_is_metadata_only_change(existing_meta, metadata) and hasattr(collection, "update"):
            metadata_update_records.append((drawer_id, metadata))
            continue
        if not existing_meta:
            added += 1
        upsert_records.append((drawer_id, document, metadata))
    update_batch_total = (len(metadata_update_records) + DRAWER_UPSERT_BATCH_SIZE - 1) // DRAWER_UPSERT_BATCH_SIZE
    for batch_index, start in enumerate(range(0, len(metadata_update_records), DRAWER_UPSERT_BATCH_SIZE), 1):
        batch = metadata_update_records[start : start + DRAWER_UPSERT_BATCH_SIZE]
        if progress:
            progress(f"metadata update batch {batch_index}/{update_batch_total} drawers={len(batch)}")
        collection.update(
            ids=[record[0] for record in batch],
            metadatas=[record[1] for record in batch],
        )
    batch_total = (len(upsert_records) + DRAWER_UPSERT_BATCH_SIZE - 1) // DRAWER_UPSERT_BATCH_SIZE
    for batch_index, start in enumerate(range(0, len(upsert_records), DRAWER_UPSERT_BATCH_SIZE), 1):
        batch = upsert_records[start : start + DRAWER_UPSERT_BATCH_SIZE]
        if progress:
            progress(f"upsert batch {batch_index}/{batch_total} drawers={len(batch)}")
        collection.upsert(
            ids=[record[0] for record in batch],
            documents=[record[1] for record in batch],
            metadatas=[record[2] for record in batch],
        )
    return len(upsert_records) + len(metadata_update_records), added, skipped


def write_session_closets(
    closets_col,
    session: CodexSession,
    records: list[tuple[str, str, dict[str, Any]]],
    source_name: str,
    wing: str,
    room: str,
) -> int:
    if not records:
        return 0
    content = "\n\n".join(document for _, document, _ in records)
    drawer_ids = [drawer_id for drawer_id, _, _ in records]
    drawer_metas = [metadata for _, _, metadata in records]
    closet_lines = build_closet_lines(session.file_path, drawer_ids, content, wing, room, drawer_metas=drawer_metas)
    closet_id_base = f"closet_{wing}_{room}_{hashlib.sha256(session.file_path.encode()).hexdigest()[:24]}"
    closet_meta = {
        "wing": wing,
        "room": room,
        "source": source_name,
        "source_file": session.file_path,
        "drawer_count": len(records),
        "filed_at": utc_iso(),
        "normalize_version": NORMALIZE_VERSION,
        "ingest_mode": "codex-session",
    }
    purge_codex_file_closets(closets_col, session.file_path, source_name, wing, room)
    return upsert_closet_lines(closets_col, closet_id_base, closet_lines, closet_meta)


def codex_source_state(
    path: Path,
    source_file: str,
    source_mtime: float,
    source_size: int,
    miner_state: dict[str, Any],
    session_index: dict[str, Any],
    state_threads: dict[str, dict[str, Any]],
    state_error: Optional[str],
) -> CodexSourceState:
    state_files = miner_state.get("files") if isinstance(miner_state, dict) else {}
    state_entry = state_files.get(source_file) if isinstance(state_files, dict) else None
    has_entry = isinstance(state_entry, dict)
    session_id = str(state_entry.get("session_id") or "") if has_entry else ""
    if not session_id:
        session_id = session_id_from_path(path)
    if state_error and has_entry and "metadata_hash" in state_entry:
        metadata_hash = str(state_entry.get("metadata_hash") or "")
    else:
        metadata_hash = codex_external_metadata_hash(session_id, session_index, state_threads)
    matches = has_entry and codex_state_entry_matches(
        state_entry,
        source_mtime,
        source_size,
        metadata_hash,
    )
    return CodexSourceState(state_entry, has_entry, session_id, metadata_hash, matches)


def codex_metadata_mtime_matches(
    dry_run: bool,
    force: bool,
    source_state: CodexSourceState,
    source_file: str,
    source_mtime: float,
    source_mtimes: dict[str, float],
) -> bool:
    if dry_run or force or source_state.has_entry:
        return False
    return source_file in source_mtimes and abs(source_mtimes[source_file] - source_mtime) < 0.001


def codex_skip_state_update_needed(source_state: CodexSourceState) -> bool:
    return not source_state.matches or (
        isinstance(source_state.entry, dict)
        and source_state.entry.get("metadata_hash") != source_state.metadata_hash
    )


def skipped_codex_record_count(source_state: CodexSourceState) -> int:
    if not isinstance(source_state.entry, dict):
        return -1
    try:
        return int(source_state.entry.get("record_count"))
    except (TypeError, ValueError):
        return -1


def refresh_skipped_codex_state(
    miner_state: dict[str, Any],
    source_file: str,
    source_mtime: float,
    source_size: int,
    source_state: CodexSourceState,
) -> bool:
    if not codex_skip_state_update_needed(source_state):
        return False
    return update_codex_miner_state(
        miner_state,
        source_file,
        source_mtime,
        source_size,
        source_state.session_id,
        skipped_codex_record_count(source_state),
        source_state.metadata_hash,
    )


def mine_codex(
    codex_home: str,
    palace_path: str,
    wing: Optional[str] = None,
    room: str = "session-history",
    source_name: str = "local",
    archived: str = "any",
    agent: str = "mempalace",
    limit: int = 0,
    dry_run: bool = False,
    force: bool = False,
    max_chunks_per_file: Optional[int] = None,
) -> dict[str, Any]:
    root = expand_path(codex_home)
    palace_config = MempalaceConfig()
    chunk_size = palace_config.chunk_size
    chunk_overlap = palace_config.chunk_overlap
    min_chunk_size = 1
    wing = wing or "codex"

    files = discover_session_files(root, archived=archived)
    if limit > 0:
        files = files[:limit]
    session_index = load_session_index(root)
    state_threads, state_db, state_error = load_state_threads(root)
    defer_for_state_db = state_db_error_is_transient(state_error) and not dry_run and not force
    miner_state_path = codex_miner_state_path(palace_path, root, source_name, wing, room)
    miner_state = (
        {"version": CODEX_MINER_STATE_VERSION, "files": {}}
        if dry_run
        else load_codex_miner_state(miner_state_path)
    )
    miner_state_dirty = False
    started_at = time.monotonic()

    def emit(message: str) -> None:
        elapsed = time.monotonic() - started_at
        print(f"{message} elapsed={elapsed:.1f}s", flush=True)

    result: dict[str, Any] = {
        "codex_home": str(root),
        "palace_path": palace_path,
        "wing": wing,
        "room": room,
        "source": source_name,
        "archived": archived,
        "files_seen": len(files),
        "files_skipped": 0,
        "files_processed": 0,
        "files_failed": 0,
        "sessions_mined": 0,
        "drawers_upserted": 0,
        "drawers_added": 0,
        "drawers_skipped_unchanged": 0,
        "drawers_deleted_stale": 0,
        "closets_written": 0,
        "dry_run": bool(dry_run),
        "force": bool(force),
        "state_db": state_db,
        "state_file": str(miner_state_path),
        "warnings": [state_error] if state_error else [],
    }

    collection = None
    closets_col = None
    mined_mtimes: Optional[dict[str, float]] = {} if force else None

    def drawers_collection():
        nonlocal collection
        if collection is None:
            collection = get_collection(palace_path)
        return collection

    def closets_collection():
        nonlocal closets_col
        if closets_col is None:
            closets_col = get_closets_collection(palace_path)
        return closets_col

    def existing_mtimes() -> dict[str, float]:
        nonlocal mined_mtimes
        if mined_mtimes is None:
            mined_mtimes = codex_mined_mtimes(drawers_collection(), source_name, wing, room)
        return mined_mtimes

    print(f"\n{'=' * 55}", flush=True)
    print("  MemPalace Mine — Codex Sessions", flush=True)
    print(f"{'=' * 55}", flush=True)
    print(f"  Codex:   {root}", flush=True)
    print(f"  Wing:    {wing}", flush=True)
    print(f"  Room:    {room}", flush=True)
    print(f"  Files:   {len(files)}", flush=True)
    print(f"  Palace:  {palace_path}", flush=True)
    if dry_run:
        print("  DRY RUN — nothing will be filed", flush=True)
    print(f"{'-' * 55}\n", flush=True)

    for index, (path, is_archived) in enumerate(files, 1):
        source_file = str(path)
        try:
            source_mtime = path.stat().st_mtime
        except OSError as exc:
            result["files_failed"] += 1
            result["warnings"].append(f"{path}: {exc}")
            continue
        source_size = path.stat().st_size
        source_state = codex_source_state(
            path,
            source_file,
            source_mtime,
            source_size,
            miner_state,
            session_index,
            state_threads,
            state_error,
        )
        current_metadata_hash = source_state.metadata_hash
        if defer_for_state_db and not source_state.matches:
            result["files_skipped"] += 1
            emit(f"  = [{index:4}/{len(files)}] {path.name[:50]:50} skip state DB unavailable")
            continue
        source_mtimes = (
            existing_mtimes()
            if not dry_run and not force and not source_state.has_entry
            else {}
        )
        metadata_matches_mtime = codex_metadata_mtime_matches(
            dry_run,
            force,
            source_state,
            source_file,
            source_mtime,
            source_mtimes,
        )
        if not dry_run and not force and (source_state.matches or metadata_matches_mtime):
            miner_state_dirty = refresh_skipped_codex_state(
                miner_state,
                source_file,
                source_mtime,
                source_size,
                source_state,
            ) or miner_state_dirty
            result["files_skipped"] += 1
            emit(f"  = [{index:4}/{len(files)}] {path.name[:50]:50} skip unchanged")
            continue

        emit(f"  > [{index:4}/{len(files)}] {path.name[:50]:50} parse size={source_size / 1024 / 1024:.1f}MB")
        try:
            session = parse_session_file(path, is_archived)
            emit(
                f"    [{index:4}/{len(files)}] {path.name[:50]:50} "
                f"messages={len(session.messages)} build chunks"
            )
            current_metadata_hash = codex_external_metadata_hash(
                session.session_id,
                session_index,
                state_threads,
            )
            session = merge_metadata(session, session_index, state_threads.get(session.session_id) or {})
            records = session_records(
                session,
                source_name,
                wing,
                room,
                agent,
                source_mtime,
                chunk_size,
                chunk_overlap,
                min_chunk_size,
                max_chunks_per_file,
            )
        except Exception as exc:
            result["files_failed"] += 1
            result["warnings"].append(f"{path}: {exc}")
            continue

        result["files_processed"] += 1
        if not records:
            if not dry_run:
                miner_state_dirty = update_codex_miner_state(
                    miner_state,
                    source_file,
                    source_mtime,
                    source_size,
                    session.session_id,
                    0,
                    current_metadata_hash,
                ) or miner_state_dirty
            result["files_skipped"] += 1
            emit(f"  = [{index:4}/{len(files)}] {path.name[:50]:50} skip no indexed messages")
            continue
        if dry_run:
            print(f"  [DRY RUN] [{index:4}/{len(files)}] {path.name[:50]:50} +{len(records)}", flush=True)
            result["sessions_mined"] += 1
            result["drawers_upserted"] += len(records)
            continue

        with mine_lock(source_file):
            collection = drawers_collection()
            closets_col = closets_collection()
            current_ids = {record[0] for record in records}
            emit(f"    [{index:4}/{len(files)}] {path.name[:50]:50} reconcile records={len(records)}")
            previous_source_files = codex_source_files_for_session(
                collection, session.session_id, source_name, wing, room
            )
            stale_ids = (
                codex_ids_for_session(collection, session.session_id, source_name, wing, room)
                | codex_ids_for_source(collection, source_file, source_name, wing, room)
            ) - current_ids
            if stale_ids:
                collection.delete(ids=sorted(stale_ids))
                result["drawers_deleted_stale"] += len(stale_ids)
            upserted, added, skipped = upsert_changed_records(
                collection,
                records,
                progress=lambda detail, index=index, path=path: emit(
                    f"    [{index:4}/{len(files)}] {path.name[:50]:50} {detail}"
                ),
            )
            result["drawers_upserted"] += upserted
            result["drawers_added"] += added
            result["drawers_skipped_unchanged"] += skipped
            if upserted or stale_ids:
                for previous_source_file in sorted(previous_source_files - {source_file}):
                    purge_codex_file_closets(closets_col, previous_source_file, source_name, wing, room)
                result["closets_written"] += write_session_closets(
                    closets_col,
                    session,
                    records,
                    source_name,
                    wing,
                    room,
                )
            result["sessions_mined"] += 1
            if upserted or added or stale_ids:
                print(
                    f"  + [{index:4}/{len(files)}] {path.name[:50]:50} "
                    f"upserted={upserted} added={added} skipped={skipped}",
                    flush=True,
                )
            miner_state_dirty = update_codex_miner_state(
                miner_state,
                source_file,
                source_mtime,
                source_size,
                session.session_id,
                len(records),
                current_metadata_hash,
            ) or miner_state_dirty

    if not dry_run and miner_state_dirty:
        save_codex_miner_state(miner_state_path, miner_state)

    print(f"\n{'=' * 55}", flush=True)
    print("  Done.", flush=True)
    print(f"  Files processed: {result['files_processed']}", flush=True)
    print(f"  Files skipped:   {result['files_skipped']}", flush=True)
    print(f"  Files failed:    {result['files_failed']}", flush=True)
    print(f"  Sessions mined:  {result['sessions_mined']}", flush=True)
    print(f"  Drawers upserted: {result['drawers_upserted']}", flush=True)
    print(f"  Drawers added:    {result['drawers_added']}", flush=True)
    print(f"  Drawers skipped unchanged: {result['drawers_skipped_unchanged']}", flush=True)
    print(f"{'=' * 55}\n", flush=True)
    return result


def mine_codex_locked(**kwargs: Any) -> dict[str, Any]:
    if kwargs.get("dry_run"):
        return mine_codex(**kwargs)
    with mine_palace_lock(kwargs["palace_path"]):
        return mine_codex(**kwargs)
