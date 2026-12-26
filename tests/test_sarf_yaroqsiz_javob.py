"""Javob yaroqsiz bo'lsa ham sarflangan pul kunlik hisobga kiradi — aynan bir marta (soxta Anthropic klienti)."""
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from app import anthropic_client, kunlik_xarajat

MATN = [NS(type="text", text="yarim")]


@pytest.mark.parametrize("content,stop", [(MATN, "max_tokens"), ([], "refusal"), (MATN, "end_turn")])
def test_yaroqsiz_javob_ham_sanaladi(content, stop):
    javob = NS(content=content, stop_reason=stop, usage=NS(input_tokens=1000, output_tokens=200))
    klient = NS(messages=NS(create=lambda **kw: javob))
    kunlik_xarajat._holat.update(sana=None, jami_dollar=0.0)
    with patch("app.anthropic_client.get_api_key", return_value="fake-key"), patch("app.anthropic_client.anthropic.Anthropic", return_value=klient):
        try:
            anthropic_client.ask_claude_tool(model="claude-sonnet-5", system="s", content=[], tool={"name": "javob"}, max_tokens=10, timeout=1)
        except anthropic_client.ProxyError:
            pass
    assert kunlik_xarajat.bugungi_xarajat() == pytest.approx((1000 * 2 + 200 * 10) / 1_000_000)


@pytest.mark.parametrize("chaqiruv", [
    lambda: anthropic_client.ask_claude("savol"),
    lambda: anthropic_client.ask_claude_vision("aGVsbG8=", "kontekst"),
    lambda: anthropic_client.ask_claude_dwg_spec("a\t1.0\t1.0\t0"),
])
def test_muvaffaqiyatli_chaqiruv_aynan_bir_marta_sanaladi(chaqiruv):
    javob = NS(content=[NS(type="text", text="5")], stop_reason="end_turn", usage=NS(input_tokens=1000, output_tokens=200))
    klient = NS(messages=NS(create=lambda **kw: javob))
    with patch("app.anthropic_client.get_api_key", return_value="fake-key"), patch("app.anthropic_client.anthropic.Anthropic", return_value=klient):
        with patch("app.anthropic_client.kunlik_xarajat.qoshish") as sanash:
            chaqiruv()
    sanash.assert_called_once()
    assert (sanash.call_args.args[0]["input_tokens"], sanash.call_args.args[0]["output_tokens"]) == (1000, 200)
