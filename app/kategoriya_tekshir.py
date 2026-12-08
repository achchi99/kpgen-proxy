"""`POST /kategoriya_tekshir` — kpgen: КП «Оборудование» qatorlari bo'limini IKKINCHI KO'Z bilan tekshirish (08.12.2026;
klient `kpgen/ai/kategoriya_tekshir.py`).

Qoida yo'li (kalit so'zlar) har qatorga bo'lim qo'yadi; model faqat YAQQOL xatoni qaytaradi (masalan «Решетка
вентиляционная приточно-вытяжная» — «установки»da). Model hisob qilmaydi, nom/miqdorni o'zgartirmaydi; bo'lim kaliti
so'rovdagi ro'yxatdan bo'lishi shart (bu yerda ham, kpgen'da ham tekshiriladi). Kontrakt:

  {vazifa: "kategoriya_tekshir", model, prompt_versiya,
   kategoriyalar: [{kalit, nom}], qatorlar: [{id, nom, kalit}]}        # ≤ 200 qator
  → {"tuzatishlar": [{"id", "kalit", "sabab"}], "narx": $}             # faqat o'zgartirish kerak bo'lganlari

Maxfiylik: qator nomlari logga YOZILMAYDI — faqat son, hajm, narx, davomiylik, holat."""

import json
import logging
import re
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import anthropic_client, config, kunlik_xarajat
from app.anthropic_client import ProxyError

_log = logging.getLogger("kpgen_proxy")

router = APIRouter()

MAX_QATOR = 200
MAX_KATEGORIYA = 120
SABAB_MAX = 200

_SYSTEM = (
    "Ты — инженер по вентиляции и кондиционированию, проверяешь коммерческое предложение. Программа по ключевым словам\n"
    "разложила позиции оборудования по разделам. Найди позиции, которые ЯВНО попали не в свой раздел, и укажи для них\n"
    "правильный раздел из списка. Правила:\n"
    "1. Раздел определяет главное существительное названия (что это за изделие), а не прилагательные и не слова из\n"
    "   описания: «Решетка вентиляционная приточно-вытяжная» — решётка, а не установка; «Шкаф управления приточной\n"
    "   установкой» — шкаф автоматики; «Гибкая вставка к вентилятору» — не вентилятор.\n"
    "2. Возвращай ТОЛЬКО явные ошибки. Если позиция стоит допустимо, если сомневаешься или подходящего раздела в\n"
    "   списке нет — не возвращай её.\n"
    "3. Не переноси позиции в раздел «Прочее» и не переноси между «Заслонки и клапаны» и водяной арматурой: клапан,\n"
    "   заслонка или затвор с Ду/DN/PN, резьбой или дюймовым размером — это вода (сантехника), так задумано.\n"
    "4. Не меняй раздел у строк состава, начинающихся с «-» или «в том числе».\n"
    "5. \"kalit\" — только точный ключ раздела из списка. \"sabab\" — одна короткая фраза по-русски: что это за\n"
    "   изделие и почему раздел другой. Если не можешь назвать причину — не включай позицию в ответ.\n"
    "6. Позиция вида «оборудование A - принадлежность B» (комплект) остаётся в разделе оборудования A.\n"
    "Ответ — только JSON: {\"tuzatishlar\": [{\"id\": \"...\", \"kalit\": \"...\", \"sabab\": \"...\"}]}. Если ошибок нет —\n"
    "{\"tuzatishlar\": []}."
)


class Kategoriya(BaseModel):
    kalit: str = Field(min_length=1, max_length=60)
    nom: str = Field(default="", max_length=200)


class Qator(BaseModel):
    id: str = Field(min_length=1, max_length=20)
    nom: str = Field(default="", max_length=600)
    kalit: str = Field(min_length=1, max_length=60)


class TekshirRequest(BaseModel):
    vazifa: str
    model: str | None = None
    prompt_versiya: str | None = None
    kategoriyalar: list[Kategoriya] = Field(min_length=2)
    qatorlar: list[Qator] = Field(min_length=1)


_SABAB_RE = re.compile(r"[А-Яа-яЁё]{3,}.*[А-Яа-яЁё]{3,}", re.DOTALL)
_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def _json_ol(xom: str):
    s = xom.strip()
    m = _FENCE.search(s)
    if m:
        s = m.group(1)
    else:
        a, b = s.find("{"), s.rfind("}")
        if a != -1 and b > a:
            s = s[a:b + 1]
    return json.loads(s)


