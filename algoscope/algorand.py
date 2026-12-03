from typing import Any
import httpx


class AlgorandIndexer:
    def __init__(self, base_url: str, token: str = "", timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.headers = {"X-Indexer-API-Token": token} if token else {}
        self.timeout = timeout

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            response = await client.get(f"{self.base_url}{path}", params=params)
            response.raise_for_status()
            return response.json()

    async def get_application(self, app_id: int) -> dict[str, Any]:
        """Fetch an application record, including its creation round."""
        payload = await self._get(f"/v2/applications/{app_id}")
        application = payload.get("application")
        if not application:
            raise ValueError(f"Application {app_id} was not found by the configured Indexer")
        return application

    async def _paginate_transactions(self, path: str, params: dict[str, Any],
                                     max_pages: int = 100) -> list[dict[str, Any]]:
        transactions: list[dict[str, Any]] = []
        next_token = None
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            for _ in range(max_pages):
                page_params = dict(params)
                if next_token:
                    page_params["next"] = next_token
                response = await client.get(f"{self.base_url}{path}", params=page_params)
                response.raise_for_status()
                payload = response.json()
                transactions.extend(payload.get("transactions", []))
                next_token = payload.get("next-token")
                if not next_token:
                    return transactions
        raise RuntimeError(f"Indexer transaction pagination exceeded {max_pages} pages for {path}")

    async def get_application_transactions(self, app_id: int, min_round: int,
                                           limit: int = 1000) -> list[dict[str, Any]]:
        """Fetch confirmed transactions that directly call an application, following pagination."""
        return await self._paginate_transactions(
            "/v2/transactions",
            {"application-id": int(app_id), "min-round": max(0, int(min_round)),
             "limit": min(1000, max(1, int(limit)))},
        )

    async def get_account_transactions(self, address: str, min_round: int,
                                       limit: int = 1000) -> list[dict[str, Any]]:
        """Fetch confirmed transactions involving an account, including pool input transfers."""
        return await self._paginate_transactions(
            f"/v2/accounts/{address}/transactions",
            {"min-round": max(0, int(min_round)), "limit": min(1000, max(1, int(limit)))},
        )

    async def get_asset(self, asset_id: int) -> dict[str, Any]:
        payload = await self._get(f"/v2/assets/{asset_id}")
        asset = payload.get("asset")
        if not asset:
            raise ValueError(f"ASA {asset_id} was not found by the configured Indexer")
        return asset

    async def get_asset_balances(self, asset_id: int, limit: int = 1000) -> list[dict[str, Any]]:
        """Fetch one page of non-zero balances. Results may be incomplete when paginated."""
        payload = await self._get(
            f"/v2/assets/{asset_id}/balances",
            params={"limit": min(1000, limit), "currency-greater-than": 0},
        )
        return payload.get("balances", [])

    async def get_latest_asset_id(self) -> int:
        """Find the latest created ASA from recent asset-config transactions."""
        next_token = None
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            for _ in range(20):
                params: dict[str, Any] = {"tx-type": "acfg", "limit": 1000}
                if next_token:
                    params["next"] = next_token
                response = await client.get(f"{self.base_url}/v2/transactions", params=params)
                response.raise_for_status()
                payload = response.json()
                for txn in payload.get("transactions", []):
                    created_id = txn.get("created-asset-index")
                    if created_id:
                        return int(created_id)
                next_token = payload.get("next-token")
                if not next_token:
                    break
        raise RuntimeError("Could not determine the latest ASA creation from Indexer transactions")

    async def get_new_assets(self, min_asset_id: int, limit: int = 1000) -> tuple[list[dict[str, Any]], int]:
        """Fetch all indexed ASAs from min_asset_id onward, following Indexer pagination."""
        assets: list[dict[str, Any]] = []
        highest = min_asset_id - 1
        next_token = None
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            while True:
                params: dict[str, Any] = {"min-id": min_asset_id, "limit": min(1000, limit)}
                if next_token:
                    params["next"] = next_token
                response = await client.get(f"{self.base_url}/v2/assets", params=params)
                response.raise_for_status()
                payload = response.json()
                page = payload.get("assets", [])
                assets.extend(page)
                highest = max(highest, max((int(asset.get("index", 0)) for asset in page), default=highest))
                next_token = payload.get("next-token")
                if not next_token or not page:
                    break
        return assets, highest


    async def get_accounts_opted_in_to_app(self, app_id: int, max_pages: int = 100) -> list[dict[str, Any]]:
        """Return all accounts carrying local state for an application, following pagination."""
        accounts: list[dict[str, Any]] = []
        next_token = None
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers) as client:
            for _ in range(max(1, int(max_pages))):
                params: dict[str, Any] = {
                    "application-id": int(app_id),
                    "limit": 1000,
                    "exclude": "all",
                }
                if next_token:
                    params["next"] = next_token
                response = await client.get(f"{self.base_url}/v2/accounts", params=params)
                response.raise_for_status()
                payload = response.json()
                accounts.extend(payload.get("accounts", []))
                next_token = payload.get("next-token")
                if not next_token:
                    return accounts
        raise RuntimeError(
            f"Indexer account pagination exceeded {max_pages} pages for application {app_id}"
        )
