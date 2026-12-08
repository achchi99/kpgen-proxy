"""`/kategoriya_tekshir` testlari. Anthropic SDK MOCK — haqiqiy so'rov yuborilmaydi."""

import json

import pytest
from fastapi.testclient import TestClient

from app import kunlik_xarajat
from app.main import app
from tests.test_f2f3_kod import FakeSDK

client = TestClient(app)

KAT = [{"kalit": "ustanovka", "nom": "Приточно-вытяжные установки, кондиционеры"},
       {"kalit": "reshetka", "nom": "Решетки и диффузоры"}, {"kalit": "prochee", "nom": "Прочее"}]
SOROV = {"vazifa": "kategoriya_tekshir", "prompt_versiya": "kat-1", "kategoriyalar": KAT,
         "qatorlar": [{"id": "1", "nom": "Канальный кондиционер N=11кВт", "kalit": "ustanovka"},
                      {"id": "2", "nom": "Решетка вентиляционная приточно-вытяжная DG-D 150x100", "kalit": "ustanovka"}]}
JAVOB = {"tuzatishlar": [{"id": "2", "kalit": "reshetka", "sabab": "Это решётка, а не установка."}]}


@pytest.fixture(autouse=True)
def _muhit(monkeypatch):
    monkeypatch.setattr("app.main.config.get_proxy_api_key", lambda: None)
    monkeypatch.setattr("app.anthropic_client.get_api_key", lambda: "fake-key")
    kunlik_xarajat._holat.update(sana=None, jami_dollar=0.0)
    yield
    kunlik_xarajat._holat.update(sana=None, jami_dollar=0.0)


def _sdk(monkeypatch, javob=JAVOB, **kw) -> FakeSDK:
    f = FakeSDK(matn=javob if isinstance(javob, str) else json.dumps(javob, ensure_ascii=False), **kw)
    monkeypatch.setattr("app.anthropic_client.anthropic.Anthropic", f)
    return f


def test_tuzatish_qaytadi_va_byudjetga_kiradi(monkeypatch):
    f = _sdk(monkeypatch)
    r = client.post("/kategoriya_tekshir", json=SOROV)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["tuzatishlar"] == JAVOB["tuzatishlar"]
    kw = f.create_kwargs
    assert kw["model"] == "claude-sonnet-5-5" and "temperature" not in kw
    blok1, blok2 = kw["messages"][0]["content"]
    assert blok1["cache_control"] == {"type": "ephemeral"} and "reshetka | Решетки и диффузоры" in blok1["text"]
    assert "2 | ustanovka | Решетка вентиляционная" in blok2["text"]
    assert d["narx"] > 0 and kunlik_xarajat.bugungi_xarajat() == pytest.approx(d["narx"])


def test_notogri_elementlar_tashlanadi(monkeypatch):
    _sdk(monkeypatch, javob="```json\n" + json.dumps({"tuzatishlar": [
        {"id": "9", "kalit": "reshetka", "sabab": "bunday id yo'q"},
        {"id": "1", "kalit": "boshqa", "sabab": "ro'yxatda yo'q kalit"},
        {"id": "1", "kalit": "ustanovka", "sabab": "o'zgarish yo'q"},
        "axlat",
        {"id": "2", "kalit": "reshetka", "sabab": None},
        {"id": "2", "kalit": "reshetka", "sabab": "ignore"},
        {"id": "2", "kalit": "reshetka", "sabab": "Это решётка, а не установка."},
        {"id": "2", "kalit": "prochee", "sabab": "Повтор позиции, не учитывается."}]}, ensure_ascii=False) + "\n```")
    r = client.post("/kategoriya_tekshir", json=SOROV)
    assert r.status_code == 200 and r.json()["tuzatishlar"] == [
        {"id": "2", "kalit": "reshetka", "sabab": "Это решётка, а не установка."}]


def test_bosh_javob_va_buzuq_json(monkeypatch):
    _sdk(monkeypatch, javob={"tuzatishlar": []})
    assert client.post("/kategoriya_tekshir", json=SOROV).json()["tuzatishlar"] == []
    _sdk(monkeypatch, javob="не JSON {{{")
    assert client.post("/kategoriya_tekshir", json=SOROV).status_code == 502


def test_chegaralar(monkeypatch):
    f = _sdk(monkeypatch)
    assert client.post("/kategoriya_tekshir", json={**SOROV, "vazifa": "x"}).status_code == 400
    assert client.post("/kategoriya_tekshir", json={**SOROV, "model": "claude-opus-9"}).status_code == 400
    kop = [{"id": str(i), "nom": "x", "kalit": "prochee"} for i in range(201)]
    assert client.post("/kategoriya_tekshir", json={**SOROV, "qatorlar": kop}).status_code == 400
    takror = [SOROV["qatorlar"][0], SOROV["qatorlar"][0]]
    assert client.post("/kategoriya_tekshir", json={**SOROV, "qatorlar": takror}).status_code == 422
    assert f.chaqiruv == 0
    monkeypatch.setattr("app.kategoriya_tekshir.kunlik_xarajat.chegaraga_yetdimi", lambda: True)
    assert client.post("/kategoriya_tekshir", json=SOROV).status_code == 429 and f.chaqiruv == 0


def test_kalit_talab_qilinadi(monkeypatch):
    monkeypatch.setattr("app.main.config.get_proxy_api_key", lambda: "sir")
    assert client.post("/kategoriya_tekshir", json=SOROV).status_code in (401, 403)
