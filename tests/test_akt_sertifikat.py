"""`/akt_sertifikat` testlari. Anthropic SDK MOCK — haqiqiy so'rov yuborilmaydi."""

import base64
import io

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config, kunlik_xarajat
from app.main import app
from tests.test_loyiha_tavsiya import FakeSDK

client = TestClient(app)


def _rasm(fmt: str = "JPEG") -> str:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color="white").save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode()


MATERIALLAR = [{"kalit": "m1", "nom": "Труба стальная ВГП 25×3,2"},
               {"kalit": "m2", "nom": "Воздуховод оцинкованный 0,5 мм"}]
SOROV = {"rasm": _rasm(), "media_type": "image/jpeg", "materiallar": MATERIALLAR}
MATN = "Сертификат соответствия № РОСС RU.АБ12.Н00345 от 12.03.2025, действителен до 11.03.2028"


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


def test_muvaffaqiyat(monkeypatch):
    f = _sdk(monkeypatch, tool_input={"kalit": "m2", "matn": MATN})
    r = client.post("/akt_sertifikat", json=SOROV)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kalit"] == "m2" and d["matn"] == MATN and d["narx"] > 0
    kw = f.create_kwargs
    assert kw["model"] == config.SERTIFIKAT_MODEL_NAME and kw["max_tokens"] == 600
    assert "temperature" not in kw
    t = kw["tools"][0]
    assert kw["tool_choice"] == {"type": "tool", "name": t["name"]}
    assert t["input_schema"]["properties"]["kalit"]["enum"] == ["m1", "m2", None]
    rasm_blok = kw["messages"][0]["content"][0]
    assert rasm_blok["type"] == "image" and rasm_blok["source"]["media_type"] == "image/jpeg"
    assert kunlik_xarajat._holat["jami_dollar"] > 0


def test_royxatda_yoq_kalit_null(monkeypatch):
    _sdk(monkeypatch, tool_input={"kalit": "m99", "matn": MATN})
    d = client.post("/akt_sertifikat", json=SOROV).json()
    assert d["kalit"] is None and d["matn"] == MATN


def test_bosh_matn(monkeypatch):
    _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    r = client.post("/akt_sertifikat", json=SOROV)
    assert r.status_code == 200
    assert r.json()["kalit"] is None and r.json()["matn"] == ""


def test_matn_bir_qator_nuqtasiz_300(monkeypatch):
    _sdk(monkeypatch, tool_input={"kalit": "m1", "matn": "Паспорт качества\n№ 17 от 01.02.2026."})
    assert client.post("/akt_sertifikat", json=SOROV).json()["matn"] == "Паспорт качества № 17 от 01.02.2026"
    _sdk(monkeypatch, tool_input={"kalit": "m1", "matn": "а" * 500})
    assert len(client.post("/akt_sertifikat", json=SOROV).json()["matn"]) == 300


def test_png_media_type_rasmdan(monkeypatch):
    """e'lon qilingan media_type noto'g'ri bo'lsa — rasm baytlaridagi haqiqiy tur yuboriladi (Anthropic 400 bermasin)."""
    f = _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    r = client.post("/akt_sertifikat", json=dict(SOROV, rasm=_rasm("PNG"), media_type="image/jpeg"))
    assert r.status_code == 200
    assert f.create_kwargs["messages"][0]["content"][0]["source"]["media_type"] == "image/png"


def test_katta_rasm_422(monkeypatch):
    f = _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    katta = base64.b64encode(b"\xff" * (6 * 1024 * 1024 + 1)).decode()
    r = client.post("/akt_sertifikat", json=dict(SOROV, rasm=katta))
    assert r.status_code == 422 and "rasm" in r.json()["error"]
    assert f.create_kwargs == {}


def test_bosh_materiallar_422(monkeypatch):
    f = _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    assert client.post("/akt_sertifikat", json=dict(SOROV, materiallar=[])).status_code == 422
    assert f.create_kwargs == {}


@pytest.mark.parametrize("ozgarish", [
    {"materiallar": [{"kalit": f"k{i}", "nom": "x"} for i in range(61)]},
    {"materiallar": [{"kalit": "k" * 121, "nom": "x"}]},
    {"materiallar": [{"kalit": "k", "nom": "x" * 201}]},
    {"materiallar": [MATERIALLAR[0], MATERIALLAR[0]]},
    {"media_type": "image/gif"},
    {"rasm": "@@@ buzuq base64"},
    {"rasm": base64.b64encode(b"rasm emas").decode()},
])
def test_validatsiya_422(monkeypatch, ozgarish):
    _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    assert client.post("/akt_sertifikat", json={**SOROV, **ozgarish}).status_code == 422


def test_kalitsiz_401(monkeypatch):
    f = _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    monkeypatch.setattr("app.main.config.get_proxy_api_key", lambda: "sekret-kalit")
    assert client.post("/akt_sertifikat", json=SOROV).status_code == 401
    assert client.post("/akt_sertifikat", json=SOROV, headers={"X-KPGen-Api-Key": "notogri"}).status_code == 401
    assert f.create_kwargs == {}
    r = client.post("/akt_sertifikat", json=SOROV, headers={"X-KPGen-Api-Key": "sekret-kalit"})
    assert r.status_code == 200


def test_kunlik_chegara_429(monkeypatch):
    f = _sdk(monkeypatch, tool_input={"kalit": None, "matn": ""})
    monkeypatch.setattr("app.akt_sertifikat.kunlik_xarajat.chegaraga_yetdimi", lambda: True)
    r = client.post("/akt_sertifikat", json=SOROV)
    assert r.status_code == 429 and "kunlik xarajat chegarasiga" in r.json()["error"]
    assert f.create_kwargs == {}


def test_anthropic_xatosi_502(monkeypatch):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    xato = anthropic.InternalServerError("overloaded", response=httpx.Response(500, request=req), body=None)
    _sdk(monkeypatch, xato=xato)
    assert client.post("/akt_sertifikat", json=SOROV).status_code == 502


def test_sxemaga_mos_emas_502(monkeypatch):
    _sdk(monkeypatch, tool_input={"matn": MATN})
    assert client.post("/akt_sertifikat", json=SOROV).status_code == 502


def test_maxfiy_malumot_logga_yozilmaydi(monkeypatch, caplog):
    _sdk(monkeypatch, tool_input={"kalit": "m1", "matn": MATN})
    with caplog.at_level("INFO", logger="kpgen_proxy"):
        client.post("/akt_sertifikat", json=SOROV)
    assert "akt_sertifikat: holat=200" in caplog.text
    assert "Труба" not in caplog.text and "РОСС" not in caplog.text
