"""The owner's own website. We define the contract:

POST <config.url>  body {"sku": "...", "qty": 7, "sent_at": 1700000000}
headers X-Inventory-Timestamp: <unix seconds>
        X-Inventory-Signature: hex HMAC-SHA256(secret, "<timestamp>.<body>")

The site recomputes the signature to reject forgeries, and rejects old
timestamps to stop replays. It must answer 2xx.
"""

import hashlib
import hmac
import json
import time

from .base import ChannelAdapter, register, result_from_response


def sign(secret, timestamp, body):
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


@register
class CustomSiteAdapter(ChannelAdapter):
    kind = "custom"
    label = "Custom site"
    requests_per_second = 5.0
    supports_fetch = False   # the contract is push-only

    def resolve_listing(self, sku):
        return sku, None     # the site keys on our SKU

    def push_stock(self, listing, qty):
        now = int(time.time())
        body = json.dumps({"sku": listing.sku, "qty": qty, "sent_at": now}).encode()
        response = self.transport.request(
            "POST", self.config["url"], data=body,
            headers={"Content-Type": "application/json",
                     "X-Inventory-Timestamp": str(now),
                     "X-Inventory-Signature": sign(self.secrets["signing_secret"], now, body)},
        )
        return result_from_response(response, f"POST {listing.sku} -> {qty}: HTTP {response.status}")
