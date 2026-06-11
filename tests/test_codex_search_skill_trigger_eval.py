import json
from pathlib import Path

from mempalace.codex_miner import parse_session_file


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".codex-plugin" / "skills" / "codex-search" / "SKILL.md"
PLAYBOOK = ROOT / "mempalace" / "instructions" / "codex-search.md"
PLUGIN = ROOT / ".codex-plugin" / "plugin.json"


def frontmatter(text: str) -> dict[str, str]:
    _, raw, _ = text.split("---", 2)
    out = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        out[key.strip()] = value.strip()
    return out


def write_jsonl(path: Path, events: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def codex_search_tool_call_evidence(session_path: Path) -> dict[str, object]:
    """Evaluate observable tool-call evidence for a session-history answer.

    This is intentionally not an agent harness. It inspects the Codex JSONL
    transcript after the fact and verifies the behavior users can audit: for a
    session-history prompt, the agent called the native MemPalace Codex-search
    playbook path before giving the answer.
    """
    session = parse_session_file(session_path, archived=False)
    user_text = "\n".join(message.text for message in session.messages if message.role == "user")
    prompt_detected = any(
        phrase in user_text.lower()
        for phrase in (
            "related sessions",
            "session history",
            "prior codex work",
            "previous sessions",
        )
    )
    assistant_ordinals = [message.ordinal for message in session.messages if message.role == "assistant"]
    final_answer_ordinal = max(assistant_ordinals) if assistant_ordinals else 10**9
    tool_text = "\n".join(
        message.text for message in session.messages if message.role == "tool" and message.ordinal < final_answer_ordinal
    ).lower()
    required = [
        "mempalace instructions codex-search",
        "mempalace codex status --json",
        "mempalace codex search",
        "mempalace codex read",
    ]
    missing = [needle for needle in required if needle not in tool_text]
    return {
        "prompt_detected": prompt_detected,
        "missing": missing,
        "passed": prompt_detected and not missing,
    }


def test_codex_search_skill_trigger_metadata_covers_session_history_prompts():
    text = SKILL.read_text(encoding="utf-8")
    meta = frontmatter(text)
    trigger_surface = f"{meta['description']} {text}".lower()
    prompts = [
        "find the related sessions for that Chromium chatbot interaction",
        "what happened in all session history about Google Drive to RPC",
        "look up prior Codex work and give me the resume command",
        "which previous sessions changed the VNC security gating",
    ]
    expected_terms = [
        "related sessions",
        "all session history",
        "prior codex work",
        "previous sessions",
        "resume commands",
        "readback",
    ]

    for term in expected_terms:
        assert term in trigger_surface
    assert all(any(word in trigger_surface for word in prompt.lower().split()) for prompt in prompts)


def test_codex_search_skill_delegates_to_native_mempalace_playbook():
    text = SKILL.read_text(encoding="utf-8")
    playbook = PLAYBOOK.read_text(encoding="utf-8")
    plugin = json.loads(PLUGIN.read_text(encoding="utf-8"))

    assert "mempalace instructions codex-search" in text
    assert "mempalace codex status --json" in playbook
    assert "mempalace codex search" in playbook
    assert "mempalace codex read" in playbook
    assert "codex-session-history" in plugin["keywords"]
    assert any("Codex sessions" in prompt for prompt in plugin["interface"]["defaultPrompt"])


def test_codex_session_tool_calls_show_codex_search_playbook_before_answer(tmp_path):
    session_id = "11111111-1111-4111-8111-111111111111"
    session_path = tmp_path / "sessions" / "2026" / "06" / "03" / f"rollout-{session_id}.jsonl"
    write_jsonl(
        session_path,
        [
            {
                "timestamp": "2026-06-03T00:00:00Z",
                "type": "session_meta",
                "payload": {"id": session_id, "timestamp": "2026-06-03T00:00:00Z", "cwd": "/work/mempalace"},
            },
            {
                "timestamp": "2026-06-03T00:00:01Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Find the related sessions for that Chromium chatbot interaction."}],
                },
            },
            {
                "timestamp": "2026-06-03T00:00:02Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": "mempalace instructions codex-search",
                },
            },
            {
                "timestamp": "2026-06-03T00:00:03Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": "mempalace codex status --json",
                },
            },
            {
                "timestamp": "2026-06-03T00:00:04Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": "mempalace codex search 'Chromium chatbot CB.js DevTools' --json --limit 20 --archived any",
                },
            },
            {
                "timestamp": "2026-06-03T00:00:05Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": "mempalace codex read 22222222-2222-4222-8222-222222222222 --json --limit-messages 80",
                },
            },
            {
                "timestamp": "2026-06-03T00:00:06Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "I found the session and read it back with attribution."}],
                },
            },
        ],
    )

    evidence = codex_search_tool_call_evidence(session_path)

    assert evidence == {"prompt_detected": True, "missing": [], "passed": True}


def test_codex_session_tool_call_eval_rejects_answer_without_playbook_tools(tmp_path):
    session_id = "33333333-3333-4333-8333-333333333333"
    session_path = tmp_path / "sessions" / "2026" / "06" / "03" / f"rollout-{session_id}.jsonl"
    write_jsonl(
        session_path,
        [
            {
                "timestamp": "2026-06-03T00:00:00Z",
                "type": "session_meta",
                "payload": {"id": session_id, "timestamp": "2026-06-03T00:00:00Z", "cwd": "/work/mempalace"},
            },
            {
                "timestamp": "2026-06-03T00:00:01Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Search all session history for prior Codex work on VNC."}],
                },
            },
            {
                "timestamp": "2026-06-03T00:00:02Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": "mempalace search 'VNC' --results 5",
                },
            },
            {
                "timestamp": "2026-06-03T00:00:03Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "I answered without the Codex search playbook."}],
                },
            },
        ],
    )

    evidence = codex_search_tool_call_evidence(session_path)

    assert evidence["prompt_detected"] is True
    assert evidence["passed"] is False
    assert evidence["missing"] == [
        "mempalace instructions codex-search",
        "mempalace codex status --json",
        "mempalace codex search",
        "mempalace codex read",
    ]
