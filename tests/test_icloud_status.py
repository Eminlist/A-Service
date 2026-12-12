"""Find My / Activation Lock wording: an Unactivated phone with IsAssociated=False
must NOT be shown as "təmiz" (clean) — that case is unverified, not clean."""
import os

SRC = os.path.join(os.path.dirname(__file__), "..", "telefon_detektoru.py")


def _fmip(find_my, activation):
    text = open(SRC, encoding="utf-8").read()
    start = text.index('if tr.get("find_my") is not None:')
    end = text.index("if ex.get(\"jailbreak\")")
    block = text[start:end]
    info = {}
    ns = {"tr": {"find_my": find_my}, "ex": {"activation": activation}, "info": info}
    exec(block, ns)
    return info.get("fmip")


def test_find_my_on():
    assert "AÇIQ" in _fmip(True, "Activated")


def test_find_my_off_activated_is_clean():
    assert "SÖNÜLÜ" in _fmip(False, "Activated")


def test_find_my_off_unactivated_is_not_claimed_clean():
    result = _fmip(False, "Unactivated")
    assert "təmiz" not in result.lower()
    assert "NAMƏLUM" in result
