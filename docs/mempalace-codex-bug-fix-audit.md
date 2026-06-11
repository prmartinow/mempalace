# MemPalace Codex Bug Fix Audit

Date: 2026-06-02

This document records the MemPalace/Codex-session-search bugs fixed during the
merge of the former Codex Session Search skill into native MemPalace.

## Scope And Commit Context

The local repository is shallow/grafted. `git log --oneline --decorate -12`
currently exposes only:

```text
d0d011e (grafted, HEAD -> develop) Merge pull request #1613 from MemPalace/feat/known-systems-lexicon-compound-matcher
```

`git rev-parse --is-shallow-repository` returns `true`, and `HEAD~3..HEAD` is
not available locally. Because of that, the evidence here uses:

- the current `HEAD` as the upstream/native baseline available in this clone;
- the current working-tree diff and untracked Codex integration files;
- tests added or updated in this tree;
- live runtime verification after reinstalling the uv-tool runtime.

The fixes are not all committed as separate git commits in this clone. They are
present in the working tree and installed runtime.

## Verification Evidence

Commands run after the fixes:

```bash
uv run pytest -q
```

Result:

```text
2312 passed, 3 skipped, 106 deselected, 1 warning in 101.17s
```

Targeted Codex/MCP/docs slice:

```bash
uv run pytest \
  tests/test_codex_miner.py \
  tests/test_codex_search.py \
  tests/test_mcp_server.py::TestReadTools \
  tests/test_readme_claims.py::TestToolCount \
  tests/test_readme_claims.py::TestReadmeToolsExistInCode -q
```

Result:

```text
42 passed
```

Installed runtime evidence:

```bash
mempalace codex search 'CB.js' --limit 3 --json
```

Result: returned the historical April 24 Codex session
`019dbe60-1224-77a2-a4ff-7a735bd0f8bd` titled `List browser tabs`, with
matches in a local `chatbot-cli/CB.js` checkout.

Codex coverage evidence:

```bash
mempalace codex status --json
```

Result:

```json
{
  "drawers": 44958,
  "sessions": 274,
  "source_files": 274,
  "missing_source_files": 0,
  "warnings": []
}
```

Scheduled indexing service evidence:

```bash
systemctl --user start codex-memory-index.service
journalctl --user -u codex-memory-index.service -n 80 --no-pager
```

Result: service exited successfully; it processed 1 active session file, skipped
291 unchanged files, added 3 drawers, reported 274 sessions, 44,958 Codex
drawers, and 0 missing source files.

Repair status evidence:

```bash
mempalace repair-status
```

Result: drawers and closets both reported `status: OK`; drawer divergence was
within flush-lag tolerance.

Direct MCP status evidence:

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"codex-check","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"mempalace_status","arguments":{}}}' \
  | mempalace-mcp
