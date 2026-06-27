"""Codex session evidence lookup backed by MemPalace.

This module replaces the active Codex Session Search skill path for the
remaining Codex-specific readback workflows: exact keyword hits, recent-session
inventory, bounded normalized readback, and basic health diagnostics. It reads
Codex drawers from MemPalace's Chroma SQLite store and raw messages from the
original Codex JSONL files. No separate CSSS index is maintained.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Callable, Optional

from .codex_miner import (
    CodexSession,
    UUID_RE,
    expand_path,
    load_session_index,
    load_state_threads,
    merge_metadata,
    parse_iso,
    parse_session_file,
)
from .config import MempalaceConfig, get_configured_collection_name
from .codex_repository import (
    ChromaCodexSessionRepository,
    CodexSearchError,
    CodexSessionRepository,
    TOKEN_RE,
)


DEFAULT_CODEX_SEARCH_CANDIDATES = 50_000
DEFAULT_CODEX_SEMANTIC_CANDIDATES = 20


@dataclass
class CodexFilters:
    wing: Optional[str] = "codex"
    room: Optional[str] = "session-history"
    source: Optional[str] = None
    project: Optional[str] = None
    since: Optional[str] = None
    until: Optional[str] = None
    role: str = "all"
    archived: str = "exclude"
    limit: int = 10
    offset: int = 0


SupplementalSearch = Callable[
    [str, str, CodexFilters, int, Optional[str]],
    dict[str, Any],
]


def palace_path_from_args(args) -> str:
    if getattr(args, "palace", None):
        return str(expand_path(args.palace))
    return MempalaceConfig().palace_path


def codex_repository(
    palace_path: str,
    collection_name: Optional[str] = None,
    repository: Optional[CodexSessionRepository] = None,
) -> CodexSessionRepository:
    return repository or ChromaCodexSessionRepository(
        palace_path,
        collection_name or get_configured_collection_name(),
    )


def default_supplemental_search(
    query: str,
    palace_path: str,
    filters: CodexFilters,
    limit: int,
    collection_name: Optional[str],
) -> dict[str, Any]:
    from .searcher import search_memories

    return search_memories(
        query,
        palace_path,
        wing=filters.wing,
        room=filters.room,
        n_results=limit,
        candidate_strategy="union",
        collection_name=collection_name,
    )


def parse_date_bound(value: Optional[str], end: bool = False) -> Optional[str]:
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value + ("T23:59:59Z" if end else "T00:00:00Z")
    text = str(value)
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise CodexSearchError(f"invalid date bound: {value}") from exc
    return parse_iso(value)


def boolish(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return str(value).lower() in {"1", "true", "yes"}


def session_time(meta: dict[str, Any]) -> str:
    return str(meta.get("updated_at") or meta.get("created_at") or meta.get("message_timestamp") or "")


def metadata_matches(meta: dict[str, Any], filters: CodexFilters, include_role: bool = True) -> bool:
    if filters.wing and meta.get("wing") != filters.wing:
        return False
    if filters.room and meta.get("room") != filters.room:
        return False
    if filters.source and meta.get("source") != filters.source:
        return False
    if filters.project and filters.project not in str(meta.get("cwd") or ""):
        return False
    if filters.archived == "exclude" and boolish(meta.get("archived")):
        return False
    if filters.archived == "only" and not boolish(meta.get("archived")):
        return False
    if include_role and filters.role in {"user", "assistant"} and meta.get("role") != filters.role:
        return False
    timestamp = session_time(meta)
    since = parse_date_bound(filters.since)
    until = parse_date_bound(filters.until, end=True)
    if (since or until) and not timestamp:
        return False
    if since and timestamp and timestamp < since:
        return False
    if until and timestamp and timestamp > until:
        return False
    return True


def tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall((text or "").lower())


def bm25_scores(query: str, documents: list[str]) -> list[float]:
    query_terms = set(tokenize(query))
    if not query_terms or not documents:
        return [0.0] * len(documents)
    tokenized = [tokenize(doc) for doc in documents]
    lengths = [len(tokens) for tokens in tokenized]
    avgdl = (sum(lengths) / len(lengths)) if lengths else 1.0
    if avgdl <= 0:
        avgdl = 1.0
    df = {term: 0 for term in query_terms}
    for tokens in tokenized:
        seen = set(tokens) & query_terms
        for term in seen:
            df[term] += 1
    scores: list[float] = []
    for tokens, length in zip(tokenized, lengths):
        if not tokens:
            scores.append(0.0)
            continue
        tf: dict[str, int] = {}
        for token in tokens:
            if token in query_terms:
                tf[token] = tf.get(token, 0) + 1
        score = 0.0
        for term, freq in tf.items():
            idf = max(0.0, ((len(documents) - df[term] + 0.5) / (df[term] + 0.5)))
            idf = 0.0 if idf <= 0 else math.log(idf + 1.0)
            denom = freq + 1.5 * (1 - 0.75 + 0.75 * length / avgdl)
            score += idf * (freq * 2.5) / denom
        scores.append(score)
    return scores


def compact_text(text: Optional[str], limit: int = 240) -> Optional[str]:
    if not text:
        return None
    collapsed = re.sub(r"\s+", " ", text).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def make_snippet(text: str, query: str, radius: int = 140) -> str:
    lowered = text.lower()
    positions = [lowered.find(token.lower()) for token in TOKEN_RE.findall(query)]
    positions = [pos for pos in positions if pos >= 0]
    if not positions:
        return compact_text(text, radius * 2) or ""
    pos = min(positions)
    start = max(0, pos - radius)
    end = min(len(text), pos + radius)
    snippet = text[start:end].strip()
    if start > 0:
        snippet = "..." + snippet
    if end < len(text):
        snippet = snippet + "..."
    return snippet


def semantic_score(hit: dict[str, Any]) -> float:
    try:
        value = float(hit.get("similarity") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, value))


def semantic_hit_keys(hit: dict[str, Any]) -> tuple[set[str], set[str]]:
    session_ids: set[str] = set()
    source_names: set[str] = set()
    text = str(hit.get("text") or "")
    for pattern in (r"(?m)^session_id:\s*([^\s]+)", r"\bcodex resume\s+([^\s]+)"):
        for match in re.finditer(pattern, text):
            session_ids.add(match.group(1).strip())
    for match in UUID_RE.finditer(text):
        session_ids.add(match.group(0))

    source_file = str(hit.get("source_file") or "")
    if source_file:
        source_name = Path(source_file).name
        source_names.add(source_name)
        for match in UUID_RE.finditer(source_name):
            session_ids.add(match.group(0))
    return session_ids, source_names


def better_session_meta(existing: Optional[dict[str, Any]], candidate: dict[str, Any]) -> dict[str, Any]:
    if existing is None:
        return candidate
    return candidate if session_time(candidate) > session_time(existing) else existing


def supplemental_candidates_from_hits(
    hits: list[dict[str, Any]],
    repo: CodexSessionRepository,
    filters: CodexFilters,
) -> list[dict[str, Any]]:
    keyed_hits = []
    all_session_ids: set[str] = set()
    all_source_names: set[str] = set()
    for hit in hits:
        session_ids, source_names = semantic_hit_keys(hit)
        if not session_ids and not source_names:
            continue
        keyed_hits.append((hit, session_ids, source_names))
        all_session_ids.update(session_ids)
        all_source_names.update(source_names)

    if not keyed_hits:
        return []

    meta_by_session: dict[str, dict[str, Any]] = {}
    meta_by_source_name: dict[str, dict[str, Any]] = {}
    for meta in repo.all_metadata():
        if not metadata_matches(meta, filters):
            continue
        session_id = str(meta.get("session_id") or "")
        source_file = str(meta.get("source_file") or "")
        source_name = Path(source_file).name if source_file else ""
        if session_id and session_id in all_session_ids:
            meta_by_session[session_id] = better_session_meta(meta_by_session.get(session_id), meta)
        if source_name and source_name in all_source_names:
            meta_by_source_name[source_name] = better_session_meta(
                meta_by_source_name.get(source_name),
                meta,
            )

    candidates = []
    seen: set[tuple[str, str]] = set()
    for hit, session_ids, source_names in keyed_hits:
        meta = None
        for session_id in session_ids:
            meta = meta_by_session.get(session_id)
            if meta:
                break
        if meta is None:
            for source_name in source_names:
                meta = meta_by_source_name.get(source_name)
                if meta:
                    break
        if meta is None:
            continue
        session_id = str(meta.get("session_id") or "")
        text = str(hit.get("text") or meta.get("chroma:document") or "")
        dedupe_key = (session_id, text[:200])
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        candidates.append(
            {
                "row_id": None,
                "metadata": meta,
                "text": text,
                "semantic_score": semantic_score(hit),
                "matched_via": hit.get("matched_via") or "semantic",
            }
        )
    return candidates


def supplemental_search_candidates(
    query: str,
    palace_path: str,
    filters: CodexFilters,
    repo: CodexSessionRepository,
    collection_name: Optional[str],
    supplemental_search: Optional[SupplementalSearch],
    supplemental_limit: int,
    enable_default: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    if supplemental_limit <= 0:
        return [], []
    search_fn = supplemental_search
    if search_fn is None:
        if not enable_default:
            return [], []
        search_fn = default_supplemental_search
    try:
        result = search_fn(query, palace_path, filters, supplemental_limit, collection_name)
    except Exception as exc:
        return [], [f"MemPalace semantic search skipped: {exc}"]
    if result.get("error"):
        return [], [f"MemPalace semantic search skipped: {result['error']}"]
    hits = result.get("results") or []
    if not isinstance(hits, list):
        return [], []
    return supplemental_candidates_from_hits(hits, repo, filters), []


def session_summary(meta: dict[str, Any]) -> dict[str, Any]:
    session_id = str(meta.get("session_id") or "")
    return {
        "session_id": session_id,
        "source": meta.get("source"),
        "title": meta.get("title"),
        "thread_name": meta.get("thread_name"),
        "cwd": meta.get("cwd"),
        "created_at": meta.get("created_at"),
        "updated_at": meta.get("updated_at"),
        "archived": boolish(meta.get("archived")),
        "provider": meta.get("provider"),
        "model": meta.get("model"),
        "reasoning_effort": meta.get("reasoning_effort"),
        "tokens_used": meta.get("tokens_used"),
        "first_user_message": meta.get("first_user_message"),
        "file_path": meta.get("source_file"),
        "resume_command": f"codex resume {session_id}" if session_id else None,
    }


def normalize_scores(scores: list[float]) -> list[float]:
    if not scores:
        return []
    lo = min(scores)
    hi = max(scores)
    if hi == lo:
        return [1.0 if score > 0 else 0.0 for score in scores]
    return [(score - lo) / (hi - lo) for score in scores]


def search_sessions(
    query: str,
    palace_path: str,
    filters: CodexFilters,
    collection_name: Optional[str] = None,
    max_candidates: int = DEFAULT_CODEX_SEARCH_CANDIDATES,
    repository: Optional[CodexSessionRepository] = None,
    supplemental_search: Optional[SupplementalSearch] = None,
    supplemental_limit: int = DEFAULT_CODEX_SEMANTIC_CANDIDATES,
) -> dict[str, Any]:
    exact_uuid_query = bool(UUID_RE.fullmatch(query.strip()))
    repo = codex_repository(palace_path, collection_name, repository)
    if exact_uuid_query:
        exact_result = exact_uuid_search_result(query, palace_path, filters, repo)
        if exact_result:
            offset = max(filters.offset, 0)
            limit = max(filters.limit, 0)
            results = [exact_result]
            results = results[offset : offset + limit] if limit else results[offset:]
            return {"query": query, "mode": "keyword", "results": results, "warnings": []}

    drawers = repo.search_drawers(query, max_candidates)
    warnings = []
    if max_candidates > 0 and len(drawers) >= max_candidates:
        warnings.append(f"Codex search inspected the first {max_candidates} matching drawers; results may be truncated")

    candidates = []
    for drawer in drawers:
        meta = drawer.metadata
        if not metadata_matches(meta, filters):
            continue
        candidates.append({"row_id": drawer.row_id, "metadata": meta, "text": drawer.text})
    if not exact_uuid_query:
        semantic_candidates, semantic_warnings = supplemental_search_candidates(
            query,
            palace_path,
            filters,
            repo,
            collection_name,
            supplemental_search,
            supplemental_limit,
            enable_default=repository is None and collection_name is None and max_candidates > 0,
        )
        candidates.extend(semantic_candidates)
        warnings.extend(semantic_warnings)

    scores = bm25_scores(query, [candidate["text"] for candidate in candidates])
    normalized = normalize_scores(scores)
    for candidate, raw, score in zip(candidates, scores, normalized):
        semantic = float(candidate.get("semantic_score") or 0.0)
        candidate["keyword_score"] = raw
        candidate["score"] = max(score, semantic)
    candidates.sort(key=lambda item: item["score"], reverse=True)

    sessions: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        meta = candidate["metadata"]
        session_id = str(meta.get("session_id") or "")
        if not session_id:
            continue
        if session_id not in sessions:
            sessions[session_id] = session_summary(meta)
            sessions[session_id]["score"] = candidate["score"]
            sessions[session_id]["matches"] = []
        sessions[session_id]["score"] = max(float(sessions[session_id]["score"]), candidate["score"])
        if len(sessions[session_id]["matches"]) < 5:
            sessions[session_id]["matches"].append(
                {
                    "drawer_id": meta.get("drawer_id"),
                    "role": meta.get("role"),
                    "message_ordinal": meta.get("message_ordinal"),
                    "chunk_index": meta.get("chunk_index"),
                    "snippet": make_snippet(candidate["text"], query),
                    "keyword_score": candidate["keyword_score"],
                    "matched_via": candidate.get("matched_via") or "keyword",
                }
            )

    results = sorted(sessions.values(), key=lambda item: item["score"], reverse=True)
    offset = max(filters.offset, 0)
    limit = max(filters.limit, 0)
    if limit:
        results = results[offset : offset + limit]
    else:
        results = results[offset:]
    return {"query": query, "mode": "keyword", "results": results, "warnings": warnings}


def list_sessions(
    palace_path: str,
    filters: CodexFilters,
    collection_name: Optional[str] = None,
    repository: Optional[CodexSessionRepository] = None,
) -> dict[str, Any]:
    repo = codex_repository(palace_path, collection_name, repository)

    sessions: dict[str, dict[str, Any]] = {}
    for meta in repo.all_metadata():
        if not metadata_matches(meta, filters, include_role=False):
            continue
        session_id = str(meta.get("session_id") or "")
        if not session_id:
            continue
        existing = sessions.get(session_id)
        if existing is None or session_time(meta) > session_time(existing):
            sessions[session_id] = meta
    items = [session_summary(meta) for meta in sessions.values()]
    items.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
    offset = max(filters.offset, 0)
    limit = max(filters.limit, 0)
    if limit:
        items = items[offset : offset + limit]
    else:
        items = items[offset:]
    return {"sessions": items, "count": len(items)}


def infer_codex_home(path: Path) -> Optional[Path]:
    parts = path.parts
    if "sessions" in parts:
        index = parts.index("sessions")
        return Path(*parts[:index]) if index > 0 else Path("/")
    if "archived_sessions" in parts:
        index = parts.index("archived_sessions")
        return Path(*parts[:index]) if index > 0 else Path("/")
    return None


def find_session_file_by_name(codex_homes: set[Path], target: str) -> Optional[Path]:
    if not UUID_RE.fullmatch(target):
        return None
    matches: list[Path] = []
    for codex_home in codex_homes:
        for dirname in ("sessions", "archived_sessions"):
            root = codex_home / dirname
            if not root.exists():
                continue
            matches.extend(path for path in root.rglob(f"*{target}*.jsonl") if path.is_file())
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime_ns)


def default_codex_homes() -> set[Path]:
    homes: set[Path] = {expand_path("~/.codex")}
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        homes.add(expand_path(codex_home))
    return {home for home in homes if home.exists()}


def codex_homes_from_metadata(repo: CodexSessionRepository, filters: CodexFilters) -> set[Path]:
    codex_homes: set[Path] = set()
    for meta in repo.all_metadata():
        if not metadata_matches(meta, filters, include_role=False):
            continue
        source_file = str(meta.get("source_file") or "")
        if not source_file:
            continue
        codex_home = infer_codex_home(expand_path(source_file))
        if codex_home:
            codex_homes.add(codex_home)
    return codex_homes


def resolve_session_file(
    palace_path: str,
    target: str,
    source: Optional[str] = None,
    wing: Optional[str] = "codex",
    room: Optional[str] = "session-history",
    collection_name: Optional[str] = None,
    repository: Optional[CodexSessionRepository] = None,
) -> tuple[Path, dict[str, Any]]:
    target_path = expand_path(target)
    if target_path.exists():
        return target_path, {}
    filters = CodexFilters(wing=wing, room=room, source=source, archived="any", limit=0)
    repo = codex_repository(palace_path, collection_name, repository)
    matches: list[dict[str, Any]] = []
    filename_matches: list[dict[str, Any]] = []
    seen_filename_matches: set[str] = set()
    codex_homes: set[Path] = set()
    for meta in repo.all_metadata():
        if not metadata_matches(meta, filters, include_role=False):
            continue
        source_file = str(meta.get("source_file") or "")
        if source_file:
            codex_home = infer_codex_home(expand_path(source_file))
            if codex_home:
                codex_homes.add(codex_home)
        if str(meta.get("session_id") or "") == target:
            matches.append(meta)
            continue
        if source_file and target in Path(source_file).name and source_file not in seen_filename_matches:
            seen_filename_matches.add(source_file)
            filename_matches.append(meta)
    named_path = find_session_file_by_name(codex_homes, target)
    if named_path:
        return named_path, {"source_file": str(named_path)}
    if not matches:
        matches = filename_matches
    if not matches:
        raise CodexSearchError(f"Codex session not found in MemPalace: {target}")
    matches.sort(
        key=lambda meta: (
            target in Path(str(meta.get("source_file") or "")).name,
            session_time(meta),
        ),
        reverse=True,
    )
    source_file = matches[0].get("source_file")
    if not source_file:
        raise CodexSearchError(f"Codex session has no source_file metadata: {target}")
    path = expand_path(str(source_file))
    if not path.exists():
        raise CodexSearchError(f"Codex session source file is missing: {path}")
    return path, matches[0]


def exact_uuid_search_result(
    query: str,
    palace_path: str,
    filters: CodexFilters,
    repo: CodexSessionRepository,
) -> Optional[dict[str, Any]]:
    target = query.strip()
    path = find_session_file_by_name(default_codex_homes(), target)
    if not path:
        path = find_session_file_by_name(codex_homes_from_metadata(repo, filters), target)
    if not path:
        return None
    archived = "archived_sessions" in path.parts
    session = parse_session_file(path, archived=archived)
    codex_home = infer_codex_home(path)
    if codex_home:
        session = merge_metadata(
            session,
            load_session_index(codex_home),
            load_state_threads(codex_home)[0].get(session.session_id) or {},
        )
    summary = session_to_json(session)
    if filters.project and filters.project not in str(summary.get("cwd") or ""):
        return None
    if filters.archived == "exclude" and boolish(summary.get("archived")):
        return None
    if filters.archived == "only" and not boolish(summary.get("archived")):
        return None
    summary["score"] = 1.0
    summary["matches"] = [
        {
            "drawer_id": None,
            "role": None,
            "message_ordinal": None,
            "chunk_index": None,
            "snippet": f"Matched Codex source filename: {path.name}",
            "keyword_score": None,
            "matched_via": "filename",
        }
    ]
    return summary


def read_session(
    palace_path: str,
    target: str,
    source: Optional[str] = None,
    wing: Optional[str] = "codex",
    room: Optional[str] = "session-history",
    limit_messages: int = 40,
    raw: bool = False,
    repository: Optional[CodexSessionRepository] = None,
) -> dict[str, Any]:
    path, indexed_meta = resolve_session_file(
        palace_path,
        target,
        source=source,
        wing=wing,
        room=room,
        repository=repository,
    )
    archived = boolish(indexed_meta.get("archived")) or "archived_sessions" in path.parts
    session = parse_session_file(path, archived=archived)
    codex_home = infer_codex_home(path)
    if codex_home:
        session = merge_metadata(session, load_session_index(codex_home), load_state_threads(codex_home)[0].get(session.session_id) or {})
    message_limit = max(int(limit_messages or 0), 0)
    messages = []
    for message in session.messages:
        if not raw and not (message.role in {"user", "assistant"} and message.is_indexed):
            continue
        item: dict[str, Any] = {
            "ordinal": message.ordinal,
            "event_type": message.event_type,
            "role": message.role,
            "timestamp": message.timestamp,
            "text": message.text,
            "is_indexed": bool(message.is_indexed),
        }
        if raw:
            try:
                item["raw"] = json.loads(message.raw_json) if message.raw_json else None
            except json.JSONDecodeError:
                item["raw"] = message.raw_json
        messages.append(item)
        if message_limit and len(messages) >= message_limit:
            break
    return {"session": session_to_json(session), "messages": messages}


def session_to_json(session: CodexSession) -> dict[str, Any]:
    return {
        "session_id": session.session_id,
        "source": None,
        "title": session.title,
        "thread_name": session.thread_name,
        "cwd": session.cwd,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "archived": bool(session.archived),
        "provider": session.provider,
        "model": session.model,
        "reasoning_effort": session.reasoning_effort,
        "tokens_used": session.tokens_used,
        "first_user_message": session.first_user_message,
        "file_path": session.file_path,
        "resume_command": f"codex resume {session.session_id}",
    }


def status(
    palace_path: str,
    filters: Optional[CodexFilters] = None,
    collection_name: Optional[str] = None,
    repository: Optional[CodexSessionRepository] = None,
) -> dict[str, Any]:
    filters = filters or CodexFilters(archived="any", limit=0)
    collection_name = collection_name or get_configured_collection_name()
    repo = codex_repository(palace_path, collection_name, repository)
    sessions: set[str] = set()
    files: set[str] = set()
    sources: dict[str, dict[str, Any]] = defaultdict(lambda: {"drawers": 0, "sessions": set(), "missing_files": 0})
    missing_files: set[str] = set()
    for meta in repo.all_metadata():
        if not metadata_matches(meta, filters, include_role=False):
            continue
        session_id = str(meta.get("session_id") or "")
        source_name = str(meta.get("source") or "unknown")
        source_file = str(meta.get("source_file") or "")
        if session_id:
            sessions.add(session_id)
        if source_file:
            files.add(source_file)
            if not Path(source_file).exists():
                missing_files.add(source_file)
        sources[source_name]["drawers"] += 1
        if session_id:
            sources[source_name]["sessions"].add(session_id)
    source_items = []
    for name, data in sorted(sources.items()):
        source_items.append(
            {
                "name": name,
                "drawers": data["drawers"],
                "sessions": len(data["sessions"]),
            }
        )
    warnings = []
    if missing_files:
        warnings.append(f"{len(missing_files)} Codex source file(s) referenced by MemPalace are missing")
    if not sessions:
        warnings.append("No Codex session drawers found in MemPalace")
    return {
        "palace_path": palace_path,
        "collection": collection_name,
        "drawers": sum(item["drawers"] for item in source_items),
        "sessions": len(sessions),
        "source_files": len(files),
        "missing_source_files": len(missing_files),
        "sources": source_items,
        "warnings": warnings,
    }


def human_sessions(items: list[dict[str, Any]]) -> str:
    if not items:
        return "No Codex sessions found."
    lines = []
    for item in items:
        title = item.get("title") or item.get("thread_name") or item["session_id"]
        when = item.get("updated_at") or item.get("created_at") or ""
        cwd = item.get("cwd") or ""
        lines.append(f"{when} {item['session_id']} {title} {cwd}".strip())
    return "\n".join(lines)


def human_search(result: dict[str, Any]) -> str:
    if not result["results"]:
        lines = [f"No Codex sessions found for: {result['query']}"]
        lines.extend(result.get("warnings") or [])
        return "\n".join(lines)
    lines = []
    for item in result["results"]:
        title = item.get("title") or item.get("thread_name") or item["session_id"]
        lines.append(f"{item['score']:.3f} {item['session_id']} {title}")
        for match in item["matches"][:2]:
            lines.append(f"  - {match.get('role')}: {match.get('snippet')}")
    lines.extend(result.get("warnings") or [])
    return "\n".join(lines)


def human_read(result: dict[str, Any]) -> str:
    session = result["session"]
    lines = [
        f"{session['session_id']} {session.get('title') or session.get('thread_name') or ''}".strip(),
        f"{session.get('resume_command')}",
        "",
    ]
    for message in result["messages"]:
        timestamp = message.get("timestamp") or ""
        lines.append(f"[{message['ordinal']}] {message['role']} {timestamp}".strip())
        lines.append(message.get("text") or "")
        lines.append("")
    return "\n".join(lines).rstrip()


def human_status(result: dict[str, Any]) -> str:
    lines = [
        f"Codex drawers: {result['drawers']}",
        f"Codex sessions: {result['sessions']}",
        f"Source files: {result['source_files']}",
        f"Missing source files: {result['missing_source_files']}",
    ]
    for source in result["sources"]:
        lines.append(f"source {source['name']}: {source['sessions']} sessions, {source['drawers']} drawers")
    lines.extend(result["warnings"])
    return "\n".join(lines)
