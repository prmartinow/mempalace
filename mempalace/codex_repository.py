"""Repository adapters for native Codex session history search.

The Codex search/read/status commands should not know ChromaDB's SQLite table
layout. Keep that implementation detail behind this adapter so the command
logic can be tested against a stable MemPalace search/read repository surface.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
from typing import Any, Optional, Protocol, Sequence

from .config import get_configured_collection_name


TOKEN_RE = re.compile(r"[\w]{2,}", re.UNICODE)


class CodexSearchError(Exception):
    """Raised when a Codex session lookup cannot be completed."""


@dataclass(frozen=True)
class CodexDrawer:
    """A single indexed Codex drawer returned by the repository."""

    row_id: int
    metadata: dict[str, Any]
    text: str


class CodexSessionRepository(Protocol):
    """Read-only repository contract for Codex session drawers."""

    def search_drawers(self, query: str, max_candidates: int) -> list[CodexDrawer]:
        """Return candidate Codex drawers for an exact/keyword query."""

    def all_metadata(self) -> list[dict[str, Any]]:
        """Return metadata for all indexed Codex drawers in stable row order."""


class ChromaCodexSessionRepository:
    """Read Codex drawers from MemPalace's ChromaDB-backed palace store."""

    def __init__(self, palace_path: str, collection_name: Optional[str] = None):
        self.palace_path = str(Path(palace_path).expanduser())
        self.collection_name = collection_name or get_configured_collection_name()

    def _connect(self) -> sqlite3.Connection:
        db_path = Path(self.palace_path) / "chroma.sqlite3"
        if not db_path.is_file():
            raise CodexSearchError(f"MemPalace database not found: {db_path}")
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.row_factory = sqlite3.Row
        return conn

    def all_metadata(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            row_ids = self._codex_row_ids(conn)
            metas = self._fetch_metadata(conn, row_ids)
        return [metas.get(row_id) or {} for row_id in row_ids]

    def search_drawers(self, query: str, max_candidates: int) -> list[CodexDrawer]:
        if max_candidates <= 0:
            return []
        with self._connect() as conn:
            row_ids = self._fts_candidate_ids(conn, query, max_candidates)
            metas = self._fetch_metadata(conn, row_ids)
        drawers = []
        for row_id in row_ids:
            meta = metas.get(row_id) or {}
            drawers.append(CodexDrawer(row_id=row_id, metadata=meta, text=str(meta.get("chroma:document") or "")))
        return drawers

    @staticmethod
    def _metadata_value(row: sqlite3.Row) -> Any:
        for key in ("string_value", "int_value", "float_value", "bool_value"):
            value = row[key]
            if value is not None:
                if key == "bool_value":
                    return bool(value)
                return value
        return None

    def _fetch_metadata(
        self,
        conn: sqlite3.Connection,
        row_ids: Sequence[int],
    ) -> dict[int, dict[str, Any]]:
        if not row_ids:
            return {}
        out: dict[int, dict[str, Any]] = {int(row_id): {} for row_id in row_ids}
        for start in range(0, len(row_ids), 900):
            batch = [int(row_id) for row_id in row_ids[start : start + 900]]
            placeholders = ",".join(["?"] * len(batch))
            rows = conn.execute(
                f"""
                SELECT id, key, string_value, int_value, float_value, bool_value
                FROM embedding_metadata
                WHERE id IN ({placeholders})
                """,
                batch,
            ).fetchall()
            for row in rows:
                out.setdefault(int(row["id"]), {})[row["key"]] = self._metadata_value(row)
        return out

    def _codex_row_ids(self, conn: sqlite3.Connection) -> list[int]:
        rows = conn.execute(
            """
            SELECT e.id
            FROM embeddings e
            JOIN segments s ON s.id = e.segment_id
            JOIN collections c ON c.id = s.collection
            JOIN embedding_metadata im ON im.id = e.id
            WHERE c.name = ?
              AND im.key = 'ingest_mode'
              AND im.string_value = 'codex-session'
            ORDER BY e.id
            """,
            (self.collection_name,),
        ).fetchall()
        return [int(row["id"]) for row in rows]

    def _codex_fts_row_ids(
        self,
        conn: sqlite3.Connection,
        fts_query: str,
        limit: int,
    ) -> list[int]:
        rows = conn.execute(
            """
            SELECT DISTINCT embedding_fulltext_search.rowid AS row_id
            FROM embedding_fulltext_search
            JOIN embeddings e ON e.id = embedding_fulltext_search.rowid
            JOIN segments s ON s.id = e.segment_id
            JOIN collections c ON c.id = s.collection
            WHERE embedding_fulltext_search MATCH ?
              AND c.name = ?
              AND EXISTS (
                  SELECT 1
                  FROM embedding_metadata im
                  WHERE im.id = e.id
                    AND im.key = 'ingest_mode'
                    AND im.string_value = 'codex-session'
              )
            LIMIT ?
            """,
            (fts_query, self.collection_name, limit),
        ).fetchall()
        return [int(row["row_id"]) for row in rows]

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _literal_candidate_ids(
        self,
        conn: sqlite3.Connection,
        query: str,
        max_candidates: int,
        phrase_only: bool = False,
    ) -> list[int]:
        if max_candidates <= 0:
            return []
        terms: list[str] = []
        compact = re.sub(r"\s+", " ", query).strip()
        if len(compact) >= 2:
            terms.append(compact)
        if not phrase_only and not re.search(r"[^\w\s]", compact):
            terms.extend(token for token in TOKEN_RE.findall(query) if len(token) >= 2)
        deduped_terms: list[str] = []
        seen: set[str] = set()
        for term in terms:
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            deduped_terms.append(term)
        if not deduped_terms:
            return []
        clauses = " OR ".join(["doc.string_value LIKE ? ESCAPE '\\'"] * len(deduped_terms[:20]))
        params = [f"%{self._escape_like(term)}%" for term in deduped_terms[:20]]
        priority = params[0]
        try:
            rows = conn.execute(
                f"""
                SELECT e.id AS row_id
                FROM embedding_metadata doc
                JOIN embeddings e ON e.id = doc.id
                JOIN segments s ON s.id = e.segment_id
                JOIN collections c ON c.id = s.collection
                WHERE doc.key = 'chroma:document'
                  AND c.name = ?
                  AND EXISTS (
                      SELECT 1
                      FROM embedding_metadata im
                      WHERE im.id = e.id
                        AND im.key = 'ingest_mode'
                        AND im.string_value = 'codex-session'
                  )
                  AND ({clauses})
                ORDER BY
                  CASE WHEN doc.string_value LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,
                  e.id
                LIMIT ?
                """,
                (self.collection_name, *params, priority, int(max_candidates)),
            ).fetchall()
        except sqlite3.Error:
            return []
        return [int(row["row_id"]) for row in rows]

    def _fts_candidate_ids(
        self,
        conn: sqlite3.Connection,
        query: str,
        max_candidates: int,
    ) -> list[int]:
        if max_candidates <= 0:
            return []
        target = int(max_candidates)
        phrase_results = self._literal_candidate_ids(conn, query, target, phrase_only=True)
        tokens = [token.lower() for token in TOKEN_RE.findall(query) if len(token) >= 3]
        if not tokens:
            return phrase_results
        fts_query = " OR ".join(tokens[:20])
        try:
            fts_results = self._codex_fts_row_ids(conn, fts_query, target)
        except sqlite3.Error:
            fts_results = []
        literal_results = []
        if len(phrase_results) + len(fts_results) < target:
            literal_results = self._literal_candidate_ids(conn, query, target)
        merged: list[int] = []
        seen: set[int] = set()
        for row_id in [*phrase_results, *fts_results, *literal_results]:
            if row_id in seen:
                continue
            seen.add(row_id)
            merged.append(row_id)
            if len(merged) >= target:
                break
        return merged
