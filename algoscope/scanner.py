from decimal import Decimal
from typing import Any

from .algorand import AlgorandIndexer


def _units(amount: int, decimals: int) -> str:
    value = Decimal(amount).scaleb(-decimals)
    return f"{value:,.{min(decimals, 8)}f}"


class AssetScanner:
    def __init__(self, indexer: AlgorandIndexer, holder_limit: int = 10, balance_page_limit: int = 1000):
        self.indexer = indexer
        self.holder_limit = holder_limit
        self.balance_page_limit = min(1000, max(1, balance_page_limit))

    async def scan(self, asset_id: int) -> dict[str, Any]:
        asset = await self.indexer.get_asset(asset_id)
        params = asset.get("params", {})
        decimals = int(params.get("decimals", 0))
        total = int(params.get("total", 0))
        balances = await self.indexer.get_asset_balances(asset_id, self.balance_page_limit)
        balances_sorted = sorted(balances, key=lambda item: int(item.get("amount", 0)), reverse=True)
        observed_total = sum(int(item.get("amount", 0)) for item in balances)
        top = balances_sorted[: self.holder_limit]
        top_amount = sum(int(item.get("amount", 0)) for item in top)
        return {
            "asset_id": int(asset.get("index", asset_id)),
            "name": params.get("name") or "Unknown",
            "unit_name": params.get("unit-name") or "—",
            "url": params.get("url") or "—",
            "decimals": decimals,
            "total_raw": total,
            "total": _units(total, decimals),
            "creator": params.get("creator") or "Unknown",
            "manager": params.get("manager") or "None / renounced",
            "reserve": params.get("reserve") or "None",
            "freeze": params.get("freeze") or "None",
            "clawback": params.get("clawback") or "None",
            "default_frozen": params.get("default-frozen", False),
            "holder_page_count": len(balances),
            "holder_page_limit": self.balance_page_limit,
            "observed_balance_total": _units(observed_total, decimals),
            "top_holder_concentration_page": (top_amount / observed_total * 100) if observed_total else None,
            "top_holders": [
                {
                    "address": item.get("address", ""),
                    "amount": _units(int(item.get("amount", 0)), decimals),
                    "percentage_of_observed": int(item.get("amount", 0)) / observed_total * 100 if observed_total else 0,
                }
                for item in top
            ],
            "holder_data_note": (
                "Holder figures represent one Indexer balance page only; this is not a complete "
                "holder count or full-supply concentration calculation."
            ),
        }