```

Result: returned a valid `mempalace_status` payload with total drawer counts,
wing/room breakdown, protocol text, and HNSW capacity.

## Classification Key

- Native MemPalace bug: existed in MemPalace behavior independent of Codex
  session search. Codex scale may have made it visible, but the defect was in
  core MemPalace.
- Codex-merge introduced bug: created by the new native Codex mining/search
  path. Vanilla MemPalace would not have had this exact bug because it did not
  parse Codex session history this way.
- Setup/package integration bug: caused by runtime/plugin/timer wiring rather
  than by MemPalace's storage/search logic.
- Mixed/exposed-by-Codex-scale bug: core MemPalace robustness issue that became
  operationally important because the Codex merge mined tens of thousands of
  drawers and used the system frequently.

## Bug Matrix

| # | Bug | Why This Was A Bug | Origin Classification | Fix Evidence |
|---|---|---|---|---|
| 1 | Codex state metadata changes were skipped forever. | A session title, preview, first user message, token count, or Codex state row could change while the JSONL file size/mtime stayed unchanged. The miner treated the file as unchanged and never refreshed MemPalace metadata, so search/list/read returned stale session context. | Codex-merge introduced. | `mempalace/codex_miner.py` adds `codex_external_metadata_hash`, stores `metadata_hash`, and compares it in `codex_state_entry_matches` (lines 138-202). Test: `test_mine_codex_reprocesses_state_metadata_changes`. |
| 2 | Codex drawer metadata missed important state fields. | Without `first_user_message`, `preview`, and `tokens_used`, session search results had weaker summaries and attribution than the old Codex Session Search path. | Codex-merge introduced. | `session_records` writes these fields into drawer metadata (lines 735-752). Test assertions in `test_mine_codex_uses_mempalace_incremental_upserts`. |
| 3 | Locked Codex state DB could downgrade rich metadata. | If `state_*.sqlite` was locked, the miner could fall back to JSONL-only metadata and overwrite better state-derived title/model/token fields. That is data degradation, not a harmless transient. | Codex-merge introduced. | `load_state_threads` uses read-only/query-only SQLite with `busy_timeout` (lines 407-451). Unchanged files reuse existing `metadata_hash`. Test: `test_mine_codex_treats_state_db_read_error_as_transient`. |
| 4 | Changed Codex files could still be mined while state DB was locked. | A growing active session would not match the prior state entry, so it could be re-mined with missing state metadata during a transient lock. | Codex-merge introduced. | `state_db_error_is_transient` plus `defer_for_state_db` skip changed files while the state DB is locked (lines 454-458, 1005-1112). Test: `test_mine_codex_defers_changed_file_when_state_db_locked`. |
| 5 | Initial Codex indexing could run while state DB was locked. | On first index there is no previous rich metadata to preserve. Mining while state metadata is unavailable creates a low-quality baseline that then looks valid. | Codex-merge introduced. | Same defer path as bug 4. Test: `test_mine_codex_defers_initial_index_when_state_db_locked`. |
| 6 | Metadata-only changes recomputed embeddings. | If document text was unchanged but title/source metadata changed, `upsert` sent the document through Chroma again and needlessly re-embedded content. This made indexing slower and increased HNSW churn. | Codex-merge introduced. | `record_is_metadata_only_change` and `upsert_changed_records` use `collection.update(..., metadatas=...)` when `input_hash` is unchanged (lines 910-964). Tests: `test_codex_upsert_refreshes_metadata_only_changes`, `test_codex_upsert_refreshes_same_content_when_source_file_changes`. |
| 7 | Legacy Codex records without `sync_hash` did not refresh cleanly. | Early bridge records could have matching `input_hash` but no new `sync_hash`; the miner needed to update them instead of treating them as opaque/stale. | Codex-merge introduced. | Same metadata-only update path. Test: `test_codex_upsert_refreshes_legacy_records_without_sync_hash`. |
| 8 | Source path changes could leave stale drawer IDs. | If the same session moved paths or was re-created under a new file, old per-session drawers could remain and pollute search/readback. | Codex-merge introduced. | Reconcile step deletes stale IDs from both session and source scopes (lines 1194-1208). Test: `test_mine_codex_deletes_stale_ids_after_source_path_changes`. |
| 9 | Codex closet cleanup was too broad. | Purging by source file without strict source/wing/room scope could remove closet records belonging to another ingestion scope. | Codex-merge introduced. | `metadata_scope_matches`, `codex_closet_ids_for_source`, and `purge_codex_file_closets` scope cleanup by source/wing/room (lines 810-887). Test: `test_mine_codex_closet_purge_is_scoped`. |
| 10 | Short but meaningful Codex turns were missed. | Queries such as short prompts or concise answers can be important evidence. If the chunker/min-size path discards them, history search is incomplete. | Codex-merge introduced. | Codex mining sets `min_chunk_size = 1` and creates records for short meaningful messages (lines 995-998, 675-757). Test: `test_mine_codex_indexes_short_meaningful_turns`. |
| 11 | Event-message style Codex transcripts were not parsed. | Some Codex session files contain `event_msg` user/agent messages rather than `response_item` messages. Ignoring them loses sessions or turns. | Codex-merge introduced. | `parse_session_file` falls back to `event_msg` transcripts when response messages are absent (lines 461-620). Test: `test_codex_parser_falls_back_to_event_msg_transcripts`. |
| 12 | Stale zero-record state could hide now-indexable sessions. | Older miner state could record zero chunks for a file, then future parser improvements would still skip it as unchanged. | Codex-merge introduced. | State entries carry `record_version = CODEX_MINER_STATE_VERSION` and version mismatches force reprocessing (lines 45, 156-174, 190-197). Test: `test_mine_codex_reprocesses_stale_zero_record_state_after_schema_change`. |
| 13 | Mtime fallback was not scoped tightly enough. | If one source/wing/room had mined a file, another scope could think it was already covered. | Codex-merge introduced. | `codex_mined_mtimes` filters through `metadata_scope_matches` (lines 760-779, 810-817). Test: `test_mine_codex_mtime_fallback_is_scoped`. |
| 14 | Codex search could lose real hits behind non-Codex FTS rows. | Candidate limiting before Codex filtering means many generic project-memory rows can occupy the limit, hiding the relevant Codex rows. | Codex-merge introduced. | `_codex_fts_row_ids` joins metadata and filters `ingest_mode='codex-session'` before applying the candidate limit (lines 121-147). Tests: `test_codex_search_fetches_fts_first_then_filters_codex_rows`, `test_codex_search_does_not_lose_hits_behind_non_codex_fts_rows`. |
| 15 | Short dotted identifiers like `CB.js` were not searchable. | FTS tokenization dropped tokens shorter than 3 chars, so exact artifact names such as `CB.js` could return no results even though the text was indexed. | Codex-merge introduced. | `literal_candidate_ids` searches `chroma:document` with a bounded SQLite literal fallback (lines 150-226). Test: `test_codex_search_finds_short_identifier_with_punctuation`. Live evidence: `mempalace codex search 'CB.js'` returned the April 24 `List browser tabs` session. |
| 16 | The identifier fallback risked broad `.js` noise. | A fallback that also searched token `js` would match every JavaScript file reference, reducing precision for exact artifact queries. | Codex-merge introduced. | `literal_candidate_ids` keeps dotted/punctuated queries literal instead of adding tokenized fallbacks when punctuation is present (lines 162-167). Test: `test_codex_search_finds_short_identifier_with_punctuation` includes an unrelated `.js` row. |
| 17 | Date filters could include undated legacy drawers. | A `--since` or `--until` filter should not return records with no comparable timestamp, otherwise date-bounded evidence is misleading. | Codex-merge introduced. | `metadata_matches` rejects records with missing timestamp when date bounds are active (lines 255-279). Test: `test_codex_date_filters_exclude_undated_legacy_drawers`. |
| 18 | Codex readback mishandled non-positive message limits. | For operator readback, `--limit-messages 0` or negative values should not silently hide all messages. | Codex-merge introduced. | `read_session` treats non-positive limits as unlimited (lines 504-524). Test: `test_codex_read_non_positive_message_limit_is_unlimited`. |
| 19 | `mempalace_status` opened Chroma/HNSW/embedder and scanned metadata. | Status is called on wake-up. It must be cheap and robust. Opening Chroma can initialize the embedding stack and touch HNSW, which was slow and fragile during HNSW corruption incidents. | Native MemPalace bug, exposed by Codex scale. | `tool_status` now always answers from SQLite after the vector-disabled probe (lines 661-750). Test: `test_status_with_data` monkeypatches `_get_collection` to fail if status opens Chroma. Direct MCP status call returned successfully. |
| 20 | MCP status mishandled drawers without metadata. | Older or third-party records may not have wing/room metadata. Status should count them as `unknown`, not return partial/error state. | Native MemPalace bug. | `_tool_status_via_sqlite` computes missing wing/room counts as `unknown` (lines 716-721). Test: `test_status_handles_none_metadata_without_partial`. |
| 21 | HNSW quarantine could mistake normal flush lag for corruption. | Chroma may have SQLite rows before HNSW metadata is flushed. Quarantining healthy unflushed segments causes unnecessary rebuilds and data churn. | Native MemPalace bug, exposed by Codex scale. | `_segment_is_unflushed_below_sync_threshold` and sync-threshold-aware capacity checks distinguish flush lag from corruption. Tests include `test_quarantine_stale_hnsw_leaves_unflushed_segment_below_sync_threshold` and `test_capacity_status_tolerates_lag_under_large_sync_threshold`. |
| 22 | HNSW corruption checks did not ignore unreferenced/or already quarantined segments. | Old segment directories can remain after repair or quarantine. Treating them as live can produce repeated quarantines or false alarms. | Native MemPalace bug. | Quarantine paths skip `.corrupt-*`, `.drift-*`, and unreferenced vector segment dirs. Tests: `test_quarantine_stale_hnsw_skips_unreferenced_segment_dir`, `test_quarantine_invalid_hnsw_metadata_skips_unreferenced_segment_dir`, `test_quarantine_stale_hnsw_skips_already_corrupt_quarantined`. |
| 23 | HNSW missing-dimensionality recovery was too strict. | Chroma's `total_elements_added` is monotonic and can exceed live labels after updates/deletes. Requiring exact equality falsely treated recoverable metadata as corrupt. | Native MemPalace bug. | `_missing_dimensionality_appears_recoverable` now accepts `total_elements_added >= label_count` when label maps are consistent (lines 831-864). Test: `test_quarantine_invalid_hnsw_metadata_keeps_monotonic_total_after_update`. |
| 24 | Closet collections used drawer-sized HNSW flush thresholds. | Closets are tiny pointer/index records. A 50,000 sync threshold means small closet collections may never flush HNSW metadata, looking broken at cold start. | Native MemPalace bug. | `_HNSW_CLOSET_GUARD` sets small batch/sync thresholds and `_hnsw_metadata_for_collection` applies it by collection name (lines 132-154). Tests: `test_chroma_backend_sets_closets_hnsw_flush_guard_on_creation`, `test_chroma_backend_create_collection_sets_closets_hnsw_flush_guard`. |
| 25 | Tool-count docs and plugin metadata were stale. | Runtime had 30 tools, but plugin/docs claimed 19 or 29. This directly confused operator expectations and earlier tool audits. | Native/package documentation bug. | README, `.codex-plugin/plugin.json`, `.codex-plugin/README.md`, and `mempalace/instructions/help.md` now claim 30 tools. Tests: `test_readme_tool_count_matches_code`, `test_mcp_tools_reference_count_matches_code`, `test_all_tool_count_mentions_consistent`. |
| 26 | README referenced nonexistent `mempalace_list_agents`. | A documented tool that does not exist sends users and agents down a false operational path. | Native documentation bug. | README agent section now clarifies there is no separate agent registry tool. Test: `test_backticked_readme_tool_names_exist`. |
| 27 | Codex session search had no native MemPalace playbook. | After merging the old skill into MemPalace, agents needed operational instructions for coverage checks, exact search, readback, and attribution. Without it, agents would keep looking for the removed command or use broad semantic search incorrectly. | Setup/package integration bug caused by the Codex merge. | Added `.codex-plugin/skills/codex-search/`, `mempalace/instructions/codex-search.md`, CLI `mempalace instructions codex-search`, and docs references. Test: `test_main_instructions_codex_search_dispatches`. |
| 28 | Installed plugin/runtime metadata could remain stale after source fixes. | Updating source files was not enough; Codex plugin cache and uv-tool runtime could still expose old tool counts or old code. | Setup/package integration bug. | Reinstalled with `uv tool install --force --no-cache .` and refreshed plugin cache. Runtime inspection confirmed `literal_candidate_ids` and `skip state DB unavailable` were installed. Live CLI and MCP checks used the installed `mempalace` and `mempalace-mcp` executables. |
| 29 | The scheduled indexing service needed to prove incremental behavior through the native runtime. | A timer that full-reindexed everything every 15 minutes would be too expensive and would keep stressing HNSW. | Setup/package integration bug. | `codex-memory-index.service` uses native `mempalace mine ~/.codex --mode codex`. Live service run processed 1 active file and skipped 291 unchanged files. |

## Why These Count As Bugs

These are not cosmetic changes. They each violate at least one operational
invariant required for MemPalace to replace the separate Codex Session Search
skill:

- Incremental indexing must not skip changed facts or overwrite good metadata
  with worse metadata.
- Search must find exact evidence, especially code artifact names and session
  identifiers.
- Readback must be attributable to original Codex JSONL files.
- Status must be cheap enough to call at wake-up and robust enough to work
  during vector-index trouble.
- Repair/quarantine must distinguish actual HNSW corruption from ordinary
  Chroma flush lag.
- Documentation and plugin metadata must describe the runtime that is actually
  installed.

## Native Versus Introduced Summary

Codex-merge introduced bugs:

- Bugs 1-18 are Codex-specific miner/search/readback defects.
- They came from adding native Codex session history support into MemPalace.
- Vanilla MemPalace did not have these exact behaviors because it did not own
  Codex JSONL parsing, Codex state metadata, or Codex session exact readback.

Native MemPalace bugs:

- Bugs 19-26 are native MemPalace or MemPalace package/documentation defects.
- Codex indexing made them more visible because it created a large corpus and
  called status/search frequently, but the weak behavior lived in core
  MemPalace paths.

Setup/package integration bugs:

- Bugs 27-29 are integration defects introduced by replacing a standalone
  Codex search skill with MemPalace-native commands and plugin skills.

## Residual Notes

- The current Codex app-server MCP transport in one live chat had previously
  shown `Transport closed`. Direct `mempalace-mcp`
  protocol testing now succeeds, so the remaining issue is likely stale Codex
  app-server/session transport state rather than MemPalace server startup.
- The repository still has many uncommitted working-tree changes. The fixes are
  installed in the uv-tool runtime, but they are not represented as a clean
  sequence of local commits in this shallow clone.
