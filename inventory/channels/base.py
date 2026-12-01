"""The ChannelAdapter interface, its result types and the adapter registry.

The dispatcher, reconciler and order intake only ever talk to this interface;
each storefront is one subclass in its own file.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ChannelError(Exception):
    """Base class for channel problems."""


class AuthError(ChannelError):
    """The channel rejected our credentials; the owner must reconnect."""


class ListingNotFound(ChannelError):
    """The channel has no listing with this SKU."""


class TransientError(ChannelError):
    """Temporary failure (429, 5xx, network) outside a push: retry later."""


@dataclass
class PushResult:
    ok: bool
    retryable: bool = False          # 429 / 5xx / network -> retry; other 4xx -> dead letter
    retry_after: int | None = None   # seconds, when the channel says how long to wait
    error: str | None = None
    status: int | None = None        # HTTP status, for the audit log
    summary: str = ""                # short, secret-free description of the response


@dataclass
class Listing:
    """What an adapter needs to find a product on its channel."""
    sku: str
    external_id: str | None
    external_variant_id: str | None


@dataclass
class OrderLine:
    sku: str
    quantity: int
    unit_price_cents: int | None = None   # what the customer paid each; None = use our price


@dataclass
class ChannelOrder:
    external_id: str
    lines: list[OrderLine] = field(default_factory=list)


class ChannelAdapter(ABC):
    kind: str = ""
    label: str = ""
    requests_per_second: float = 2.0     # read by the shared rate limiter
    supports_fetch: bool = True          # False: the reconciler skips this channel

    def __init__(self, channel, secrets, transport, save_secrets=None):
        """channel: channels row (config already parsed into self.config).
        secrets: dict from the vault. transport: see http.py.
        save_secrets: callback to store refreshed tokens."""
        self.channel = channel
        self.config = channel["config_dict"]
        self.secrets = secrets or {}
        self.transport = transport
        self.save_secrets = save_secrets

    def auth(self):
        """Load or refresh the token; raise AuthError if the owner must reconnect."""
        if not self.secrets:
            raise AuthError("no credentials stored for this channel")

    @abstractmethod
    def resolve_listing(self, sku):
        """Return (external_id, external_variant_id) for a SKU, or raise ListingNotFound."""

    @abstractmethod
    def push_stock(self, listing, qty):
        """Set the channel's available quantity to exactly qty. Returns PushResult."""

    def fetch_stock(self, listings):
        """Return {external_id: qty} for the reconciler."""
        return {}

    # --- incoming orders: push-style channels use webhooks, pull-style poll ---

    def verify_webhook(self, headers, body):
        """True if a webhook request really came from this channel."""
        return False

    def parse_webhook(self, headers, body):
        """Turn a verified webhook body into a ChannelOrder, or None to ignore it."""
        return None

    def poll_orders(self, cursor):
        """Return (orders, new_cursor). Default: this channel doesn't poll."""
        return [], cursor


ADAPTERS: dict[str, type[ChannelAdapter]] = {}


def register(cls):
    ADAPTERS[cls.kind] = cls
    return cls


def check_response(response):
    """For lookups: raise AuthError / TransientError for statuses that aren't about the data."""
    if response.status in (401, 403):
        raise AuthError(f"HTTP {response.status}: channel rejected the token")
    if response.status == 429 or response.status >= 500 or response.status == 0:
        raise TransientError(f"HTTP {response.status}: {response.error_text()}")


def result_from_response(response, summary=""):
    """Map an HTTP response to a PushResult using the retry rules in the design doc."""
    status = response.status
    if 200 <= status < 300:
        return PushResult(ok=True, status=status, summary=summary or f"HTTP {status}")
    if status in (401, 403):
        raise AuthError(f"HTTP {status}: channel rejected the token")
    retry_after = response.headers.get("Retry-After")
    retryable = status == 429 or status >= 500 or status == 0
    return PushResult(
        ok=False,
        retryable=retryable,
        retry_after=int(retry_after) if retry_after and retry_after.isdigit() else None,
        error=f"HTTP {status}: {response.error_text()}",
        status=status,
        summary=summary or f"HTTP {status}",
    )
