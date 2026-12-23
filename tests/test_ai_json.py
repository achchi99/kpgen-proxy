"""`/ai_json` testlari. Anthropic SDK MOCK — haqiqiy so'rov yuborilmaydi (model sifati bu yerda TEKSHIRILMAYDI)."""

import json

import pytest
from fastapi.testclient import TestClient

from app import config, kunlik_xarajat
from app.main import app
from tests.conftest import soralgan_tool
from tests.test_skan_spec import FakeSDK, _b64

client = TestClient(app)
SXEMA = {"type": "object", "properties": {"proposals": {"type": "array", "items": {"type": "object"}}}, "required": ["proposals"]}
SOROV = {"tizim": "Ты помощник.", "matn": '{"rooms": []}', "sxema": SXEMA, "rasmlar_base64": [_b64()], "max_tokens": 1000, "model": "boshqa-model"}


@pytest.fixture(autouse=True)
def _muhit(monkeypatch):
    monkeypatch.setattr("app.main.config.get_proxy_api_key", lambda: None)
    monkeypatch.setattr("app.anthropic_client.get_api_key", lambda: "fake-key")
    kunlik_xarajat._holat.update(sana=None, jami_dollar=0.0)
    yield
    kunlik_xarajat._holat.update(sana=None, jami_dollar=0.0)


def _sdk(monkeypatch, **kw) -> FakeSDK:
    f = FakeSDK(**kw)
    monkeypatch.setattr("app.anthropic_client.anthropic.Anthropic", f)
    return f


def test_javob_kpgen_kontraktida(monkeypatch):
    f = _sdk(monkeypatch, tool_input={"proposals": [{"room_id": "5"}]})
    r = client.post("/ai_json", json=SOROV)
    assert r.status_code == 200, r.text
    d = r.json()
    assert json.loads(d["matn"]) == {"proposals": [{"room_id": "5"}]}
    assert (d["kirish_token"], d["chiqish_token"], d["model"], d["stop_reason"]) == (3000, 800, config.AI_JSON_MODEL_NAME, None)
    assert d["narx"] > 0 and kunlik_xarajat._holat["jami_dollar"] == pytest.approx(d["narx"])
    kw = f.create_kwargs
    assert soralgan_tool(kw) == "javob" and kw["tools"][0]["input_schema"] == SXEMA and kw["system"] == SOROV["tizim"]
    assert [c["type"] for c in kw["messages"][0]["content"]] == ["image", "text"] and kw["max_tokens"] >= 1000
    assert kw["model"] == config.AI_JSON_MODEL_NAME            # narxi noma'lum model qabul qilinmaydi
    client.post("/ai_json", json={**SOROV, "model": "claude-haiku-4-5", "rasmlar_base64": []})
    assert f.create_kwargs["model"] == "claude-haiku-4-5"


def test_yaroqsiz_sorov_anthropicka_yetmaydi(monkeypatch):
    f = _sdk(monkeypatch, tool_input={})
    for o, kod in (({"sxema": {"type": "array"}}, 422), ({"rasmlar_base64": ["@@@"]}, 422), ({"rasmlar_base64": [_b64()] * 5}, 422),
                   ({"matn": ""}, 422), ({"max_tokens": 99999}, 422), ({"rasmlar_base64": [_b64(fmt="GIF")]}, 422)):
        assert client.post("/ai_json", json={**SOROV, **o}).status_code == kod, o
    monkeypatch.setattr("app.main.config.get_proxy_api_key", lambda: "sir")
    assert client.post("/ai_json", json=SOROV).status_code in (401, 403)
    assert f.create_kwargs == {}


def test_obyekt_bolmagan_javob_502_va_kunlik_chegara(monkeypatch):
    f = _sdk(monkeypatch, tool_input="matn")
    assert client.post("/ai_json", json=SOROV).status_code == 502 and kunlik_xarajat._holat["jami_dollar"] > 0
    kunlik_xarajat._holat.update(sana=kunlik_xarajat._bugun(), jami_dollar=config.AI_KUNLIK_XARAJAT_CHEGARA)
    f.create_kwargs = {}
    assert client.post("/ai_json", json=SOROV).status_code == 429 and f.create_kwargs == {}
