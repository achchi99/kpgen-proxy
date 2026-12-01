"""`POST /skan_spec` — skan (matn qatlami yo'q) PDF betining RASMIDAN spetsifikatsiya jadvalini ko'chirish
(kpgen klienti `kpgen/ai/skan_spec.py`; Asror, 01.12.2026: mijoz skan spetsifikatsiyalarni qo'lda Excel'ga o'girardi).

Model FAQAT ko'chiradi: hisoblamaydi, yig'maydi, tuzatmaydi; miqdor — XOM matn (son Python'da, kpgen tomonida).
Matn qatlami yo'q — manba-matn bilan tekshirib bo'lmaydi, shuning uchun kpgen har qatorni «проверьте» (sariq) qiladi.

Kontrakt:
  {image_base64 (PNG/JPEG, bet rasmi), sahifa_raqami, sxema_versiya?}
  → {"sahifa": n, "jadval_bor": bool,
     "qatorlar": [{"tur": "pozitsiya"|"guruh"|"bolim", "poz", "naim", "tip", "ed", "kol", "prim", "noaniq": [maydon…]}],
     "narx": $}
  tur: «pozitsiya» — oddiy qator; «guruh» — jadval ichidagi faqat-nomli sarlavha qatori («Воздуховод из … стали»),
  ostidagi qatorlar unga tegishli; «bolim» — bo'lim sarlavhasi («Отопление», «Вентиляция»).
  noaniq — o'qilishi shubhali maydonlar nomi (kpgen «Отчёт»da ko'rsatadi).

Maxfiylik: rasm SAQLANMAYDI va logga YOZILMAYDI (logda: bet, hajm, qator soni, narx, davomiylik, holat)."""

import base64
import binascii
import logging
import time
from io import BytesIO
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import anthropic_client, config, kunlik_xarajat
from app.anthropic_client import ProxyError

_log = logging.getLogger("kpgen_proxy")
router = APIRouter()

SXEMA_VERSIYA = 1
MAYDONLAR = ("poz", "naim", "tip", "ed", "kol", "prim")
_MAX_QATOR = 400
_MAX_MATN = 2000
_RASM_TURLARI = {"PNG": "image/png", "JPEG": "image/jpeg"}

_SYSTEM = (
    "Ты переписываешь таблицу спецификации оборудования и материалов (вентиляция, отопление, кондиционирование; "
    "форма ГОСТ 21.110) с отсканированной страницы. Твоя задача — ТОЛЬКО точно переписать строки таблицы.\n"
    "Правила:\n"
    "1. Ничего не вычисляй, не суммируй, не исправляй и не дополняй. Пиши ровно то, что напечатано в ячейке.\n"
    "2. Каждая строка таблицы — отдельная запись, сверху вниз, без пропусков и без повторов. Если текст наименования "
    "занимает несколько строк одной позиции — объедини его в одно наименование.\n"
    "3. Колонки: poz — «Позиция»; naim — «Наименование и техническая характеристика»; tip — «Тип, марка, обозначение "
    "документа»; ed — «Единица измерения»; kol — «Количество» (как напечатано, включая запятую и дробь «12/3,5»); "
    "prim — «Примечание». Колонки «Код», «Завод-изготовитель», «Масса» не переписывай. Пустая ячейка — пустая строка.\n"
    "4. tur: «pozitsiya» — обычная строка; «guruh» — строка внутри таблицы, где есть только наименование без единицы "
    "и количества, а строки под ней относятся к ней (например «Воздуховод из тонколистовой оцинкованной стали…», "
    "под ней «q=0.7мм 650х300», «То же 750х400», «в изоляции 800х500»); «bolim» — строка-заголовок на всю ширину таблицы: "
    "раздел («Отопление», «Вентиляция», «Кондиционирование») или обозначение системы («В-1», «П-1, П-2», "
    "«В-3 ÷ В-9») — каждую такую строку отдельной записью, в том порядке, как на странице.\n"
    "5. Строки вида «То же …», «в изоляции …», «q=0.5мм Ø160» переписывай как есть — не подставляй наименование сам.\n"
    "6. Символы и буквы — как в документе: если диаметр напечатан «Ф355» — пиши «Ф355», если «Ø355» — «Ø355»; «Щибер» не заменяй на «Шибер»; единицы «мп», «м²», «м³/ч» — как напечатано. Не путай 0 и О, 3 и 8, 1 и 7: "
    "если цифра или слово читаются неуверенно — перепиши лучший вариант и добавь имя этого поля в noaniq.\n"
    "7. Шапку таблицы, строку нумерации колонок (1 2 3 …), штамп, подписи, номера листов и текст вне таблицы не "
    "переписывай. Если на странице нет таблицы спецификации — jadval_bor=false и пустой список."
)


