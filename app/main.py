"""kpgen VPS proxy — FastAPI ilova.

Vazifasi: kpgen desktop dasturidan kelgan so'rovlarni Anthropic API'ga
yo'naltiradi (API kalit faqat shu serverda, kodda emas — CLAUDE.md §6).
"""

import base64
import binascii
import json
import logging
import re
from contextlib import asynccontextmanager
from io import BytesIO

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

from app import ai_json, anthropic_client, config, f2f3_kod, kategoriya_tekshir, kunlik_xarajat, loyiha_buyruq, loyiha_tavsiya, skan_spec
from app.anthropic_client import ProxyError, ask_claude, ask_claude_dwg_spec, ask_claude_read_spec, ask_claude_vision

# Faza-68-topshiriq (mijoz, 2026-09-11, "biz ko'r holda ishlayapmiz"):
# `logging.basicConfig()` ILGARI HECH QAYERDA chaqirilmagan edi — bu
# modul VA `anthropic_client.py`dagi barcha `_log.info(...)` chaqiruvlari
# (masalan /dwg_spec so'rovlari, tekshiruv natijalari) Python logging
# modulining standart xatti-harakati bo'yicha JIMGINA yo'qolardi (handler
# yo'q). journalctl'da xizmatning ISHGA TUSHISH xabari HAM ko'rinmasdi —
# kpgen (asosiy repo) tomonida `web/worker.py` diagnostikasida topilgan
# aynan shu muammo, bu yerda ham bir xil sabab bilan tuzatiladi. Daraja
# INFO (diagnostika uchun yetarli, shovqin emas).
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

_log = logging.getLogger("kpgen_proxy")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    _log.info("kpgen-proxy ishga tushdi")
    yield


app = FastAPI(title="kpgen-proxy", lifespan=_lifespan)


def _require_api_key(x_kpgen_api_key: str | None = Header(default=None)) -> None:
    """Xavfsizlik-auditi topilmasi (mijoz, 2026-09-24, kpgen CLAUDE.md
    §48 #8) — barcha 4 pullik endpoint'ga (`/health`ga EMAS) `Depends()`
    orqali qo'llanadi. `KPGEN_PROXY_API_KEY` sozlanmagan bo'lsa (proxy
    kodi deploy qilingan-u, kalit hali generatsiya qilinmagan bosqich)
    — tekshiruv NOOP, bosqichma-bosqich deploy xavfsiz bo'lishi uchun
    ATAYLAB shunday (`config.py`dagi izohga qarang)."""
    expected = config.get_proxy_api_key()
    if not expected:
        return
    if x_kpgen_api_key != expected:
        raise HTTPException(status_code=401, detail="Неверный или отсутствующий API-ключ")


# A8a: /loyiha_tavsiya (alohida modul) — boshqa pullik endpointlar bilan bir xil auth.
app.include_router(loyiha_tavsiya.router, dependencies=[Depends(_require_api_key)])
# kpgen matn bilan buyruq (27.11.2026)
app.include_router(loyiha_buyruq.router, dependencies=[Depends(_require_api_key)])
# kpgen Ф-2/Ф-3: AI norma kodi taklifi (27.11.2026)
app.include_router(f2f3_kod.router, dependencies=[Depends(_require_api_key)])
# kpgen (08.12.2026): /kategoriya_tekshir — КП qatorlari bo'limini tekshirish
app.include_router(kategoriya_tekshir.router, dependencies=[Depends(_require_api_key)])
# skan PDF beti rasmidan spetsifikatsiya (kpgen, 01.12.2026)
app.include_router(skan_spec.router, dependencies=[Depends(_require_api_key)])
# P9.5B: /ai_json — kpgen `ai/provayder.py` (kpgen_proxy) uchun umumiy tuzilgan javob.
app.include_router(ai_json.router, dependencies=[Depends(_require_api_key)])


_NUMBER_RE = re.compile(r"^\d+([.,]\d+)?$")

