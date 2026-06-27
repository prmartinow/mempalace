---
name: codex-search
description: Search mined OpenAI Codex session history in MemPalace with coverage checks, exact evidence lookup, session inventory filters, readback, and attribution.
allowed-tools: Bash, Read
---

# MemPalace Codex Session Search

## Development History

Use this section when the user asks how MemPalace was adapted for Codex, which sessions worked on MemPalace, or why the current Codex-history workflow behaves the way it does.

MemPalace started here as a searchable memory palace with MCP tools and a CLI, then gained a native Codex session-history layer. The Codex layer was built after comparing existing session-history tools, then folded into MemPalace so agents could use one system for semantic recall, exact session inventory, readback, attribution, and scheduled indexing. Later sessions tested the design with golden queries, reviewed the architecture, adapted the workflow to RPC and Mac environments, and fixed readback/search edge cases from forked Codex rollout files. The current `Build rpc and mempalace awareness` session is the live history/index update pass and should be read for the latest Mac/RPC install comparison and skill-sync state.

When reconstructing MemPalace development history, start from the session index below, then run `mempalace codex read <session-id> --json --limit-messages 80` for the relevant entries before answering.

## Session Index

High-signal sessions for MemPalace and Codex-history development:

| Session | Title | Why it matters |
|---|---|---|
| `019e60c3-0c45-74f1-b0f2-0b384b96bb22` | Create codex search skill | Original Codex session-history search work. Compared existing tools, cloned/reviewed related repos, and shaped the MemPalace-native `codex search/list/read/status` approach. |
| `019e63e3-e9d6-70f1-9d2b-600d331c9ba7` | Check Mempalace status | First installed-MemPalace health check. Verified MCP tools, CLI status, semantic search, drawer counts, and the initial empty KG state. |
| `019e665a-2b70-7d41-b6e3-d69aac9a160d` | Search ClickHouse recording sessions | Early practical use of the Codex-search skill plus MemPalace plugin for real session recovery. |
| `019e8af3-0467-74c1-8bb9-79dbbf7cb12f` | Research MemPalace QA scenarios | QA design pass. Produced golden-query and test-matrix expectations for coverage, exact search, broad recall, readback attribution, filters, archives, moved sources, and scheduled indexing. |
| `019e8b04-4828-7531-9033-1b7c3d24dc9e` | Review codex-MemPalace merge | Architecture review of the Codex-search and MemPalace merge. Use for design rationale, tradeoffs, and review findings. |
| `019e81a1-c6ac-7cd1-bb2d-baf59cbe54d1` | Update RPC environment skills | Demonstrates MemPalace-driven environment recovery: used session history to build/update RPC environment knowledge and skill routing. |
| `019ec5aa-5005-7bc1-b418-317c259923b7` | MemPalace Chatbot CLI history and model fallback | Example of using MemPalace to recover prior Chatbot CLI lineage, then combining session evidence with repo inspection. |
| `019f028d-756d-7ed1-9174-51d2e3429dc9` | Search MemPalace indexing history | June 2026 indexing/history investigation. Useful for cross-machine indexing behavior and Mac/RPC environment comparison. |
| `019f02ac-25a0-7580-8659-d5374e73f7a3` | Unify agent state across machines | Long cross-machine/session-state work. Exposed compound/forked rollout ID behavior and current Mac/RPC MemPalace divergence. |
| `019f0670-3cf9-7a61-8c1b-e290c5485df6` | Build rpc and mempalace awareness | Current session. Direct comparison of Mac and RPC MemPalace installs, readback/search divergence analysis, and history/session-index sync across RPC and Mac skill copies. |

Use broader searches when these do not cover the question:

```bash
mempalace codex search "MemPalace development history codex search skill architecture QA status plugin cache" --json --limit 20 --archived any
mempalace codex search "mempalace integration adaptation environment Mac RPC install Chroma plugin cache" --json --limit 20 --archived any
```

## Search Behavior

`mempalace codex search` now uses Codex exact/keyword candidates plus supplemental semantic candidates from the normal MemPalace search path for the `codex/session-history` wing and room. Treat it as the primary session-history search command. Use standalone `mempalace search ... --wing codex --room session-history` only when you want an independent broad-recall cross-check or need to debug search ranking.

Exact UUID searches are filename-first and skip semantic expansion, so `mempalace codex search <uuid>` should return the canonical rollout quickly without unrelated semantic tail results. Literal phrase matches are also preferred before noisy token FTS candidates, which matters for exact user-message recovery in long Codex histories.

`mempalace codex read` remains deterministic: it resolves a session id or JSONL path and reparses the raw Codex rollout file. Do not make readback depend on semantic ranking.

## Readback Fallback

If `mempalace codex read <session-id>` reports `Codex session not found in MemPalace` even though a search result, resume command, or raw path points to that session, do not assume the session is absent. Check the raw Codex JSONL directly:

```bash
rg -n "<session-id>" ~/.codex/sessions
jq -r 'select(.type=="session_meta") | .payload.session_id' <matching-rollout.jsonl>
```

Forked or compound Codex rollout files can contain both the fork session id and the parent session id. Current MemPalace Codex search/read paths preserve the UUID from the rollout filename as canonical and exact UUID search falls back to matching raw rollout filenames. If readback still fails, treat it as a stale index or missing source-file problem: verify the raw JSONL, refresh the Codex history index, then note any remaining readback limitation in the answer.

Run the following command and follow the returned playbook step by step:

```bash
mempalace instructions codex-search
```
