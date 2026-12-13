class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = str(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """routes: list of (method, path_suffix, status, body[, headers]); consumed in order per match."""

    def __init__(self, routes):
        self.routes, self.calls = list(routes), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        path = url.split("?")[0]
        for i, r in enumerate(self.routes):
            if r[0] == method and path.endswith(r[1]):
                self.routes.pop(i)
                return FakeResp(r[2], r[3], r[4] if len(r) > 4 else None)
        raise AssertionError(f"unexpected {method} {url}")
