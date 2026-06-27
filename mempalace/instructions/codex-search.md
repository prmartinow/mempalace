# MemPalace Codex Session Search Playbook

Use this playbook when the user asks about prior Codex work, session history,
old decisions, commands that were run, files that were changed, services that
were started, or "what happened" across Codex conversations.

The goal is not just to find a plausible memory. The goal is to recover
evidence from the right session and report it with enough attribution that the
user can resume or verify the work.

## 1. Check Coverage First

Start with the indexed Codex coverage:

    mempalace codex status --json

If coverage looks stale or missing, refresh the Codex history index:

    mempalace mine ~/.codex --mode codex --wing codex --room session-history --archived any --max-chunks-per-file 0

Then rerun:

    mempalace codex status --json

For scheduled setups, also check the indexing timer/logs:

    systemctl --user status codex-memory-index.timer codex-memory-index.service --no-pager
    tail -n 120 ~/.mempalace/logs/codex-memory-index-latest.log

## 2. Start Broad, Then Narrow

Start with Codex-specific search. It unions Codex exact/keyword candidates
with supplemental semantic candidates from the normal MemPalace search path for
`codex/session-history`, then maps hits back to readback-ready Codex sessions.
Exact UUID searches stay filename-first and skip semantic expansion. Exact
literal phrases are preferred before noisy token FTS candidates.

Primary session-history search:

    mempalace codex search "Google Drive RPC rclone mirror" --json --limit 20 --archived any

Standalone broad semantic/hybrid recall remains useful as an independent
cross-check when the query is broad, ranking looks suspicious, or you are
debugging search behavior:

    mempalace search "older Google Drive migration to RPC" --wing codex --room session-history --results 20

Do not stop at the first plausible hit if the query is broad. Newer long
sessions can dominate because they repeat the same words many times.

## 3. Search The Session Inventory

When the user asks about "all session history" or across titles, inspect the
session inventory too:

    mempalace codex list --json --limit 50 --archived any

Useful filters:

    mempalace codex list --json --project carbon --limit 50
    mempalace codex list --json --since 2026-04-01 --until 2026-04-30 --limit 50
    mempalace codex list --json --archived only --limit 50

Use titles, cwd/project paths, dates, and resume commands from this inventory
to shape better searches.

## 4. Expand The Query

If broad terms do not find the right session, search for concrete artifacts.
For each candidate topic, derive alternate queries from:

- exact path names: `/path/to/archive`, `/path/to/usb`, `/path/to/project/...`
- service/unit names: `rclone-gdrive-mirror.service`
- command names: `rclone copy`, `rsync`, `docker compose`, `systemctl`
- repo/project names: `carbon-upstream-v1`, `nextcloud-rpc`
- generated log/report names
- error text: `203/EXEC`, `object not found`, `database is locked`
- user-facing names: thread titles, product names, file/folder names
- aliases and typos: `gdrive`, `Google Drive`, `Takeout`, `arSync`, `rsync`

Example:

    mempalace codex search "Google Drive to RPC node" --json --limit 20
    mempalace codex search "rclone-gdrive-mirror.service" --json --limit 20
    mempalace codex search "gdrive-mirror" --json --limit 20
    mempalace codex search "gdrive-my-macbook-pro" --json --limit 20
    mempalace codex search "gdrive-usb-devices-sd-cards" --json --limit 20

## 5. Use Filters Deliberately

Limit by role when the user likely supplied the exact requirement:

    mempalace codex search "proceed with the next phase" --role user --json --limit 20

Limit by project/cwd when you know the work area:

    mempalace codex search "clickhouse architecture" --project carbon-upstream-v1 --json --limit 20

Limit by date when the user says "older", "last week", "April", or gives a
handoff date:

    mempalace codex search "rclone Google Drive" --since 2026-04-01 --until 2026-04-30 --json --limit 20

Include archived sessions unless the user explicitly wants active sessions:

    --archived any

## 6. Read Back Evidence

Once a candidate session appears, read it before answering:

    mempalace codex read <session-id> --json --limit-messages 80

If the important hit is deep in a long session, use the `file_path`,
`message_ordinal`, and snippets from `mempalace codex search --json` to inspect
the source session around the matching message. Prefer structured JSONL parsing
over ad hoc string scraping when possible.

When reporting, include:

- session id
- title/thread name
- source JSONL path
- resume command
- relevant message ordinals or timestamps when available
- exact command/path/service names found

## 7. Compare Competing Hits

If multiple sessions match, rank them by evidence, not just score:

- Does the title/cwd match the user's target?
- Does the session contain the actual command or only later references?
- Is it the original work, a continuation, a handoff, or a later audit?
- Are there final results, exit codes, counts, or verification reports?
- Are there older and newer sessions with the same vocabulary?

For user questions about history, it is often useful to distinguish:

- original setup/migration session
- later continuation session
- later audit/verification session
- current machine state

## 8. Answer Conservatively

Separate confirmed facts from likely interpretation.

Good answer shape:

- "I found the original session..."
- "This later session only references the earlier work..."
- "The verified result was..."
- "This part failed or was stopped..."
- "The resume command is..."

Do not claim a migration, deletion, restore, or format succeeded unless the
session evidence includes a completion marker, exit code, checksum, explicit
final answer, or equivalent verification.

## 9. When Search Is Not Enough

If MemPalace search finds weak or conflicting evidence:

1. Run more artifact-name searches.
2. Use `mempalace codex list` with date/project filters.
3. Read the source JSONL directly from the `file_path` returned by search.
4. State the residual uncertainty in the answer.
5. If a durable result is important, add or update a curated summary/diary/KG
   entry so future natural-language searches find the topic by intent.

## 10. Minimum Verification Before Final Answer

Before answering a session-history question, make sure you have at least one of:

- a relevant `mempalace codex search --json` hit plus readback from that session
- a relevant `mempalace search` hit plus Codex session readback
- a session inventory hit plus source JSONL evidence

If you only have snippets, say that the answer is snippet-based and incomplete.
