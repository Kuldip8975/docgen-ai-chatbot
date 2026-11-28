"""Authentication and per-user isolation."""
from __future__ import annotations

import pytest


@pytest.fixture
def auth_on(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "auth_required", True)


def register(client, email, password="correct-horse-1"):
    r = client.post("/api/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_requires_login(client, auth_on):
    client.cookies.clear()
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/health").status_code == 200  # health stays public


def test_register_login_me_and_bad_password(client, auth_on):
    client.cookies.clear()
    h = register(client, "Asha@Example.com")
    assert client.get("/api/auth/me", headers=h).json()["email"] == "asha@example.com"
    assert client.post("/api/auth/register", json={"email": "asha@example.com", "password": "another-pass-1"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong-password"}).status_code == 401
    ok = client.post("/api/auth/login", json={"email": "ASHA@example.com", "password": "correct-horse-1"})
    assert ok.status_code == 200 and "docgen_token" in ok.cookies  # HttpOnly cookie for the browser
    assert client.post("/api/auth/register", json={"email": "x@y.z", "password": "short"}).status_code == 400
    assert client.get("/api/sessions", headers={"Authorization": "Bearer not-a-token"}).status_code == 401


def test_users_cannot_see_each_others_data(client, auth_on, tmp_path):
    from app.jobs import drain

    client.cookies.clear()
    alice = register(client, "alice@example.com")
    bob = register(client, "bob@example.com")
    client.cookies.clear()  # rely on explicit headers only
    sid = client.post("/api/sessions", json={"title": "Alice private"}, headers=alice).json()["id"]
    note = tmp_path / "secret.txt"
    note.write_text("Alice's confidential plan.")
    f = client.post(f"/api/sessions/{sid}/files", files=[("files", (note.name, note.read_bytes()))], headers=alice).json()["files"][0]
    drain()

    assert [s["id"] for s in client.get("/api/sessions", headers=bob).json()] == []
    assert client.get(f"/api/sessions/{sid}", headers=bob).status_code == 404
    assert client.get(f"/api/files/{f['id']}", headers=bob).status_code == 404
    assert client.get(f"/api/files/{f['id']}/download", headers=bob).status_code == 404
    assert client.delete(f"/api/sessions/{sid}", headers=bob).status_code == 404
    assert client.post(f"/api/sessions/{sid}/messages", json={"content": "hi", "stream": False}, headers=bob).status_code == 404
    up = client.post(f"/api/sessions/{sid}/uploads", json={"filename": "a.csv", "size": 10}, headers=alice).json()
    assert client.put(f"/api/uploads/{up['upload_id']}/chunks/0", content=b"0123456789", headers=bob).status_code == 404
    # alice still has everything
    assert client.get(f"/api/files/{f['id']}/download", headers=alice).content == b"Alice's confidential plan."


def test_production_refuses_weak_secret(monkeypatch):
    from app.auth import check_production_settings
    from app.core.config import settings

    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(RuntimeError):
        check_production_settings()


def test_google_sign_in_creates_then_reuses_account(client, auth_on, monkeypatch):
    auth_client = client
    client.cookies.clear()
    from fastapi import HTTPException

    from app import api
    from app.core.config import settings

    assert auth_client.get("/api/auth/config").json() == {"google_client_id": None}
    assert auth_client.post("/api/auth/google", json={"credential": "x" * 40}).status_code == 404

    monkeypatch.setattr(settings, "google_client_id", "test-client.apps.googleusercontent.com")
    claims = {"email": "Ravi.G@Example.com", "name": "Ravi G", "email_verified": True, "iss": "accounts.google.com"}

    def fake_verify(credential):
        if credential != "good" * 10:
            raise HTTPException(401, "Google sign-in failed. Please try again.")
        return claims

    monkeypatch.setattr(api, "verify_google_credential", fake_verify)
    assert auth_client.post("/api/auth/google", json={"credential": "bad" * 10}).status_code == 401
    r = auth_client.post("/api/auth/google", json={"credential": "good" * 10})
    assert r.status_code == 200 and r.json()["user"]["email"] == "ravi.g@example.com"
    assert auth_client.get("/api/auth/me").json()["name"] == "Ravi G"
    first = r.json()["user"]["id"]
    assert auth_client.post("/api/auth/google", json={"credential": "good" * 10}).json()["user"]["id"] == first
    # a Google-only account has no password that could ever match
    assert auth_client.post("/api/auth/login", json={"email": "ravi.g@example.com", "password": "!"}).status_code == 401


def test_cannot_attach_or_read_metadata_of_another_users_file(client, auth_on, fake_llm, tmp_path):
    from tests.conftest import as_json

    client.cookies.clear()
    alice = register(client, "alice.files@example.com")
    sid_a = client.post("/api/sessions", json={}, headers=alice).json()["id"]
    secret = tmp_path / "salary_list.txt"
    secret.write_text("confidential")
    fid = client.post(f"/api/sessions/{sid_a}/files", files=[("files", (secret.name, secret.read_bytes()))], headers=alice).json()["files"][0]["id"]

    client.cookies.clear()
    bob = register(client, "bob.files@example.com")
    sid_b = client.post("/api/sessions", json={}, headers=bob).json()["id"]
    fake_llm(lambda system, user: as_json({"intent": "chat"}) if "supervisor" in system else as_json({"answer": "hi"}))
    r = client.post(f"/api/sessions/{sid_b}/messages", json={"content": "hello", "attachments": [fid], "stream": False}, headers=bob)
    assert r.status_code == 400 and "salary" not in r.text  # rejected without revealing anything about the file
    detail = client.get(f"/api/sessions/{sid_b}", headers=bob).json()
    assert detail["messages"] == []

    # defence in depth: even if a foreign id reached the service layer, it is dropped, never looked up
    from app.db import SessionLocal
    from app.models import ChatSession
    from app.services import run_turn

    with SessionLocal() as db:
        events = list(run_turn(db, db.get(ChatSession, sid_b), "hello", [fid]))
    final = events[-1]["message"]
    assert final["meta"].get("attachment_files", []) == []
    with SessionLocal() as db:
        from app.models import Message
        assert all(not (m.meta or {}).get("attachments") for m in db.query(Message).filter(Message.session_id == sid_b))
    assert client.get(f"/api/files/{fid}/download", headers=bob).status_code == 404


def test_settings_strip_whitespace_and_quotes_from_pasted_values(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("DATABASE_URL", '  "postgresql+psycopg://u.ref:pw@host:5432/postgres"\n')
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test \n")
    s = Settings()
    assert s.database_url == "postgresql+psycopg://u.ref:pw@host:5432/postgres" and s.groq_api_key == "gsk_test"


def test_plain_postgres_urls_use_the_bundled_psycopg_driver(monkeypatch):
    from app.core.config import Settings

    for url in ("postgresql://u.ref:pw@h:5432/postgres", "postgres://u.ref:pw@h:5432/postgres",
                "postgresql+psycopg2://u.ref:pw@h:5432/postgres", "postgresql+psycopg://u.ref:pw@h:5432/postgres"):
        monkeypatch.setenv("DATABASE_URL", url)
        assert Settings().database_url == "postgresql+psycopg://u.ref:pw@h:5432/postgres"
    monkeypatch.setenv("DATABASE_URL", "sqlite:///x.db")
    assert Settings().database_url == "sqlite:///x.db"
