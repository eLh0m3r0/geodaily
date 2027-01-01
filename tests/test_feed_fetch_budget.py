"""A dead feed must not hold the collection for minutes (2027-01-01)."""
import http.server
import threading

from src.collectors import rss_collector as rc


def test_no_new_attempt_after_budget(monkeypatch):
    calls = []

    def boom(url, **kw):
        calls.append(kw)
        raise ConnectionError("504")

    monkeypatch.setattr(rc.connection_pool_manager, "make_request", boom)
    monkeypatch.setattr(rc.time, "sleep", lambda s: None)
    c = rc.RSSCollector.__new__(rc.RSSCollector)
    monkeypatch.setattr(rc.RSSCollector, "FEED_FETCH_BUDGET_S", -1)
    assert c._fetch_feed_with_retry("https://example.invalid/feed", "X") is None
    assert len(calls) == 1
    assert calls[0]["retries"].total == 1


def test_one_transport_retry_on_504():
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(1)
            self.send_response(504)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        from urllib3 import PoolManager
        from urllib3.exceptions import MaxRetryError
        r = rc.Retry(total=1, backoff_factor=0, status_forcelist=[504])
        try:
            PoolManager().request("GET", f"http://127.0.0.1:{srv.server_port}/", retries=r)
        except MaxRetryError:
            pass
        assert len(hits) == 2
    finally:
        srv.shutdown()
