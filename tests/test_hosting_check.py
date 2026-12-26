import pytest
from starlette.testclient import TestClient

from web import hosting_check


class FakeConnection:
    """Stands in for both the connection and its cursor."""

    def __init__(self, cipher):
        self.cipher = cipher
        self.closed = False

    def cursor(self):
        return self

    def execute(self, sql):
        pass

    def fetchone(self):
        return ("Ssl_cipher", self.cipher)

    def fetchall(self):
        return [(1,)]

    def close(self):
        self.closed = True


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(hosting_check, "_cache", {"at": None, "result": None})
    return TestClient(hosting_check.app)


@pytest.mark.parametrize("cipher, encrypted", [("TLS_AES_256_GCM_SHA384", "yes"), ("", "no")])
def test_reports_encryption_and_caches(client, monkeypatch, cipher, encrypted):
    opened = []

    def connect():
        opened.append(FakeConnection(cipher))
        return opened[-1]

    monkeypatch.setattr(hosting_check.db, "_connect", connect)
    for _ in range(2):
        text = client.get("/").text
        assert "Database reachable: yes" in text
        assert f"Connection encrypted: {encrypted}" in text
    assert len(opened) == 1 and opened[0].closed


def test_failure_hides_details(client, monkeypatch):
    def connect():
        raise RuntimeError("Access denied for user 'secret-user'@'secret-host'")

    monkeypatch.setattr(hosting_check.db, "_connect", connect)
    response = client.get("/")
    assert response.status_code == 200
    assert "Database reachable: no" in response.text
    assert "Connection encrypted: unknown" in response.text
    assert "secret" not in response.text


def test_health_check_skips_database(client, monkeypatch):
    monkeypatch.setattr(hosting_check.db, "_connect", lambda: pytest.fail("opened a database connection"))
    assert client.get("/healthz").text == "ok"
