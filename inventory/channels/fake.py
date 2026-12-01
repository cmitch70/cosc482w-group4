"""In-memory channel for unit tests: no HTTP at all.

Tests set FakeChannel.next_results to script failures, e.g. [PushResult(ok=False, retryable=True)].
"""

from .base import AuthError, ChannelAdapter, ListingNotFound, PushResult, register


@register
class FakeChannel(ChannelAdapter):
    kind = "fake"
    label = "Fake (tests)"
    requests_per_second = 1000.0

    stock: dict = {}            # (channel_id, sku) -> qty
    missing_skus: set = set()
    next_results: list = []     # scripted PushResults (or AuthError instances), used first
    pushes: list = []           # (channel_id, sku, qty) log

    @classmethod
    def reset(cls):
        cls.stock, cls.missing_skus, cls.next_results, cls.pushes = {}, set(), [], []

    def resolve_listing(self, sku):
        if sku in self.missing_skus:
            raise ListingNotFound(f"no fake listing with SKU {sku}")
        return f"fake-{sku}", None

    def push_stock(self, listing, qty):
        if self.next_results:
            result = self.next_results.pop(0)
            if isinstance(result, AuthError):
                raise result
            if not result.ok:
                return result
        self.stock[(self.channel["id"], listing.sku)] = qty
        self.pushes.append((self.channel["id"], listing.sku, qty))
        return PushResult(ok=True, status=200, summary=f"fake set {listing.sku} -> {qty}")

    def fetch_stock(self, listings):
        return {l.external_id: self.stock[(self.channel["id"], l.sku)]
                for l in listings if (self.channel["id"], l.sku) in self.stock}
