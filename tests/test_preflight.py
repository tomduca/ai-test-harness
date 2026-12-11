import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ai_test_harness.preflight import check_target


class Handler(BaseHTTPRequestHandler):
    """GET /<status> answers with that status; /flaky fails once, then recovers."""

    flaky_calls = 0

    def do_GET(self):
        if self.path == "/flaky":
            Handler.flaky_calls += 1
            status = 503 if Handler.flaky_calls == 1 else 200
        else:
            status = int(self.path.strip("/"))
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def no_sleep(seconds: float) -> None:
    pass


@pytest.mark.parametrize("status", [200, 401, 403, 404])
def test_any_answer_below_500_means_reachable(server, status):
    result = check_target(f"{server}/{status}", sleep=no_sleep)
    assert result.ok
    assert result.attempts == 1
    assert result.detail == f"HTTP {status}"


@pytest.mark.parametrize("status", [500, 502, 503])
def test_server_errors_mean_unreachable(server, status):
    result = check_target(f"{server}/{status}", attempts=3, sleep=no_sleep)
    assert not result.ok
    assert result.attempts == 3
    assert result.detail == f"HTTP {status}"


def test_a_closed_port_is_unreachable_after_all_attempts():
    sleeps = []
    url = f"http://127.0.0.1:{free_port()}/"
    result = check_target(url, attempts=3, delay_s=10, sleep=sleeps.append)
    assert not result.ok
    assert result.attempts == 3
    assert sleeps == [10, 10]  # waits between attempts, not after the last one
    assert "Connection refused" in result.detail


def test_a_transient_failure_recovers_on_retry(server):
    sleeps = []
    result = check_target(
        f"{server}/flaky", attempts=3, delay_s=10, sleep=sleeps.append
    )
    assert result.ok
    assert result.attempts == 2
    assert sleeps == [10]
