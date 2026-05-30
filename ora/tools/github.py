from ora.tools.registry import TOOL_HANDLERS


def recent_commits(repo: str, since: str, branch: str = "main") -> str:
    return "tool not yet implemented in this version"


TOOL_HANDLERS["recent_commits"] = recent_commits
