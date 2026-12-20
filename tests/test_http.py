import urllib.error
import urllib.request

import sentinel_common.kafka.consumer  # noqa: F401  (registers consumed_total)
from sentinel_common.http import health, start_ops_server


def _get(port: int, path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_healthz_and_metrics() -> None:
    server = start_ops_server(0, host="127.0.0.1")
    port = server.server_address[1]
    try:
        health.ok = True
        assert _get(port, "/healthz") == (200, '{"status":"ok"}')
        health.ok = False
        assert _get(port, "/healthz")[0] == 503
        status, body = _get(port, "/metrics")
        assert status == 200
        assert "consumed_total" in body
    finally:
        health.ok = True
        server.shutdown()
        server.server_close()
