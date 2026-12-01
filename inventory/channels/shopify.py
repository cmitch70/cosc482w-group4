"""Shopify, through the GraphQL Admin API.

config: {"api_base": "https://<shop>.myshopify.com", "location_id": "gid://shopify/Location/..."}
secrets: {"access_token": "...", "webhook_secret": "..."}

Stock lives on an InventoryItem at a Location, so a listing's external_id is the
InventoryItem gid and external_variant_id the ProductVariant gid.
Orders arrive by the orders/create webhook, signed with HMAC-SHA256.
"""

import base64
import hashlib
import hmac
import json

from .base import (
    ChannelAdapter, ChannelOrder, ListingNotFound, OrderLine, PushResult,
    check_response, register, result_from_response,
)

API_VERSION = "2025-07"

FIND_VARIANT = """
query FindVariant($q: String!) {
  productVariants(first: 1, query: $q) {
    edges { node { id sku inventoryItem { id } } }
  }
}"""

SET_QUANTITY = """
mutation SetQuantity($input: InventorySetQuantitiesInput!) {
  inventorySetQuantities(input: $input) {
    userErrors { field message }
  }
}"""

FETCH_LEVELS = """
query Levels($ids: [ID!]!, $location: ID!) {
  nodes(ids: $ids) {
    ... on InventoryItem {
      id
      inventoryLevel(locationId: $location) { quantities(names: ["available"]) { name quantity } }
    }
  }
}"""


@register
class ShopifyAdapter(ChannelAdapter):
    kind = "shopify"
    label = "Shopify"
    requests_per_second = 2.0   # Shopify's limit is cost-based; 2/s stays well inside it

    def _graphql(self, query, variables):
        url = f"{self.config['api_base']}/admin/api/{API_VERSION}/graphql.json"
        return self.transport.request(
            "POST", url,
            headers={"X-Shopify-Access-Token": self.secrets.get("access_token", ""),
                     "Content-Type": "application/json"},
            json_body={"query": query, "variables": variables},
        )

    @staticmethod
    def _throttled(body):
        return any(e.get("extensions", {}).get("code") == "THROTTLED"
                   for e in body.get("errors") or [])

    def resolve_listing(self, sku):
        response = self._graphql(FIND_VARIANT, {"q": f"sku:{sku}"})
        check_response(response)
        edges = response.json().get("data", {}).get("productVariants", {}).get("edges", [])
        if response.status != 200 or not edges:
            raise ListingNotFound(f"no Shopify variant with SKU {sku}")
        node = edges[0]["node"]
        return node["inventoryItem"]["id"], node["id"]

    def push_stock(self, listing, qty):
        response = self._graphql(SET_QUANTITY, {"input": {
            "name": "available",
            "reason": "correction",
            "ignoreCompareQuantity": True,
            "quantities": [{
                "inventoryItemId": listing.external_id,
                "locationId": self.config["location_id"],
                "quantity": qty,
            }],
        }})
        summary = f"inventorySetQuantities {listing.sku} -> {qty}: HTTP {response.status}"
        if response.status != 200:
            return result_from_response(response, summary)
        body = response.json()
        # GraphQL reports most problems inside a 200 response.
        if self._throttled(body):
            return PushResult(ok=False, retryable=True, retry_after=2,
                              error="Shopify throttled the request", status=200, summary=summary)
        if body.get("errors"):
            return PushResult(ok=False, error=f"GraphQL error: {body['errors'][0].get('message')}",
                              status=200, summary=summary)
        user_errors = body.get("data", {}).get("inventorySetQuantities", {}).get("userErrors") or []
        if user_errors:
            return PushResult(ok=False, error=f"Shopify refused: {user_errors[0].get('message')}",
                              status=200, summary=summary)
        return PushResult(ok=True, status=200, summary=summary)

    def fetch_stock(self, listings):
        ids = [l.external_id for l in listings if l.external_id]
        if not ids:
            return {}
        response = self._graphql(FETCH_LEVELS, {"ids": ids, "location": self.config["location_id"]})
        check_response(response)
        found = {}
        for node in response.json().get("data", {}).get("nodes") or []:
            level = (node or {}).get("inventoryLevel") or {}
            for q in level.get("quantities") or []:
                if q.get("name") == "available":
                    found[node["id"]] = q["quantity"]
        return found

    def verify_webhook(self, headers, body):
        secret = self.secrets.get("webhook_secret")
        sent = headers.get("X-Shopify-Hmac-Sha256", "")
        if not secret or not sent:
            return False
        expected = base64.b64encode(
            hmac.new(secret.encode(), body, hashlib.sha256).digest()
        ).decode()
        return hmac.compare_digest(expected, sent)   # constant time: no timing leaks

    def parse_webhook(self, headers, body):
        if headers.get("X-Shopify-Topic") != "orders/create":
            return None
        order = json.loads(body)
        return ChannelOrder(
            external_id=str(order["id"]),
            lines=[OrderLine(sku=(li.get("sku") or "").strip().upper(), quantity=int(li["quantity"]),
                             unit_price_cents=_cents(li.get("price")))
                   for li in order.get("line_items", []) if li.get("sku")],
        )


def _cents(price):
    """Shopify sends money as a decimal string, e.g. "15.00"."""
    try:
        return round(float(price) * 100)
    except (TypeError, ValueError):
        return None
