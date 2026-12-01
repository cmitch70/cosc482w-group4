# Inventory sync: demo script

About 5 minutes. No real Shopify or Etsy account is needed: the **sandbox stores** at
`/sandbox/...` answer the same API calls as the real services, so the demo runs the
real adapter code end to end.

## Before you present

```bash
python -m pip install -r requirements.txt
python -m flask --app app run
```

Have at least two products with stock. Open three browser tabs:

1. `http://127.0.0.1:5000/inventory/channels`
2. `http://127.0.0.1:5000/inventory/sync?live=1` (this refreshes every 3 s)
3. the demo storefronts, which open from the Channels page

To reset, click **Remove** on each channel. This also deletes its sandbox store,
and local stock is untouched.

## 1. Connect two channels (one minute)

On **Channels**, click **Demo Shopify**, then **Demo Etsy**.

- Each demo store starts with *out-of-date* quantities, as if someone typed them in by hand last week.
- Within about 5 seconds, the **Sync** tab shows every product as pushed, and the audit log shows
  `inventorySetQuantities` calls (Shopify's GraphQL API) and `PUT inventory` calls (Etsy's REST API).
- Talking point: tokens are encrypted in the vault, and the web request only *queued* the work.
  A background worker made the API calls.

## 2. A sale on one channel updates the others (the main point)

Open the Shopify storefront and **Buy** one item.

- Shopify sends a signed `orders/create` webhook. The app checks the HMAC signature,
  records a `sale` movement, and the stock goes down.
- The new quantity is pushed to **Etsy** (and back to Shopify, which just confirms it).
  Check the Etsy storefront.
- Now **Buy** on the Etsy storefront. Etsy has no order webhook, so within about 5 seconds
  the worker *polls* receipts, finds the order and does the same.
- Talking point: the order id is stored with a UNIQUE key, so a webhook that is sent
  twice is never counted twice.

## 3. Failures are handled, not lost

On a storefront's **Demo controls**:

- **Start outage (503s)**, then change stock in the app. The Sync page shows the push
  `pending` with tries = 1 and a later "Next try" (exponential backoff: 30 s, 60 s, 120 s...).
  Click **End outage**, and the retry succeeds without anyone doing anything.
- **Revoke the app's access token**, then change stock. The channel shows
  *reconnect needed* and its pushes wait. **Reconnect** on the Channels page sends them.
- Create a new product in the app, then on Channels click **Link 1 new**. The store has no listing
  with that SKU, so the push **fails** (a dead letter, with the reason shown). Add the listing on the storefront,
  click **Retry** on the Sync page, and it goes through.

## 4. Drift check (reconciler)

On a storefront, use **Edit stock by hand** to set a wrong number. On Sync, click
**Run drift check now**: the app reads the channel's stock, sees the mismatch, and pushes
its own number back. The local database is the source of truth.

## Using real stores later

On **Channels → Connect a real store**, enter the Shopify or Etsy credentials. The same adapters
run over the internet instead of to the sandbox. For production:
- set `INVENTORY_VAULT_KEY` (a Fernet key) and `INVENTORY_SANDBOX=0`
- run the worker as its own process with `flask --app app inventory-worker`
- set `INVENTORY_WORKER=0` on the web process
