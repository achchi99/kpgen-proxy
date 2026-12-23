"""`POST /ai_json` — umumiy «rasm + matn → sxema bo'yicha JSON» so'rovi (kpgen klienti `kpgen/ai/provayder.py`, provayder
`kpgen_proxy`; birinchi foydalanuvchi — reja muharriridagi «Проверить с ИИ», Astra P9.5B, 23.12.2026).

Prompt, sxema va javobni TEKSHIRISH — kpgen tomonida (`reja_yordam.tekshir`): proxy faqat kalitni saqlaydi, hajmni cheklaydi,
kunlik xarajatni sanaydi. Javob — modelning tool-chaqiruvi (`input_schema` = kelgan sxema), JSON-matn qilib qaytariladi.

Kontrakt:
  {tizim, matn, sxema (JSON Schema, type=object), rasmlar_base64: [PNG/JPEG, ≤ 4], max_tokens?, model?}
  → {"matn": "<JSON>", "kirish_token": n, "chiqish_token": n, "model": "...", "stop_reason": null, "narx": $}
  model — faqat narxi ma'lum (`kunlik_xarajat.NARXLAR`) model qabul qilinadi; boshqasi yoki bo'sh — `AI_JSON_MODEL_NAME`.

Maxfiylik: rasm, matn va javob SAQLANMAYDI va logga YOZILMAYDI (logda: hajm, rasm soni, token, narx, davomiylik, holat)."""

import json
import logging
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app import anthropic_client, config, kunlik_xarajat
from app.anthropic_client import ProxyError
from app.skan_spec import _rasm_tekshir, _xato

_log = logging.getLogger("kpgen_proxy")
router = APIRouter()

_MAX_RASM, _MAX_MATN, _MAX_SXEMA = 4, 60_000, 20_000


class AiJsonRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tizim: str = Field(min_length=1, max_length=_MAX_MATN)
    matn: str = Field(min_length=1, max_length=_MAX_MATN)
    sxema: dict
    rasmlar_base64: list[str] = Field(default_factory=list, max_length=_MAX_RASM)
    max_tokens: int = Field(default=4000, ge=256, le=16000)
    model: str = ""


@router.post("/ai_json")
def ai_json(payload: AiJsonRequest):
    t0 = time.monotonic()
    model = payload.model if payload.model in kunlik_xarajat.NARXLAR else config.AI_JSON_MODEL_NAME

    def tugat(javob, usage: dict | None = None, narx: float = 0.0):
        holat = javob.status_code if isinstance(javob, JSONResponse) else 200
        u = usage or {}
        _log.info("ai_json: holat=%d model=%s rasm=%d matn=%d kirish=%d chiqish=%d narx=$%.5f davomiylik=%.2fs", holat, model,
                  len(payload.rasmlar_base64), len(payload.matn), u.get("input_tokens", 0), u.get("output_tokens", 0), narx,
                  time.monotonic() - t0)
        return javob

    if payload.sxema.get("type") != "object" or len(json.dumps(payload.sxema)) > _MAX_SXEMA:
        return tugat(_xato(422, "sxema: нужен JSON Schema с type=object, не больше 20 КБ"))
    content = []
    for b64 in payload.rasmlar_base64:
        rasm = _rasm_tekshir(b64)
        if isinstance(rasm, JSONResponse):
            return tugat(rasm)
        content.append({"type": "image", "source": {"type": "base64", "media_type": rasm[1], "data": b64}})
    content.append({"type": "text", "text": payload.matn})

    if kunlik_xarajat.chegaraga_yetdimi():      # Anthropic'ga yuborishdan OLDIN
        return tugat(_xato(429, "AI kunlik xarajat chegarasiga yetildi — ertaga qayta urinib ko'ring"))
    tool = {"name": "javob", "description": "Структурированный ответ по заданной схеме.", "input_schema": payload.sxema}
    try:
        xom, usage = anthropic_client.ask_claude_tool(model=model, system=payload.tizim, content=content, tool=tool,
                                                      max_tokens=payload.max_tokens, timeout=config.AI_JSON_TIMEOUT)
    except ProxyError as exc:
        return tugat(_xato(exc.status_code, str(exc)))
    narx = round(kunlik_xarajat.usage_narxi(usage), 6) if usage else 0.0     # pul sarflandi — javob yaroqsiz bo'lsa ham
    if usage:
        kunlik_xarajat.qoshish(usage)
    if not isinstance(xom, dict):
        return tugat(_xato(502, "ответ модели не является объектом JSON"), usage, narx)
    u = usage or {}
    kirish = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
    return tugat({"matn": json.dumps(xom, ensure_ascii=False), "kirish_token": kirish, "chiqish_token": u.get("output_tokens", 0),
                  "model": model, "stop_reason": None, "narx": narx}, usage, narx)