# Faza-45-topshiriq §B (haqiqiy xato #3, Мимар sinovi, 2026-09-08):
# promptda "faqat JSON, boshqa hech qanday matn yozma" deb qat'iy
# talab qilingan bo'lsa ham, model ba'zan JSON'ni tabiiy-til izohi va/
# yoki markdown ```json...``` kod bloki bilan o'rab qaytaradi — bunda
# `json.loads()` xom matnni to'g'ridan-to'g'ri qabul qila olmaydi.
# Bu — model "yolg'on" gapiryapti degani EMAS (Мимар sinovida model
# ICHKI JSON'i 100% to'g'ri edi, faqat qatlamlash muammosi bor edi) —
# shuning uchun buni "xato" deb rad etishdan ko'ra, JSON qismini xavfsiz
# ajratib olish to'g'riroq. Bu ajratib olingandan KEYIN ham xuddi
# avvalgidek qat'iy schema-tekshiruv (`DwgSpecResponse.model_validate`)
# ishlaydi — bu funksiya faqat qaysi qism JSON ekanini topadi, mazmunini
# tekshirmaydi.
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def _extract_json_object(raw: str) -> str:
    """Model javobidan JSON obyektini ajratib oladi — kod blokidagi,
    yoki matn ichidagi birinchi `{`dan oxirgi `}`gacha bo'lgan qismni.
    Hech narsa topilmasa xom matnni o'zgarishsiz qaytaradi (chaqiruvchi
    `json.loads()` baribir xato beradi va tushunarli qayta ishlanadi)."""
    stripped = raw.strip()

    fence_match = _JSON_FENCE_RE.search(stripped)
    if fence_match:
        return fence_match.group(1)

    first_brace = stripped.find("{")
    last_brace = stripped.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        return stripped[first_brace : last_brace + 1]

    return stripped


@app.exception_handler(Exception)
def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Server hech qachon qulamasin — kutilmagan har qanday xato ham
    tushunarli JSON bo'lib qaytadi."""
    return JSONResponse(status_code=500, content={"error": f"Kutilmagan server xatosi: {exc}"})


class ClassifyRequest(BaseModel):
    text: str = Field(min_length=1)


class ClassifyResponse(BaseModel):
    category: str


class VisionRequest(BaseModel):
    image_base64: str = Field(min_length=1)
    context: str = ""


class VisionResponse(BaseModel):
    value: str | None
    confidence: str  # "high" | "low"


class DwgElement(BaseModel):
    text: str = Field(min_length=1)
    x: float
    y: float
    layer: str


# Faza-45-topshiriq §B: bitta so'rovdagi elementlar soni chegaralanadi —
# xarajat/vaqt nazorati (kpgen tomonida ham chegaralanadi, bu — ikkinchi,
# server-tomon himoya qatlami, mijoz talabi).
_DWG_SPEC_MAX_ELEMENTS = 5000


class DwgSpecRequest(BaseModel):
    elements: list[DwgElement] = Field(min_length=1, max_length=_DWG_SPEC_MAX_ELEMENTS)


class DwgSpecPosition(BaseModel):
    naim: str = Field(min_length=1)
    ed: str = ""
    kol: float | None = None
    manba_matnlar: list[str] = Field(min_length=1)
    # Faza-45-topshiriq §B (haqiqiy xato #5, mijoz, 2026-09-08): "Поз."
    # ustunidagi pozitsiya belgisi (masalan "КЭ1", "В1") — kpgen tomonida
    # (`ai/dwg_ai.py`) qator chegarasini (band) aniqlash uchun ishlatiladi.
    # Yo'q/aniqlanmasa — null (bu pozitsiya keyin band-tekshiruvsiz rad
    # etiladi, "o'ylab topilgan" raqam bilan xato yasashdan ko'ra).
    belgi: str | None = None


class DwgSpecResponse(BaseModel):
    positions: list[DwgSpecPosition]


# Faza-72-topshiriq (mijoz, 2026-09-11): PDF/Excel sahifa-o'qish.
# Kpgen tomonidagi model — bu yerdagi Pydantic sxema FAQAT shakl-
# tekshiruvi (maydonlar to'g'ri turdami) — manba-matn bilan tekshirish
# (ASOSIY, T2) kpgen tomonida (`ai/read_spec.py`), chunki faqat u
# ASL matn-koordinata ro'yxatiga (bu so'rovni yuborgan) ega.
_READ_SPEC_MAX_WORDS = 4000


