"""CSC change list: priority countries first, then phone codes, then everything else."""
import os

SRC = os.path.join(os.path.dirname(__file__), "..", "telefon_detektoru.py")


def _build(phone_codes, db_codes):
    text = open(SRC, encoding="utf-8").read()
    i = text.index("CSC_NAMES = {")
    j = text.index("CSC_PRIORITY = [")
    j = text.index("]", j) + 1
    ns = {}
    exec(text[i:j], ns)
    a = text.index("        csc_codes = list(CSC_PRIORITY)")
    b = text.index("                csc_codes.append(code)", a) + len("                csc_codes.append(code)")
    block = "\n".join(l[8:] for l in text[a:b].split("\n"))
    ns.update(phone_codes=phone_codes, csc_model="SM-G980F",
              csc_for_model=lambda m: (db_codes, "baza"), csc_src="")
    exec(block, ns)
    return ns["csc_codes"], ns["CSC_NAMES"]


def test_priority_first_then_phone_then_rest():
    codes, names = _build(["XID", "THL"], ["KOO"])
    assert codes[:16] == ["INS", "THL", "CAM", "MYM", "XXV", "EGY", "ILO", "BNG", "BKD",
                          "NPL", "SLK", "TUN", "LYS", "BTC", "LAO", "SEK"]
    assert codes[16] == "XID"            # phone code right after the priority list
    assert "KOO" in codes and "XAA" in codes
    assert len(codes) == len(set(codes))
    for c in ("CAM", "MYM", "BNG", "BKD", "NPL", "SLK", "TUN", "LYS", "BTC", "LAO"):
        assert c in names
