import json
from typing import Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_cache_port, get_cloud_llm_port, get_llm_port
from app.application.cache_keys import build_cache_key
from app.application.chat_service import ChatService
from app.application.dto import MessageRequest
from app.domain.exceptions import CloudLlmNotConfigured
from app.domain.ports import LlmPort, LlmResult
from app.main import app

client = TestClient(app)

LAB_CONFIG = {
    "language": "pl",
    "evaluationCriteria": "Kontroler Spring",
    "learningContext": {
        "goals": [
            {"id": "g1", "description": "Utworzenie klasy @RestController"},
            {"id": "g2", "description": "Dodanie endpointu GET"},
        ]
    },
    "agentPersona": {"name": "Sensei", "tone": "sokratyczny"},
    "agentBehavior": {"mode": "theory"},
    "preLab": {"enabled": False},
}


class SpyLlm(LlmPort):
    def __init__(self, name: str):
        self.name = name
        self.model = name
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    def generate_json(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        model_override: Optional[str] = None,
    ) -> LlmResult:
        self.calls += 1
        payload = {
            "answer": f"Odpowiedź z {self.name}",
            "prompt_score": 7,
            "prompt_feedback": "OK",
            "penalty_applied": False,
            "suggested_next_step": "Kontynuuj",
            "goal_progress": [
                {"goal": "g1", "status": "in_progress"},
                {"goal": "g2", "status": "not_started"},
            ],
        }
        return LlmResult(
            raw_content=json.dumps(payload),
            tokens_used=40,
            model=self.name,
        )


def test_llm_for_cloud_false_uses_local():
    local = SpyLlm("local-model")
    cloud = SpyLlm("cloud-model")
    chat = ChatService(
        repo=MagicMock(),
        session_svc=MagicMock(),
        llm=local,
        cloud_llm=cloud,
    )
    req = MessageRequest(question="Jak działa RestController?", cloud=False)
    assert chat._llm_for(req) is local


def test_llm_for_cloud_true_uses_cloud():
    local = SpyLlm("local-model")
    cloud = SpyLlm("cloud-model")
    chat = ChatService(
        repo=MagicMock(),
        session_svc=MagicMock(),
        llm=local,
        cloud_llm=cloud,
    )
    req = MessageRequest(question="Jak działa RestController?", cloud=True)
    assert chat._llm_for(req) is cloud


def test_llm_for_cloud_true_without_config_raises():
    local = SpyLlm("local-model")
    chat = ChatService(
        repo=MagicMock(),
        session_svc=MagicMock(),
        llm=local,
        cloud_llm=None,
    )
    req = MessageRequest(question="Jak działa RestController?", cloud=True)
    with pytest.raises(CloudLlmNotConfigured):
        chat._llm_for(req)


def test_cache_model_key_differs_by_cloud_flag():
    local = SpyLlm("same-model-name")
    cloud = SpyLlm("same-model-name")
    local_key = ChatService._cache_model_key(
        MessageRequest(question="q", cloud=False), local
    )
    cloud_key = ChatService._cache_model_key(
        MessageRequest(question="q", cloud=True), cloud
    )
    assert local_key == "local:same-model-name"
    assert cloud_key == "cloud:same-model-name"
    assert build_cache_key("sys", [{"role": "user", "content": "q"}], model=local_key) != build_cache_key(
        "sys", [{"role": "user", "content": "q"}], model=cloud_key
    )


def test_http_cloud_false_uses_local_llm():
    local = SpyLlm("local-http")
    cloud = SpyLlm("cloud-http")
    get_cache_port().clear()
    app.dependency_overrides[get_llm_port] = lambda: local
    app.dependency_overrides[get_cloud_llm_port] = lambda: cloud

    try:
        start = client.post("/conversations", json={"config": LAB_CONFIG})
        assert start.status_code == 200
        conv_id = start.json()["conversation_id"]

        res = client.post(
            f"/conversations/{conv_id}/messages",
            json={"question": "Jak zacząć kontroler?", "cloud": False},
        )
        assert res.status_code == 200
        assert local.calls == 1
        assert cloud.calls == 0
        assert "local-http" in res.json()["answer"]
    finally:
        app.dependency_overrides.clear()


def test_http_cloud_true_uses_cloud_llm():
    local = SpyLlm("local-http")
    cloud = SpyLlm("cloud-http")
    get_cache_port().clear()
    app.dependency_overrides[get_llm_port] = lambda: local
    app.dependency_overrides[get_cloud_llm_port] = lambda: cloud

    try:
        start = client.post("/conversations", json={"config": LAB_CONFIG})
        assert start.status_code == 200
        conv_id = start.json()["conversation_id"]

        res = client.post(
            f"/conversations/{conv_id}/messages",
            json={"question": "Jak zacząć kontroler?", "cloud": True},
        )
        assert res.status_code == 200
        assert local.calls == 0
        assert cloud.calls == 1
        assert "cloud-http" in res.json()["answer"]
    finally:
        app.dependency_overrides.clear()


def test_http_cloud_true_without_config_returns_503():
    local = SpyLlm("local-http")
    get_cache_port().clear()
    app.dependency_overrides[get_llm_port] = lambda: local
    app.dependency_overrides[get_cloud_llm_port] = lambda: None

    try:
        start = client.post("/conversations", json={"config": LAB_CONFIG})
        assert start.status_code == 200
        conv_id = start.json()["conversation_id"]

        res = client.post(
            f"/conversations/{conv_id}/messages",
            json={"question": "Jak zacząć kontroler?", "cloud": True},
        )
        assert res.status_code == 503
        body = res.json()
        assert body["message_id"] == "cloud_llm_not_configured"
        assert local.calls == 0
    finally:
        app.dependency_overrides.clear()


def test_http_cloud_flag_splits_cache():
    local = SpyLlm("shared-name")
    cloud = SpyLlm("shared-name")
    get_cache_port().clear()
    app.dependency_overrides[get_llm_port] = lambda: local
    app.dependency_overrides[get_cloud_llm_port] = lambda: cloud

    try:
        start = client.post("/conversations", json={"config": LAB_CONFIG})
        assert start.status_code == 200
        conv_id = start.json()["conversation_id"]
        question = {"question": "Identyczne pytanie o RestController?"}

        res_local = client.post(
            f"/conversations/{conv_id}/messages",
            json={**question, "cloud": False},
        )
        assert res_local.status_code == 200
        assert res_local.json()["debug_info"]["cache_hit"] is False

        res_cloud = client.post(
            f"/conversations/{conv_id}/messages",
            json={**question, "cloud": True},
        )
        assert res_cloud.status_code == 200
        assert res_cloud.json()["debug_info"]["cache_hit"] is False
        assert local.calls == 1
        assert cloud.calls == 1
    finally:
        app.dependency_overrides.clear()
