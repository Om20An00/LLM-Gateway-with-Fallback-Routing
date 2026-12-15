from __future__ import annotations

from app.providers.base import Provider


class ProviderRegistry:
    def __init__(self, providers: dict[str, Provider]):
        self.providers = providers

    def __contains__(self, name: str) -> bool:
        return name in self.providers

    def get(self, name: str) -> Provider:
        return self.providers[name]

    def names(self) -> list[str]:
        return list(self.providers)

    def providers_for_model(self, model: str) -> list[str]:
        return [n for n, p in self.providers.items() if model in p.models]

    def price(self, provider: str, model: str) -> tuple[float, float]:
        return self.providers[provider].price(model)

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.aclose()
