"""Field order of the phone info block (Samsung vs other Androids).

telefon_detektoru.py needs Windows modules at import time, so the ordering code
is extracted from the source text and executed on its own."""
import os
import re

SRC = os.path.join(os.path.dirname(__file__), "..", "telefon_detektoru.py")


def _load():
    text = open(SRC, encoding="utf-8").read()
    start = text.index("BASIC_LABELS = [")
    end = text.index("def arrange_block")
    end = text.index("\n\n\n", end)
    ns = {"_LABELS_I18N": {}}
    exec(text[start:end], ns)
    return ns["arrange_block"]


arrange = _load()


def _labels(block):
    return [ln.split(" : ", 1)[0] for ln in block.split("\n")]


SAMSUNG_IN = ["Casus proqram : yox", "SN : X", "Root : Yoxdur", "RAM : 8 GB", "Bəyan : ✘",
              "IMEI 2 : 2", "CSC : XID", "Model : SM-G980F (Samsung S20)", "Bit : N",
              "OneUI version : 5.1", "Codename : x1s", "Android version : 13",
              "IMEI 1 : 1", "FRP : OFF", "Bootloader : Bağlı", "Yaddaş : 128 GB",
              "CPU : Exynos", "AP version : A", "Wi-Fi MAC : m", "Sensor : hamısı var"]


def test_samsung_order():
    out = arrange("\n".join(SAMSUNG_IN), show_all=True, opened=True)
    assert _labels(out) == [
        "Model", "Codename", "Bit", "IMEI 1", "IMEI 2", "CPU", "CSC", "FRP",
        "Android version", "OneUI version", "Bootloader", "RAM", "Yaddaş", "Root",
        "Bəyan", "SN", "AP version", "Sensor", "Casus proqram", "Wi-Fi MAC"]


def test_samsung_collapsed_keeps_detail_hidden():
    out = arrange("\n".join(SAMSUNG_IN), show_all=False, opened=False)
    labels = _labels(out)
    assert labels[-1].startswith("Ətraflı") and "Root" in labels and "Bəyan" not in labels


def test_other_android_order():
    block = "\n".join(["Region/Model № : R", "Casus proqram : yox", "Root : Yoxdur",
                        "Yaddaş : 64 GB", "FRP : ON", "Bootloader : Açıq", "CPU : SD",
                        "Android : 13", "MIUI : 14", "IMEI 2 : 2", "IMEI 1 : 1",
                        "Kod : K", "Codename : c", "Model : Redmi", "Patch : p",
                        "Batareya : 90%", "RAM : 4 GB"])
    out = arrange(block, show_all=True, opened=True)
    assert _labels(out) == [
        "Model", "Codename", "Kod", "IMEI 1", "IMEI 2", "MIUI", "Android", "CPU",
        "Bootloader", "FRP", "RAM", "Yaddaş", "Root", "Batareya", "Patch",
        "Casus proqram", "Region/Model №"]
