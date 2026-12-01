"""How adapters send HTTP requests.

Adapters call transport.request(...) and never import `requests` directly, so the
same adapter code can talk to the real API (RequestsTransport) or to the demo
sandbox inside this app (WsgiTransport) without a network or a second server.
"""

import json
from dataclasses import dataclass, field

TIMEOUT_SECONDS = 15


@dataclass
class Response:
    status: int                       # 0 = no response (network error / timeout)
    headers: dict = field(default_factory=dict)
    text: str = ""

    def json(self):
        try:
            return json.loads(self.text) if self.text else {}
        except ValueError:
            return {}

    def error_text(self, limit=200):
        return (self.text or "no response body")[:limit]


class RequestsTransport:
    """Real HTTP through the requests library."""

    def __init__(self, session=None):
        import requests
        self._requests = requests
        self.session = session or requests.Session()

    def request(self, method, url, headers=None, json_body=None, form=None, params=None, data=None):
        try:
            r = self.session.request(
                method, url, headers=headers, json=json_body,
                data=data if data is not None else form,
                params=params, timeout=TIMEOUT_SECONDS,
            )
        except self._requests.RequestException as e:
            return Response(status=0, text=f"network error: {type(e).__name__}")
        return Response(status=r.status_code, headers=dict(r.headers), text=r.text)


class WsgiTransport:
    """In-process HTTP into a Flask app (the demo sandbox). Paths, not full URLs."""

    def __init__(self, app):
        self.app = app

    def request(self, method, url, headers=None, json_body=None, form=None, params=None, data=None):
        with self.app.test_client() as client:
            r = client.open(
                url, method=method, headers=headers or {}, json=json_body,
                data=data if data is not None else form, query_string=params,
            )
            return Response(status=r.status_code, headers=dict(r.headers),
                            text=r.get_data(as_text=True))