class ReadSpecWord(BaseModel):
    # Faza-72, 4-bosqich (mijoz, 2026-09-12, MANBA BOG'LANISHI): har
    # so'z/katakning o'zgarmas ID'si (Excel — katak koordinatasi,
    # masalan "P6"; PDF — so'z-indeksi, masalan "w42") — kpgen tomonida
    # (`ai/read_spec.py::excel_sozlar_qur`/`shadow.py::_pdf_sahifalar`)
    # yaratiladi. Model har chiqish maydoni uchun ANIQ shu ID(lar)ni
    # "manba" xaritasida ko'rsatishi SHART — tekshiruv (kpgen tomonida)
    # ENDI shu ID orqali, sahifa/bo'lak bo'ylab qidirmasdan ishlaydi.
    id: str = Field(min_length=1)
    matn: str = Field(min_length=1)
    x0: float
    y0: float
    x1: float
    y1: float


class ReadSpecRequest(BaseModel):
    image_base64: str = Field(min_length=1)
    sozlar: list[ReadSpecWord] = Field(min_length=1, max_length=_READ_SPEC_MAX_WORDS)
    sahifa_raqami: int = Field(ge=1)
    avvalgi_kontekst: str = "yo'q (birinchi sahifa)"


class ReadSpecRow(BaseModel):
    poz: str | None = None
    naim: str = Field(min_length=1)
    tip: str | None = None
    ed: str | None = None
    kol: str | None = None
    massa: str | None = None
    prim: str | None = None
    # Faza-72, 6-bosqich (mijoz, 2026-09-12, AI_READ=on jonli tekshiruvi):
    # vozduxovod qatorida ASOSIY "kol"/"ed" (uzunlik) DAN TASHQARI,
    # ALOHIDA katakda ko'pincha "Всего-1,14 кв.м." kabi maydon matni
    # ham beriladi (qoida yo'lida `parse_maydon_m2()` orqali allaqachon
    # o'qiladi, Faza-63) — model buni XOM matn sifatida (hisoblamasdan,
    # o'zgartirmasdan) shu yerga ko'chiradi, kpgen tomonida ("kv_writer/
    # parse_maydon_m2") songa aylantiriladi. Aksariyat qatorlarda BUNDAY
    # katak YO'Q — standart holat `null`.
    maydon_m2_matn: str | None = None
    # Faza-72, 4-bosqich (mijoz, 2026-09-12, MANBA BOG'LANISHI): har
    # maydon uchun ANIQ manba-ID(lar) — masalan
    # {"naim": ["P6", "Q6"], "tip": null, "ed": "R6", "kol": "S6",
    # "massa": null, "prim": null}. Eski `davom_qatorlari` (xom-matn
    # ko'chirish) va `manba_qator_raqamlari` (taxminiy qator-raqami)
    # BUTUNLAY ALMASHTIRILDI — endi "naim" bir nechta ID'dan (ko'p
    # qatorli/ustunli pozitsiya) to'g'ridan-to'g'ri yig'ilishi mumkin,
    # tekshiruv esa ANIQ shu ID'lardagi matnni o'qiydi.
    manba: dict[str, str | list[str] | None] = Field(default_factory=dict)
    # Faza-72, Band 2d (mijoz, 2026-09-12, chiqish-token tejash): model
    # ENDI faqat "o'rta"/"past" bo'lsa yozadi — maydon yo'q bo'lsa
    # standart "yuqori" (aksariyat qatorlar shunday) deb qabul qilinadi.
    ishonch: str = "yuqori"  # "yuqori" | "o'rta" | "past"
    izoh: str | None = None


class ReadSpecBolim(BaseModel):
    nom: str = ""
    qatorlar: list[ReadSpecRow] = Field(default_factory=list)


class ReadSpecOtkazib(BaseModel):
    matn: str
    sabab: str = ""


class ReadSpecResponse(BaseModel):
    sahifa: int
    bolimlar: list[ReadSpecBolim] = Field(default_factory=list)
    otkazib_yuborilgan: list[ReadSpecOtkazib] = Field(default_factory=list)
    # Faza-72, Band 1a (mijoz, 2026-09-12): chaqiruvchi tomon (kpgen,
    # run_shadow.py) haqiqiy xarajatni real vaqtda kuzatishi uchun —
    # taxminga tayanmasdan, har so'rovning o'z narxini bilib to'xtash
    # (--max-xarajat) imkonini beradi.
    usage: dict | None = None


