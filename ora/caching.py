"""Prompt-caching helpers shared by the agentic tool loops.

The triage agent and remediation planner both run multi-iteration tool loops.
Static prefixes (system prompt + tool definitions) are cached once. The growing
conversation — assistant tool_use turns and (often large) tool_result blocks —
is the part that otherwise gets reprocessed in full on every iteration.

`mark_rolling_cache` places a single ephemeral cache breakpoint on the last
content block of the conversation before each API call. The longest previously
cached prefix is reused automatically, so each iteration reads the prior turns
from cache and only writes the newest delta. We clear any earlier message-level
breakpoint first so we never exceed Anthropic's 4-breakpoint limit (system and
tools already account for two of them).
"""


def mark_rolling_cache(messages: list[dict]) -> None:
    """Move the rolling conversation cache breakpoint to the last message.

    Only dict content blocks (tool_result blocks we construct) are touched;
    assistant turns come back as SDK objects and are left untouched.
    """
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    block.pop("cache_control", None)

    last = messages[-1].get("content")
    if isinstance(last, list) and last and isinstance(last[-1], dict):
        last[-1]["cache_control"] = {"type": "ephemeral"}