def _tekshir(data, joriy: dict[str, str], kalitlar: set[str]) -> list[dict]:
    """id — so'rovdagi; kalit — ro'yxatdagi va joriysidan FARQLI; noto'g'ri element tashlanadi (takror id — birinchisi)."""
    if not isinstance(data, dict) or not isinstance(data.get("tuzatishlar"), list):
        raise ValueError("«tuzatishlar» ro'yxati yo'q")
    chiqish, korilgan = [], set()
    for t in data["tuzatishlar"]:
        if not isinstance(t, dict):
            continue
        id_, kalit, sabab = t.get("id"), t.get("kalit"), t.get("sabab")
        if not isinstance(id_, str) or id_ not in joriy or id_ in korilgan:
            continue
        if not isinstance(kalit, str) or kalit not in kalitlar or kalit == joriy[id_]:
            continue
        if not isinstance(sabab, str) or not _SABAB_RE.search(sabab):
            continue      # sababsiz/«ignore» tuzatish — model o'zi ishonmagan (jonli sinov, 08.12.2026)
        korilgan.add(id_)
        chiqish.append({"id": id_, "kalit": kalit, "sabab": sabab[:SABAB_MAX]})
    return chiqish


def _xato(status: int, matn: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": matn})


@router.post("/kategoriya_tekshir")
def kategoriya_tekshir(payload: TekshirRequest):
    t0 = time.monotonic()
    hajm = len(payload.model_dump_json().encode())

    def tugat(javob, soni: int = 0, narx: float = 0.0):
        holat = javob.status_code if isinstance(javob, JSONResponse) else 200
        _log.info("kategoriya_tekshir: holat=%d qator=%d tuzatish=%d hajm=%d narx=$%.5f davomiylik=%.2fs",
                  holat, len(payload.qatorlar), soni, hajm, narx, time.monotonic() - t0)
        return javob

    if payload.vazifa != "kategoriya_tekshir":
        return tugat(_xato(400, "неизвестная vazifa (kategoriya_tekshir)"))
    model = payload.model or config.KATEGORIYA_MODEL_NAME
    if model not in config.KATEGORIYA_RUXSAT_MODELLAR:
        return tugat(_xato(400, "model не разрешён"))
    if len(payload.qatorlar) > MAX_QATOR:
        return tugat(_xato(400, f"qatorlar: не более {MAX_QATOR} строк за запрос"))
    if len(payload.kategoriyalar) > MAX_KATEGORIYA:
        return tugat(_xato(400, f"kategoriyalar: не более {MAX_KATEGORIYA}"))
    idlar = [q.id for q in payload.qatorlar]
    if len(set(idlar)) != len(idlar):
        return tugat(_xato(422, "qatorlar: id повторяются"))
    kalitlar = {k.kalit for k in payload.kategoriyalar}

    if kunlik_xarajat.chegaraga_yetdimi():
        return tugat(_xato(429, "AI kunlik xarajat chegarasiga yetildi — ertaga qayta urinib ko'ring"))

    content = [
        # bo'limlar ro'yxati har so'rovda bir xil — prompt caching
        {"type": "text", "text": "Разделы (kalit | название):\n"
         + "\n".join(f"{k.kalit} | {k.nom}" for k in payload.kategoriyalar), "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "Позиции (id | текущий раздел | название):\n"
         + "\n".join(f"{q.id} | {q.kalit} | {q.nom}" for q in payload.qatorlar)},
    ]
    try:
        xom, usage = anthropic_client.ask_claude_matn(
            model=model, system=_SYSTEM, content=content,
            max_tokens=config.KATEGORIYA_MAX_TOKENS, timeout=config.KATEGORIYA_TIMEOUT)
    except ProxyError as exc:
        return tugat(_xato(exc.status_code, str(exc)))

    narx = round(kunlik_xarajat.usage_narxi(usage), 6) if usage else 0.0
    if usage:
        kunlik_xarajat.qoshish(usage)
    try:
        tuzatishlar = _tekshir(_json_ol(xom), {q.id: q.kalit for q in payload.qatorlar}, kalitlar)
    except ValueError as exc:
        _log.warning("kategoriya_tekshir: model javobi JSON/sxema xato: %s", exc)
        return tugat(_xato(502, f"Model javobi JSON sifatida buzuq: {exc}"), 0, narx)
    return tugat({"tuzatishlar": tuzatishlar, "narx": narx}, len(tuzatishlar), narx)