_CLASSIFY_PROMPT = (
    "Sen ventilyatsiya jihozlari nomlarini tasniflaydigan yordamchisan. "
    "Quyidagi nomga eng mos keladigan qisqa kategoriya nomini rus tilida, "
    "boshqa hech qanday izohsiz, faqat kategoriya nomining o'zini qaytar:\n\n"
    "{text}"
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/classify", response_model=ClassifyResponse, dependencies=[Depends(_require_api_key)])
def classify(payload: ClassifyRequest):
    try:
        category = ask_claude(_CLASSIFY_PROMPT.format(text=payload.text))
    except ProxyError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc)})

    return ClassifyResponse(category=category)


@app.post("/vision", response_model=VisionResponse, dependencies=[Depends(_require_api_key)])
def vision(payload: VisionRequest):
    try:
        image_bytes = base64.b64decode(payload.image_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        return JSONResponse(status_code=422, content={"error": f"image_base64 buzuq: {exc}"})

    try:
        Image.open(BytesIO(image_bytes)).verify()
    except (UnidentifiedImageError, OSError) as exc:
        return JSONResponse(status_code=422, content={"error": f"image_base64 haqiqiy rasm emas: {exc}"})

    try:
        raw_value = ask_claude_vision(payload.image_base64, payload.context)
    except ProxyError as exc:
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc)})

    # Server-tomon QAT'IY validatsiya — modelning o'z ishonchini so'ramaymiz,
    # javob toza raqam bo'lsa "high", aks holda (shu jumladan "null") "low".
    cleaned = raw_value.strip()
    if _NUMBER_RE.match(cleaned):
        return VisionResponse(value=cleaned, confidence="high")

    return VisionResponse(value=None, confidence="low")


@app.post("/dwg_spec", response_model=DwgSpecResponse, dependencies=[Depends(_require_api_key)])
def dwg_spec(payload: DwgSpecRequest):
    """Faza-45-topshiriq §B: DXF'dan olingan xom matn+koordinata
    elementlaridan spetsifikatsiya jadvalini tiklaydi. Bu yerda FAQAT
    yengil format-tekshiruv (JSON to'g'ri, maydonlar bor) — manba-matn
    iqtiboslarining ASL elementlarga (matn VA koordinata bo'yicha)
    mosligini CHUQUR tekshirish kpgen tomonida (`ai/dwg_ai.py`),
    chunki faqat u ASL SvodRow modeliga yozish huquqiga ega."""
    elements_tsv = "\n".join(f"{e.text}\t{e.x:.1f}\t{e.y:.1f}\t{e.layer}" for e in payload.elements)
    _log.info("dwg_spec: %d element qabul qilindi", len(payload.elements))

    try:
        raw = ask_claude_dwg_spec(elements_tsv)
    except ProxyError as exc:
        _log.warning("dwg_spec: Anthropic chaqiruvi muvaffaqiyatsiz: %s", exc)
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc)})

    try:
        data = json.loads(_extract_json_object(raw))
        parsed = DwgSpecResponse.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        _log.warning("dwg_spec: model javobi JSON/schema xato: %s", exc)
        return DwgSpecResponse(positions=[])

    _log.info("dwg_spec: %d pozitsiya qaytarilmoqda", len(parsed.positions))
    return parsed


