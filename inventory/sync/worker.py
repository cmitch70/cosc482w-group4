"""The background worker: a loop that runs the dispatcher, order polling and the
reconciler with its own database connection, outside every web request.

For the demo it runs as a daemon thread inside the Flask process. In production
run it as its own process with `flask inventory-worker` and set INVENTORY_WORKER=0
on the web process.
"""

import logging
import threading
import time

from ..channels.http import RequestsTransport, WsgiTransport
from ..db import connect
from .dispatcher import dispatch_once, recover_stuck
from .orders import poll_orders_once
from .ratelimit import RateLimiter
from .reconciler import reconcile_once
from .vault import Vault

log = logging.getLogger(__name__)


def transport_factory(app):
    """Sandbox channels are served by this same app; real ones go over the internet."""
    sandbox, real = WsgiTransport(app), RequestsTransport()
    return lambda channel: sandbox if channel["config_dict"].get("sandbox") else real


class SyncWorker:
    def __init__(self, app):
        self.app = app
        self.interval = app.config.get("INVENTORY_SYNC_INTERVAL", 5)
        self.reconcile_every = app.config.get("INVENTORY_RECONCILE_EVERY", 30 * 60)
        self.backoff_base = app.config.get("INVENTORY_BACKOFF_BASE", 30)
        self.vault = Vault.for_app(app)
        self.limiter = RateLimiter()
        self.transport_for = transport_factory(app)
        self._wake = threading.Event()
        self._reconcile_requested = False
        self._last_reconcile = time.monotonic()
        self._thread = None
        self.last_pass_at = None

    def start(self):
        self._thread = threading.Thread(target=self.run_forever, name="inventory-sync", daemon=True)
        self._thread.start()

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def wake(self, reconcile=False):
        """Run a pass now instead of waiting for the next tick."""
        self._reconcile_requested = self._reconcile_requested or reconcile
        self._wake.set()

    def run_pass(self, db):
        stats = dispatch_once(db, self.vault, self.transport_for, self.limiter,
                              backoff_base=self.backoff_base)
        stats["orders"] = poll_orders_once(db, self.vault, self.transport_for)
        due = time.monotonic() - self._last_reconcile >= self.reconcile_every
        if due or self._reconcile_requested:
            self._reconcile_requested = False
            self._last_reconcile = time.monotonic()
            stats.update(reconcile_once(db, self.vault, self.transport_for))
        # Pushes queued by orders or the reconciler go out in the same pass.
        if stats["orders"] or stats.get("drift"):
            dispatch_once(db, self.vault, self.transport_for, self.limiter,
                          backoff_base=self.backoff_base)
        self.last_pass_at = time.time()
        return stats

    def run_forever(self):
        db = connect(self.app.config["DATABASE"])
        recover_stuck(db)
        while True:
            try:
                self.run_pass(db)
            except Exception:   # keep the loop alive; the next pass retries
                log.exception("inventory sync pass failed")
            self._wake.wait(self.interval)
            self._wake.clear()
