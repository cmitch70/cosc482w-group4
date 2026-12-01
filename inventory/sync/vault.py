"""Token vault: channel secrets stored encrypted in the credentials table.

Fernet = AES-128-CBC + HMAC-SHA256, so a stolen database without the key is
useless, and a tampered ciphertext fails to decrypt instead of giving garbage.
The key comes from INVENTORY_VAULT_KEY. In development, if it isn't set, a key
is generated once into instance/vault.key (git-ignored) so restarts still work.
"""

import json
import os

from cryptography.fernet import Fernet, InvalidToken


class Vault:
    def __init__(self, key):
        self._fernet = Fernet(key)

    @staticmethod
    def generate_key():
        return Fernet.generate_key()

    @classmethod
    def for_app(cls, app):
        key = app.config.get("INVENTORY_VAULT_KEY") or os.environ.get("INVENTORY_VAULT_KEY")
        if not key:
            path = os.path.join(app.instance_path, "vault.key")
            if not os.path.exists(path):
                with open(path, "wb") as f:
                    f.write(Fernet.generate_key())
            with open(path, "rb") as f:
                key = f.read().strip()
        return cls(key)

    def put(self, db, channel_id, secrets):
        """Replace the channel's secrets. Caller holds the transaction."""
        ciphertext = self._fernet.encrypt(json.dumps(secrets).encode())
        db.execute("DELETE FROM credentials WHERE channel_id = ?", (channel_id,))
        db.execute("INSERT INTO credentials (channel_id, ciphertext) VALUES (?, ?)",
                   (channel_id, ciphertext))

    def get(self, db, channel_id):
        """The channel's secrets as a dict, or None if missing or undecryptable."""
        row = db.execute("SELECT ciphertext FROM credentials WHERE channel_id = ?",
                         (channel_id,)).fetchone()
        if row is None:
            return None
        try:
            return json.loads(self._fernet.decrypt(row["ciphertext"]))
        except InvalidToken:
            return None   # wrong key: treated like "not connected"
