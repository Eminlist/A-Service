"""Chip label: exact chip code is always shown in parentheses."""
import telefon_detektoru as td


def test_exynos_s22():
    p = {"ro.soc.model": "s5e9925", "ro.board.platform": "universal9925",
         "ro.hardware": "s5e9925"}
    assert td.chip_from_props(p) == "Exynos 2200 ( s5e9925 )"


def test_qualcomm_soc_model():
    assert td.chip_from_props({"ro.soc.model": "SM6375"}) == "Snapdragon 695 ( SM6375 )"


def test_mediatek_known_and_unknown():
    assert td.chip_from_props({"ro.board.platform": "mt6877"}) == "Dimensity 900 ( MT6877 )"
    assert td.chip_from_props({"ro.board.platform": "mt6785"}) == "MediaTek ( MT6785 )"


def test_old_qualcomm_codename_keeps_exact_code():
    p = {"ro.board.platform": "atoll", "ro.hardware": "qcom"}
    assert td.chip_from_props(p) == "Snapdragon ( atoll )"


def test_exynos_numeric_platform():
    assert td.chip_from_props({"ro.board.platform": "exynos990"}) == "Exynos 990 ( exynos990 )"


def test_no_chip_returns_none():
    assert td.chip_from_props({}) is None
    assert td.chip_from_props({"ro.hardware": "qcom"}) is None


def test_logs_in_single_folder():
    import os
    assert os.path.dirname(td.LOG_PATH) == td.LOG_DIR
    assert os.path.basename(td.LOG_DIR) == "logs"
