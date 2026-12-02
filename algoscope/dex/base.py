from abc import ABC, abstractmethod
from typing import Any


class DexAdapter(ABC):
    name: str

    @abstractmethod
    async def discover_pools(self, since_round: int) -> list[dict[str, Any]]:
        """Return normalized, evidence-backed pool events after since_round."""
        raise NotImplementedError


class NotConfiguredAdapter(DexAdapter):
    """Safe placeholder: never reports fabricated pools or liquidity."""

    def __init__(self, name: str):
        self.name = name

    async def discover_pools(self, since_round: int) -> list[dict[str, Any]]:
        return []
