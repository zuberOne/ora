from ora.tools.registry import TOOL_HANDLERS


def query_loki(logql: str, duration: str = "15m", limit: int = 50) -> str:
    return "tool not yet implemented in this version"


TOOL_HANDLERS["query_loki"] = query_loki
