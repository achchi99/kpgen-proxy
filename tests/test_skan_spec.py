"""`/skan_spec` testlari. Anthropic SDK MOCK — haqiqiy so'rov yuborilmaydi (model aniqligi bu yerda TEKSHIRILMAYDI)."""

from tests.conftest import soralgan_tool
import base64
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config, kunlik_xarajat
from app.main import app

client = TestClient(app)

JAVOB = {"jadval_bor": True, "qatorlar": [
    {"tur": "bolim", "naim": "Вентиляция"},
    {"tur": "pozitsiya", "poz": "П-1", "naim": "Канальный вентилятор N=0,15кВт", "tip": "VC-200", "ed": "шт", "kol": "1"},
    {"tur": "guruh", "naim": "Воздуховод из тонколистовой оцинкованной стали по ГОСТ 14918-80"},
    {"tur": "pozitsiya", "naim": "q=0.7мм 650х300", "ed": "м", "kol": "26"},
    {"tur": "pozitsiya", "naim": "в изоляции 800х500", "ed": "м", "kol": "2", "noaniq": ["kol"]},
]}


def _b64(w=400, h=300, fmt="PNG") -> str:
    buf = BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode()


class FakeSDK:
    def __init__(self, tool_input=None, usage=(3000, 800)):
        self.tool_input, self.usage, self.create_kwargs = tool_input, usage, {}

    def __call__(self, **kw):
        messages = MagicMock()
        messages.create.side_effect = self._create
        return SimpleNamespace(messages=messages)

    def _create(self, **kw):
        self.create_kwargs = kw
        blok = SimpleNamespace(type="tool_use", name=kw["tools"][0]["name"], input=self.tool_input, id="t1")
        return SimpleNamespace(content=[blok], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=self.usage[0], output_tokens=self.usage[1]))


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


def test_qatorlar_ozgarishsiz_qaytadi_va_narx_hisoblanadi(monkeypatch):
    f = _sdk(monkeypatch, tool_input=JAVOB)
    r = client.post("/skan_spec", json={"image_base64": _b64(), "sahifa_raqami": 3, "sxema_versiya": 1})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["sahifa"] == 3 and d["jadval_bor"] is True and len(d["qatorlar"]) == 5
    assert d["qatorlar"][3] == {"tur": "pozitsiya", "poz": "", "naim": "q=0.7мм 650х300", "tip": "", "ed": "м",
                                "kol": "26", "prim": "", "noaniq": []}
    assert d["qatorlar"][4]["noaniq"] == ["kol"]
    assert d["narx"] > 0 and kunlik_xarajat._holat["jami_dollar"] == pytest.approx(d["narx"])
    kw = f.create_kwargs
    assert kw["model"] == config.SKAN_MODEL_NAME and soralgan_tool(kw) == "skan_spetsifikatsiya"
    assert kw["messages"][0]["content"][0]["type"] == "image"
    assert "не вычисляй" in kw["system"]


def test_jadval_yoq(monkeypatch):
    _sdk(monkeypatch, tool_input={"jadval_bor": False, "qatorlar": []})
    d = client.post("/skan_spec", json={"image_base64": _b64()}).json()
    assert d["jadval_bor"] is False and d["qatorlar"] == []


@pytest.mark.parametrize("javob", [
    {"jadval_bor": True, "qatorlar": [{"tur": "boshqa", "naim": "x"}]},
    {"jadval_bor": True, "qatorlar": [{"tur": "pozitsiya", "naim": "x", "summa": "5"}]},
    {"qatorlar": []},
    "matn",
])
def test_sxemaga_mos_bolmagan_javob_502_va_narx_hisobga_kiradi(monkeypatch, javob):
    _sdk(monkeypatch, tool_input=javob)
    r = client.post("/skan_spec", json={"image_base64": _b64()})
    assert r.status_code == 502 and kunlik_xarajat._holat["jami_dollar"] > 0


def test_rasm_tekshiruvlari(monkeypatch):
    f = _sdk(monkeypatch, tool_input=JAVOB)
    assert client.post("/skan_spec", json={}).status_code == 422
    assert client.post("/skan_spec", json={"image_base64": "@@@"}).status_code == 422
    assert client.post("/skan_spec", json={"image_base64": base64.b64encode(b"salom").decode()}).status_code == 422
    assert client.post("/skan_spec", json={"image_base64": _b64(fmt="GIF")}).status_code == 422
    monkeypatch.setattr(config, "SKAN_MAX_RASM_TOMON", 300)
    assert client.post("/skan_spec", json={"image_base64": _b64(400, 200)}).status_code == 413
    assert client.post("/skan_spec", json={"image_base64": _b64(), "sxema_versiya": 9}).status_code == 400
    assert f.create_kwargs == {}          # hech biri Anthropic'ga yetib bormagan


def test_kunlik_chegara_429(monkeypatch):
    f = _sdk(monkeypatch, tool_input=JAVOB)
    monkeypatch.setattr(kunlik_xarajat, "chegaraga_yetdimi", lambda: True)
    r = client.post("/skan_spec", json={"image_base64": _b64()})
    assert r.status_code == 429 and "kunlik xarajat" in r.json()["error"] and f.create_kwargs == {}


def test_kalit_talab_qilinadi(monkeypatch):
    monkeypatch.setattr("app.main.config.get_proxy_api_key", lambda: "sir")
    assert client.post("/skan_spec", json={"image_base64": _b64()}).status_code in (401, 403)
