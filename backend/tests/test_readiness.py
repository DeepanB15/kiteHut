from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import main


class HealthySession:
    def execute(self, _statement):
        return None

    def close(self):
        return None


def test_ready_returns_200_when_database_is_healthy(monkeypatch):
    monkeypatch.setattr(main, "SessionLocal", HealthySession)
    monkeypatch.setattr(
        main.httpx,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(status_code=200),
    )

    response = TestClient(main.app).get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["services"]["database"] == "healthy"


def test_ready_returns_503_when_database_is_unavailable(monkeypatch):
    def unavailable_database():
        raise ConnectionError("database is unavailable")

    monkeypatch.setattr(main, "SessionLocal", unavailable_database)
    monkeypatch.setattr(
        main.httpx,
        "get",
        lambda *_args, **_kwargs: SimpleNamespace(status_code=200),
    )

    response = TestClient(main.app).get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": {"database": "unhealthy", "ollama": "healthy"},
    }


def test_compose_published_ports_are_loopback_only():
    from pathlib import Path
    import re

    compose = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    bindings = re.findall(
        r'^\s+-\s+"(127\.0\.0\.1:\d+:\d+)"\s*$',
        compose.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )

    assert bindings == [
        "127.0.0.1:8080:80",
        "127.0.0.1:8001:8000",
        "127.0.0.1:11434:11434",
    ]

    dockerfile = compose.parent / "backend" / "Dockerfile"
    assert "curl -f http://localhost:8000/ready || exit 1" in dockerfile.read_text(
        encoding="utf-8"
    )