def _tool() -> dict:
    matn = {"type": "string"}
    return {
        "name": "skan_spetsifikatsiya",
        "description": "Строки таблицы спецификации со страницы, сверху вниз.",
        "input_schema": {
            "type": "object",
            "properties": {
                "jadval_bor": {"type": "boolean"},
                "qatorlar": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tur": {"type": "string", "enum": ["pozitsiya", "guruh", "bolim"]},
                            **{m: matn for m in MAYDONLAR},
                            "noaniq": {"type": "array", "items": {"type": "string", "enum": list(MAYDONLAR)}},
                        },
                        "required": ["tur", "naim"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["jadval_bor", "qatorlar"],
            "additionalProperties": False,
        },
    }


class SkanRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    image_base64: str | None = None
    sahifa_raqami: int = Field(default=1, ge=1, le=100000)
    sxema_versiya: int | None = None


class SkanQator(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tur: Literal["pozitsiya", "guruh", "bolim"]
    poz: str = Field(default="", max_length=_MAX_MATN)
    naim: str = Field(max_length=_MAX_MATN)
    tip: str = Field(default="", max_length=_MAX_MATN)
    ed: str = Field(default="", max_length=100)
    kol: str = Field(default="", max_length=100)
    prim: str = Field(default="", max_length=_MAX_MATN)
    noaniq: list[Literal["poz", "naim", "tip", "ed", "kol", "prim"]] = Field(default_factory=list)


class SkanJavob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jadval_bor: bool
    qatorlar: list[SkanQator] = Field(max_length=_MAX_QATOR)


def _xato(status: int, matn: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": matn})


def _rasm_tekshir(b64: str | None) -> tuple[bytes, str] | JSONResponse:
    if not b64:
        return _xato(422, "image_base64 обязателен")
    if len(b64) > (config.SKAN_MAX_RASM_BAYT * 4) // 3 + 8:      # dekodlashdan OLDIN
        return _xato(413, f"изображение больше {config.SKAN_MAX_RASM_BAYT} байт")
    try:
        bayt = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return _xato(422, "image_base64 повреждён")
    try:
        with Image.open(BytesIO(bayt)) as im:
            tur, (w, h) = im.format, im.size
            im.verify()
    except (UnidentifiedImageError, OSError):
        return _xato(422, "image_base64 — не изображение")
    if tur not in _RASM_TURLARI:
        return _xato(422, f"формат изображения {tur} не поддерживается (PNG, JPEG)")
    if max(w, h) > config.SKAN_MAX_RASM_TOMON:
        return _xato(413, f"изображение {w}×{h} больше {config.SKAN_MAX_RASM_TOMON} px по стороне")
    return bayt, _RASM_TURLARI[tur]


@router.post("/skan_spec")
def skan_spec(payload: SkanRequest):
    t0 = time.monotonic()

    def tugat(javob, hajm: int = 0, narx: float = 0.0, qator: int = 0):
        holat = javob.status_code if isinstance(javob, JSONResponse) else 200
        _log.info("skan_spec: sahifa=%d holat=%d hajm=%d qator=%d narx=$%.5f davomiylik=%.2fs",
                  payload.sahifa_raqami, holat, hajm, qator, narx, time.monotonic() - t0)
        return javob

    if payload.sxema_versiya not in (None, SXEMA_VERSIYA):
        return tugat(_xato(400, f"sxema_versiya {payload.sxema_versiya} не поддерживается (ожидается {SXEMA_VERSIYA})"))
    rasm = _rasm_tekshir(payload.image_base64)
    if isinstance(rasm, JSONResponse):
        return tugat(rasm)
    bayt, media = rasm
    hajm = len(bayt)

    # kunlik xarajat chegarasi — Anthropic'ga yuborishdan OLDIN (matn kpgen /read_spec bilan bir xil ibora)
    if kunlik_xarajat.chegaraga_yetdimi():
        return tugat(_xato(429, "AI kunlik xarajat chegarasiga yetildi — ertaga qayta urinib ko'ring"), hajm)

    content = [
        {"type": "image", "source": {"type": "base64", "media_type": media, "data": payload.image_base64}},
        {"type": "text", "text": f"Страница {payload.sahifa_raqami}. Перепиши строки таблицы спецификации."},
    ]
    try:
        xom, usage = anthropic_client.ask_claude_tool(
            model=config.SKAN_MODEL_NAME, system=_SYSTEM, content=content, tool=_tool(),
            max_tokens=config.SKAN_MAX_TOKENS, timeout=config.SKAN_TIMEOUT)
    except ProxyError as exc:
        return tugat(_xato(exc.status_code, str(exc)), hajm)

    narx = round(kunlik_xarajat.usage_narxi(usage), 6) if usage else 0.0     # pul sarflandi — javob yaroqsiz bo'lsa ham
    if usage:
        kunlik_xarajat.qoshish(usage)
    try:
        j = SkanJavob.model_validate(xom)
    except ValidationError as exc:
        sabab = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
        _log.warning("skan_spec: model javobi sxemaga mos emas")
        return tugat(_xato(502, f"ответ модели не соответствует схеме: {sabab}"), hajm, narx)
    qatorlar = [q.model_dump() for q in j.qatorlar]
    return tugat({"sahifa": payload.sahifa_raqami, "jadval_bor": j.jadval_bor, "qatorlar": qatorlar, "narx": narx},
                 hajm, narx, len(qatorlar))
