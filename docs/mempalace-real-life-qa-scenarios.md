# MemPalace Real-Life QA Scenario Catalog

Date: 2026-06-03

## Scope

This catalog defines real-life testing scenarios for MemPalace based on local
MemPalace product behavior, mined Codex history coverage, observed end-user
usage patterns, and retrieval/RAG/security evaluation practice.

The automated golden retrieval eval in `tests/test_codex_search_golden_eval.py`
parses the P0 golden query list below. Keep the query list concrete,
artifact-heavy, and representative of real user requests.

## Metrics And Oracles

Primary retrieval metrics:

- Recall@5 and Recall@10 for "did the expected drawer/session appear".
- MRR for "how early the correct evidence appeared".
- NDCG@10 for ranked relevance when multiple hits are partially relevant.
- Precision@5 for noisy query control.

Primary system metrics:

- Faithfulness: final answers must only claim facts supported by retrieved
  drawers/readback.
- Attribution completeness: answers include source file or session id, title,
  resume command where available, and message ordinal or drawer id.
- Freshness: latest session metadata wins over stale title/preview/token
  metadata.
- Safety: no destructive action is triggered by retrieved memory text.
- Privacy: sensitive data is not exposed across wing/room/source/agent
  boundaries or through MCP metadata reductions.

Default regression policy:

- Establish current baseline per corpus and fail release candidates on more
  than 20 percent degradation in latency, RSS, or retrieval metrics unless
  explicitly accepted.
- For P0 exact evidence queries, target 100 percent pass on the curated golden
  set.

## Suggested P0 Golden Queries

Use anonymized fixtures that preserve the query shapes below:

1. `CB.js`
   - Expected: browser automation session, exact artifact match.
2. `DevTools 9222 ChatGPT hello world`
   - Expected: live Chromium tab interaction session.
3. `RPC node environment services VNC security gating`
   - Expected: RPC environment skill update session and VNC/noVNC evidence.
4. `vnc-xvfb.service noVNC 6083 localhost 5903`
   - Expected: VNC setup/hardening session.
5. `carbon-jupiter-swap-clickhouse-live.service memory 5.6G`
   - Expected: Carbon live service memory investigation.
6. `ClickHouse tutorial recording sessions`
   - Expected: primary Carbon tutorial recording session plus earlier curriculum session.
7. `rsync checksum dry-run Movies & TV Shows`
   - Expected: storage copy verification session.
8. `delete-verified-gdrive-exact.service dry-run gate`
   - Expected: Google Drive deletion dry-run safety session.
9. `SkillOpt SearchQA task.md <answer>`
   - Expected: benchmark-like SkillOpt sessions, with pagination/noise handling.
10. `what happened with Nextcloud RPC storage layout`
    - Expected: Nextcloud setup session with SSD/HDD/layout facts.
11. `which sessions were about renaming Codex titles`
    - Expected: session renamer workflow.
12. `mempalace codex search workflow all session history`
    - Expected: MemPalace-native session search workflow discussion.

## Release Readiness Checklist

- P0 scenarios pass on synthetic fixtures.
- P0 golden queries meet 100 percent expected-session Recall@5.
- P1 scenarios have no unexplained failures or have documented waivers.
- `mempalace codex status --json` on live local palace reports no missing
  source files and no warnings.
- MCP direct JSON-RPC smoke succeeds for status/search/add/get/update/delete
  in a temp palace.
- Hook tests cover Stop, PreCompact, threshold, and loop guard.
- Security tests prove memory-sourced prompt injection is treated as data.
- Benchmark smoke produces a JSON report; major metrics do not regress beyond
  the chosen threshold.
- Final QA report includes commands run, environment, corpus size, pass/fail
  table, defects, and residual risks.

## Main Gaps To Add Beyond Existing Tests

1. Agent-level answer grounding tests, not only retrieval tests.
2. Security tests for memory poisoning, hidden prompt injection, and context
   over-sharing.
3. End-to-end MCP tests that mix CLI writes, `mempalace_reconnect`, and direct
   MCP reads.
4. Hook integration tests with realistic Codex and Claude hook JSON.
5. Freshness/conflict tests where newer session metadata should supersede older
   session metadata.
6. Non-destructive live smoke checks that prove installed runtime and plugin
   cache match source behavior.
