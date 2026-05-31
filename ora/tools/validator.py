import httpx

from ora.config import settings
from ora.tools.registry import TOOL_HANDLERS

_SSV_API = "https://api.ssv.network/api/v4/mainnet"


def get_validator_performance(validator_pubkey: str, epoch_count: int = 5) -> str:
    if not settings.beacon_api_url:
        return "beacon_api_url not configured — set ORA_BEACON_API_URL"

    url = f"{settings.beacon_api_url}/eth/v1/beacon/states/head/validators/{validator_pubkey}"
    try:
        with httpx.Client(timeout=10) as c:
            r = c.get(url)
            if r.status_code == 404:
                return f"validator not found: {validator_pubkey}"
            r.raise_for_status()
            data = r.json()
    except httpx.ConnectError:
        return f"beacon API unreachable at {settings.beacon_api_url}"
    except httpx.HTTPStatusError as e:
        return f"beacon API error {e.response.status_code}: {e.response.text[:200]}"

    v = data.get("data", {})
    status = v.get("status", "unknown")
    balance_gwei = int(v.get("balance", 0))
    balance_eth = balance_gwei / 1e9
    validator_data = v.get("validator", {})
    activation_epoch = validator_data.get("activation_epoch", "unknown")
    slashed = validator_data.get("slashed", False)

    return (
        f"validator={validator_pubkey[:12]}... status={status} "
        f"balance={balance_eth:.4f}ETH activation_epoch={activation_epoch} "
        f"slashed={slashed}"
    )


def get_ssv_cluster_status(owner_address: str) -> str:
    url = f"{_SSV_API}/clusters/owner/{owner_address}"
    try:
        with httpx.Client(timeout=10) as c:
            r = c.get(url)
            r.raise_for_status()
            data = r.json()
    except httpx.ConnectError:
        return "SSV API unreachable at api.ssv.network"
    except httpx.HTTPStatusError as e:
        return f"SSV API error {e.response.status_code}: {e.response.text[:200]}"

    clusters = data.get("clusters", [])
    if not clusters:
        return f"no SSV clusters found for address {owner_address}"

    lines: list[str] = []
    for cl in clusters[:5]:
        cluster_id = cl.get("id", "?")
        operators = cl.get("operators", [])
        op_ids = ",".join(str(o) for o in operators[:8])
        validator_count = cl.get("validator_count", 0)
        liquidated = cl.get("isLiquidated", False)
        balance = cl.get("balance", "?")
        lines.append(
            f"cluster={cluster_id} operators=[{op_ids}] validators={validator_count} "
            f"liquidated={liquidated} balance={balance}"
        )

    return "\n".join(lines)


def check_operator_health(operator_id: str) -> str:
    url = f"{_SSV_API}/operators/{operator_id}"
    try:
        with httpx.Client(timeout=10) as c:
            r = c.get(url)
            if r.status_code == 404:
                return f"operator not found: {operator_id}"
            r.raise_for_status()
            data = r.json()
    except httpx.ConnectError:
        return "SSV API unreachable at api.ssv.network"
    except httpx.HTTPStatusError as e:
        return f"SSV API error {e.response.status_code}: {e.response.text[:200]}"

    name = data.get("name", "unknown")
    is_active = data.get("is_active", False)
    status = "active" if is_active else "inactive"
    validators_count = data.get("validators_count", 0)
    perf_24h = data.get("performance", {}).get("24h", "?")

    return (
        f"operator={operator_id} name={name} status={status} "
        f"validators={validators_count} performance_24h={perf_24h}%"
    )


TOOL_HANDLERS["get_validator_performance"] = get_validator_performance
TOOL_HANDLERS["get_ssv_cluster_status"] = get_ssv_cluster_status
TOOL_HANDLERS["check_operator_health"] = check_operator_health
