from typing import Any


def assess_asset(report: dict[str, Any]) -> list[str]:
    """Return evidence-based flags, not a prediction or guarantee of safety."""
    flags: list[str] = []
    if report.get("manager") not in ("None / renounced", "", None):
        flags.append("Manager authority is active")
    if report.get("freeze") not in ("None / renounced", "", None):
        flags.append("Freeze authority is active")
    if report.get("clawback") not in ("None / renounced", "", None):
        flags.append("Clawback authority is active")
    concentration = report.get("top_holder_concentration_page")
    if concentration is not None and concentration >= 50:
        flags.append("Top holders in observed page control at least 50% of observed balances")
    if report.get("holder_page_count", 0) >= report.get("holder_page_limit", 1000):
        flags.append("Holder balance page may be truncated; concentration is incomplete")
    if not flags:
        flags.append("No configured warning flags detected; this is not a safety certification")
    return flags
