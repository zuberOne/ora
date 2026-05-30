from ora.tools.registry import TOOL_HANDLERS


def recent_deploys(app: str, since: str = "24h") -> str:
    return "tool not yet implemented in this version"


TOOL_HANDLERS["recent_deploys"] = recent_deploys
