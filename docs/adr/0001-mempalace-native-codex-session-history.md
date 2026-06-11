# ADR 0001: MemPalace-Native Codex Session History

Date: 2026-06-03

Status: Accepted

## Context

The former Codex Session Search skill proved that OpenAI Codex session JSONL can
be discovered, parsed, searched, and read back with exact attribution. After
MemPalace became the persistent memory system, keeping a separate Codex search
runtime duplicated indexing, embeddings, storage state, incremental detection,
and operational health checks.

The durable goal is one memory runtime: MemPalace owns storage, indexing,
embeddings, search, readback, health, and scheduled refresh. Codex only needs a
thin skill/plugin wrapper that teaches agents the correct workflow.

## Decision

Codex session history is a native MemPalace source.

- `mempalace mine --mode codex` owns Codex discovery, parsing, provenance, and
  incremental refresh.
- `mempalace codex search/list/read/status` owns exact evidence lookup,
  inventory, normalized readback, and coverage diagnostics.
- The Codex plugin skill is a thin workflow wrapper that delegates to
  `mempalace instructions codex-search`.
- No separate Codex Session Search database, embedding index, package runtime,
  or long-lived process is maintained.
- ChromaDB-specific SQLite access is contained behind a MemPalace Codex
  repository adapter so command behavior is not coupled to Chroma's table
  layout.

## Alternatives Considered

### Keep The Standalone Codex Session Search Skill

This preserved the spike exactly as built, but duplicated MemPalace indexing and
made users reason about two search systems for the same history. It also kept
embedding/runtime complexity in the wrong owner.

### Keep MemPalace Generic And Use Only Semantic Search

Generic MemPalace search is useful for broad recall, but Codex history needs
session inventory, role/date/project/archive filters, raw JSONL readback,
resume commands, and source-file attribution. Those are Codex-specific
workflow requirements and belong in a native source adapter.

### Put Everything In A Codex Plugin Skill

Skills are good for reusable workflows, but not for owning persistent storage,
indexing, repair, or scheduled refresh. A skill-only implementation would make
the agent instructions the system of record, which is fragile and hard to test.

## Consequences

Positive:

- There is one package runtime and one memory/index owner.
- Codex search benefits from MemPalace repair, status, MCP, scheduling, and
  storage conventions.
- Agents can use a small discoverable skill without reintroducing a duplicate
  index.
- Codex evidence lookup can be tested as product behavior, not as a separate
  local skill implementation.

Negative:

- MemPalace now owns Codex-specific parser/search/readback complexity.
- Exact Codex search still needs a Chroma-backed repository adapter until a
  higher-level backend API supports the same read/query semantics.
- Skill trigger metadata remains part of the user-facing interface and needs
  regression coverage.

## Review Boundaries

Future review should keep changes split by responsibility:

- native Codex miner and incremental refresh;
- native Codex search/read/status and repository adapters;
- plugin wrapper and Codex search playbook;
- scheduler/runtime setup;
- unrelated MemPalace reliability fixes.