@app.post("/read_spec", response_model=ReadSpecResponse, dependencies=[Depends(_require_api_key)])
def read_spec(payload: ReadSpecRequest):
    """Faza-72-topshiriq: PDF/Excel spetsifikatsiya sahifasini (rasm +
    so'z-koordinata matni) AI yordamida tuzilmaga soladi. Bu yerda FAQAT
    yengil format-tekshiruv (Pydantic sxema) — manba-matn iqtiboslarining
    ASL so'zlarga mosligini CHUQUR tekshirish kpgen tomonida
    (`ai/read_spec.py`), xuddi `/dwg_spec` bilan bir xil tamoyil."""
    try:
        image_bytes = base64.b64decode(payload.image_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        return JSONResponse(status_code=422, content={"error": f"image_base64 buzuq: {exc}"})

    try:
        Image.open(BytesIO(image_bytes)).verify()
    except (UnidentifiedImageError, OSError) as exc:
        return JSONResponse(status_code=422, content={"error": f"image_base64 haqiqiy rasm emas: {exc}"})

    # Faza-72, 4-bosqich (mijoz, 2026-09-12): kunlik xarajat chegarasi —
    # Anthropic'ga SO'ROV YUBORISHDAN OLDIN tekshiriladi (chegaradan
    # keyingi so'rov hech qanday xarajat qilmaydi). Matn ANIQ "kunlik
    # xarajat chegarasi" iborasini o'z ichiga oladi — kpgen tomoni
    # (`ai/shadow.py`) buni boshqa 429 (masalan Anthropic rate-limit)
    # bilan ARALASHTIRMASLIK uchun shu matnga qarab aniqlaydi.
    if kunlik_xarajat.chegaraga_yetdimi():
        _log.warning("read_spec: kunlik AI xarajat chegarasiga yetildi, so'rov rad etildi")
        return JSONResponse(
            status_code=429,
            content={"error": "AI kunlik xarajat chegarasiga yetildi — ertaga qayta urinib ko'ring"},
        )

    # Faza-72, 4-bosqich (mijoz, 2026-09-12, MANBA BOG'LANISHI): ID —
    # BIRINCHI ustun, model har chiqish maydoni uchun aynan shu ID'ni
    # "manba" xaritasida qaytarishi kerak.
    sozlar_tsv = "\n".join(
        f"{w.id}\t{w.matn}\t{w.x0:.1f}\t{w.y0:.1f}\t{w.x1:.1f}\t{w.y1:.1f}" for w in payload.sozlar
    )
    _log.info(
        "read_spec: sahifa=%d, %d so'z qabul qilindi",
        payload.sahifa_raqami, len(payload.sozlar),
    )

    try:
        raw = ask_claude_read_spec(
            payload.image_base64, sozlar_tsv,
            sahifa_raqami=payload.sahifa_raqami,
            avvalgi_kontekst=payload.avvalgi_kontekst,
        )
    except ProxyError as exc:
        _log.warning("read_spec: Anthropic chaqiruvi muvaffaqiyatsiz: %s", exc)
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc)})

    try:
        data = json.loads(_extract_json_object(raw))
        parsed = ReadSpecResponse.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        # Faza-72, 3-bosqich yakunida topilgan haqiqiy xato (mijoz,
        # 2026-09-12): ILGARI bu yerda bo'sh ReadSpecResponse (ok=200)
        # qaytarilardi — kpgen tomonida "hech narsa topilmadi" (haqiqiy,
        # AI tasdiqlagan bo'sh natija) bilan "AI o'qiy olmadi" (JSON
        # buzuq/kesilgan, ko'pincha max_tokens yetishmasligi tufayli)
        # BIR-BIRIDAN AJRATILMAS edi — bu T3'ga (noaniqlik ochiq
        # ko'rsatilishi shart, jimgina yo'qolmasligi) TO'G'RIDAN-TO'G'RI
        # zid. Endi bu holat ANIQ xato (502) sifatida qaytariladi, xom
        # javobning boshi (birinchi 500 belgi) diagnostika uchun
        # qo'shiladi — `kpgen/ai/read_spec.py::oqi_sahifa()` buni
        # `None` sifatida ko'radi (mavjud tarmoq-xato yo'li bilan bir
        # xil), chaqiruvchi tomon "AI mavjud emas" deb izchil talqin
        # qiladi, "AI hech narsa topmadi" bilan ARALASHTIRMAYDI.
        _log.warning("read_spec: model javobi JSON/schema xato: %s", exc)
        return JSONResponse(
            status_code=502,
            content={
                "error": f"Model javobi JSON/schema sifatida buzuq: {exc}",
                "xom_javob_boshi": raw[:500],
            },
        )

    qator_soni = sum(len(b.qatorlar) for b in parsed.bolimlar)
    _log.info("read_spec: %d bo'lim, %d qator qaytarilmoqda", len(parsed.bolimlar), qator_soni)
    parsed.usage = anthropic_client.LAST_USAGE
    if anthropic_client.LAST_USAGE:
        jami = kunlik_xarajat.qoshish(anthropic_client.LAST_USAGE)
        _log.info("read_spec: bugungi jami AI xarajati $%.4f", jami)
    return parsed
