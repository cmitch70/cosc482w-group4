"""Etsy, through the Open API v3.

config: {"api_base": "https://openapi.etsy.com", "token_url": "https://api.etsy.com/v3/public/oauth/token",
         "shop_id": "12345678"}
secrets: {"api_key": "...", "access_token": "...", "refresh_token": "...", "expires_at": 1700000000}

Etsy has no "set quantity" call. Pushing is read-modify-write: GET the listing's
whole inventory, change the matching SKU's quantity, PUT everything back (the
PUT replaces every offering, so a partial body would delete the rest).
Etsy sends no order webhooks we can rely on, so new orders are polled as receipts.
"""

import time

from .base import (
    AuthError, ChannelAdapter, ChannelOrder, ListingNotFound, OrderLine, PushResult,
    check_response, register, result_from_response,
)


@register
class EtsyAdapter(ChannelAdapter):
    kind = "etsy"
    label = "Etsy"
    requests_per_second = 5.0   # Etsy allows 10/s per app; leave headroom

    def _headers(self):
        return {"x-api-key": self.secrets.get("api_key", ""),
                "Authorization": f"Bearer {self.secrets.get('access_token', '')}"}

    def _url(self, path):
        return f"{self.config['api_base']}/v3/application{path}"

    def auth(self):
        super().auth()
        # Etsy access tokens last one hour; refresh a minute early.
        if self.secrets.get("expires_at", 0) - 60 > time.time():
            return
        if not self.secrets.get("refresh_token"):
            raise AuthError("Etsy token expired and there is no refresh token")
        response = self.transport.request("POST", self.config["token_url"], form={
            "grant_type": "refresh_token",
            "client_id": self.secrets.get("api_key", "").split(":")[0],
            "refresh_token": self.secrets["refresh_token"],
        })
        if response.status != 200:
            raise AuthError(f"Etsy token refresh failed: HTTP {response.status}")
        body = response.json()
        self.secrets.update(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token", self.secrets["refresh_token"]),
            expires_at=int(time.time()) + int(body.get("expires_in", 3600)),
        )
        if self.save_secrets:
            self.save_secrets(self.secrets)

    def _get_inventory(self, listing_id):
        return self.transport.request("GET", self._url(f"/listings/{listing_id}/inventory"),
                                      headers=self._headers())

    def resolve_listing(self, sku):
        offset = 0
        while True:
            response = self.transport.request(
                "GET", self._url(f"/shops/{self.config['shop_id']}/listings"),
                headers=self._headers(),
                params={"state": "active", "limit": 100, "offset": offset, "includes": "Inventory"},
            )
            check_response(response)
            body = response.json()
            for listing in body.get("results", []):
                for product in (listing.get("inventory") or {}).get("products", []):
                    if (product.get("sku") or "").upper() == sku:
                        return str(listing["listing_id"]), str(product["product_id"])
            offset += 100
            if response.status != 200 or offset >= body.get("count", 0):
                raise ListingNotFound(f"no active Etsy listing with SKU {sku}")

    def push_stock(self, listing, qty):
        current = self._get_inventory(listing.external_id)
        if current.status != 200:
            return result_from_response(current, f"GET inventory {listing.external_id}: HTTP {current.status}")
        inventory = current.json()
        products, matched = [], False
        for product in inventory.get("products", []):
            if product.get("is_deleted"):
                continue
            is_target = (product.get("sku") or "").upper() == listing.sku
            matched = matched or is_target
            products.append({
                "sku": product.get("sku") or "",
                "property_values": product.get("property_values", []),
                "offerings": [{
                    # GET returns money as {amount, divisor}; PUT wants a plain number.
                    "price": o["price"]["amount"] / o["price"]["divisor"],
                    "quantity": qty if is_target else o["quantity"],
                    "is_enabled": o.get("is_enabled", True),
                } for o in product.get("offerings", []) if not o.get("is_deleted")],
            })
        if not matched:
            return PushResult(ok=False, error=f"listing {listing.external_id} has no SKU {listing.sku}",
                              summary="SKU missing from listing inventory")
        response = self.transport.request(
            "PUT", self._url(f"/listings/{listing.external_id}/inventory"),
            headers=self._headers(),
            json_body={
                "products": products,
                "price_on_property": inventory.get("price_on_property", []),
                "quantity_on_property": inventory.get("quantity_on_property", []),
                "sku_on_property": inventory.get("sku_on_property", []),
            },
        )
        return result_from_response(
            response, f"PUT inventory {listing.external_id} {listing.sku} -> {qty}: HTTP {response.status}")

    def fetch_stock(self, listings):
        found = {}
        for listing in listings:
            if not listing.external_id:
                continue
            response = self._get_inventory(listing.external_id)
            check_response(response)
            for product in response.json().get("products", []):
                if (product.get("sku") or "").upper() == listing.sku:
                    found[listing.external_id] = sum(
                        o["quantity"] for o in product.get("offerings", []) if o.get("is_enabled", True))
        return found

    def poll_orders(self, cursor):
        params = {"limit": 100, "min_created": int(cursor or 0)}
        response = self.transport.request(
            "GET", self._url(f"/shops/{self.config['shop_id']}/receipts"),
            headers=self._headers(), params=params)
        check_response(response)
        if response.status != 200:
            return [], cursor
        orders, newest = [], int(cursor or 0)
        for receipt in response.json().get("results", []):
            created = int(receipt.get("created_timestamp") or receipt.get("create_timestamp") or 0)
            newest = max(newest, created)
            orders.append(ChannelOrder(
                external_id=str(receipt["receipt_id"]),
                lines=[OrderLine(sku=(t.get("sku") or "").strip().upper(), quantity=int(t["quantity"]),
                                 unit_price_cents=_cents(t.get("price")))
                       for t in receipt.get("transactions", []) if t.get("sku")],
            ))
        # min_created is inclusive, so the same receipt can come back; channel_orders dedupes it.
        return orders, newest


def _cents(price):
    """Etsy sends money as {"amount": 1500, "divisor": 100}."""
    try:
        return round(price["amount"] * 100 / price["divisor"])
    except (TypeError, KeyError, ZeroDivisionError):
        return None
