"""Test setup: an isolated SQLite DB, local file + vector storage, no network, and a
scripted fake LLM so agent tests are deterministic and free."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, List

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_tmp = Path(tempfile.mkdtemp(prefix="docgen-tests-"))
os.environ.update({
    "DATABASE_URL": f"sqlite:///{(_tmp / 'test.db').as_posix()}",
    "FILE_STORAGE_DIR": str(_tmp / "files"),
    "GROQ_API_KEY": "test-key",
    "GOOGLE_API_KEY": "",
    "PINECONE_API_KEY": "",
    "TAVILY_API_KEY": "",
    "WORKER_MODE": "off",        # tests process jobs explicitly with app.jobs.drain()
    "AUTH_REQUIRED": "false",
})

from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402

TEMPLATES = ROOT.parent / "samples" / "templates"


@pytest.fixture(scope="session", autouse=True)
def sample_templates():
    if not (TEMPLATES / "pitch_deck_template.pptx").exists():
        from scripts.make_sample_templates import main

        main(TEMPLATES)
    return TEMPLATES


class ScriptedLLM(BaseChatModel):
    """Answers with responder(system_prompt, last_user_message) -> str."""

    responder: Any

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        system = str(messages[0].content)
        user = str(messages[-1].content)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(self.responder(system, user)))])


@pytest.fixture
def fake_llm(monkeypatch):
    """Install a scripted LLM. Usage: fake_llm(lambda system, user: json.dumps({...}))"""

    def install(responder: Callable[[str, str], str]):
        from app import llm

        monkeypatch.setattr(llm, "get_chat_model", lambda **kw: ScriptedLLM(responder=responder))

    return install


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app
    from app.rag.vector_store import reset_vector_store

    reset_vector_store()
    with TestClient(app) as c:
        yield c


def as_json(obj) -> str:
    return json.dumps(obj)


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Every test starts with an empty rate-limit window (they all act as the same local user)."""
    from app import api

    api._hits.clear()
    yield
