"""
Telefon Detektoru (Universal)
-------------------------------
Kompüterə hər hansı telefon USB ilə qoşulanda (adi rejimdə, MTP rejimində,
ya da flash/EDL rejimində - Qualcomm/MediaTek/Spreadtrum portu kimi),
avtomatik tanıyıb kiçik bir pəncərədə göstərir.

TƏLƏB OLUNAN QURULUŞ (bir dəfəlik):
    pip install wmi pywin32 pyserial comtypes

SAMSUNG MODEL TANIMA (AT+DEVCONINFO):
    Samsung telefonları MTP rejimində qoşulanda Windows-a "SAMSUNG Mobile
    USB Modem (COMxx)" adlı əlavə bir port da verir. SamFW/Z3X kimi alətlər
    məhz bu porta "AT+DEVCONINFO" əmri göndərib model kodunu (SM-...) oradan
    oxuyur — bu proqram da eyni üsulu tətbiq edir. Bunun üçün Samsung-un
    rəsmi USB drayveri (Samsung USB Driver for Mobile Phones) quraşdırılmış
    olmalıdır, əks halda bu port ümumiyyətlə yaranmır.

FASTBOOT TANIMA (könüllü, amma tövsiyə olunur):
    Fastboot rejimindəki telefonun codename-ni (məs. Xiaomi: "fleur",
    Huawei/Honor: "WMO-LX1") görmək üçün Android Platform-Tools lazımdır:
      1) https://developer.android.com/tools/releases/platform-tools saytından yükləyin
      2) Açılan qovluğu (içində fastboot.exe var) Windows PATH-a əlavə edin
    Fastboot tapılmasa, proqram sadəcə bu funksiyanı söndürür, qalanı işləyir.

İŞLƏTMƏ:
    python telefon_detektoru.py

Pəncərə ekranın sağ yuxarı küncündə açılır və "topmost" (həmişə üstdə) olur.
"""

import os
import re
import json
import sys
import time
import shutil
import traceback
import socket
import struct
import subprocess
import tempfile
import ctypes
import threading
import concurrent.futures
from datetime import datetime

try:
    import wmi
except ImportError:
    print("Xəta: 'wmi' kitabxanası tapılmadı. Əvvəlcə: pip install wmi pywin32")
    sys.exit(1)

# Samsung-un "Mobile USB Modem" portuna AT+DEVCONINFO göndərib model kodunu
# oxumaq üçün lazımdır. Yoxdursa, bu funksiya sadəcə söndürülür.
try:
    import serial
except ImportError:
    serial = None

# Fastboot rejimini tanımaq üçün fastboot.exe lazımdır (Android Platform-Tools).
# Yoxdursa, bu funksiya sadəcə söndürülür, proqramın qalanı normal işləyir.
def _app_version() -> str:
    """Başlıqdakı versiya çipi: EXE-nin yığılma tarixi — hər yeni yığmada özü
    dəyişir. Tarix yığılanda EXE-nin İÇİNƏ yazılır (build_stamp.txt, spec
    faylı yaradır) — fayl kopyalananda/zip-dən çıxanda dəyişmir. Yoxdursa
    (məs. .py kimi işləyəndə) faylın tarixi."""
    try:
        stamp = os.path.join(getattr(sys, "_MEIPASS", ""), "build_stamp.txt")
        if getattr(sys, "frozen", False) and os.path.isfile(stamp):
            with open(stamp, encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                return text
    except Exception:
        pass
    try:
        path = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%d.%m.%y %H:%M")
    except Exception:
        return "S25-41"


APP_VERSION = _app_version()   # yeni versiyanın işlədiyini yoxlamaq üçün (yeniləmə üçün tarix)
APP_RELEASE = "3.1.3 Rev. 003"  # başlıqda göstərilən proqram versiyası


def find_tool(name):
    """fastboot / adb alətini axtarır: əvvəl PATH, sonra proqramın öz qovluğu
    (və onun 'platform-tools' alt qovluğu), sonra ümumi yerlər."""
    found = shutil.which(name)
    if found:
        return found

    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)      # EXE-nin qovluğu
    else:
        base = os.path.dirname(os.path.abspath(__file__))

    home = os.path.expanduser("~")
    candidates = [
        base,
        os.path.join(base, "platform-tools"),
        os.path.join(base, "..", "platform-tools"),
        r"C:\platform-tools",
        r"C:\adb",
        r"C:\Android\platform-tools",
        os.path.join(home, "platform-tools"),
        os.path.join(home, "Desktop", "platform-tools"),
        os.path.join(home, "Downloads", "platform-tools"),
        os.path.join(home, "AppData", "Local", "Android", "Sdk", "platform-tools"),
    ]
    for folder in candidates:
        path = os.path.normpath(os.path.join(folder, name + ".exe"))
        if os.path.isfile(path):
            return path
    return None


FASTBOOT_EXE = find_tool("fastboot")
ADB_EXE = find_tool("adb")

# Öz ADB serverimiz AYRI portda. Hamı 5037-ni işlədəndə başqa proqramın (XRY,
# UnlockTool, Mi Flash...) fərqli versiyalı serveri ilə "dalaşırdı": biri digərini
# söndürür, telefon gəlib-gedirdi. Mühit dəyişəni bütün adb çağırışlarına keçir.
ADB_PORT = 5038
os.environ["ANDROID_ADB_SERVER_PORT"] = str(ADB_PORT)

# adb-ni ardıcıl işlət: biri oxuyarkən digəri serveri söndürməsin
_ADB_LOCK = threading.RLock()
_ADB_WAITING = {"on": False}   # telefonda "USB debugging-ə icazə" gözlənilir

# İzole ADB server prosesi (port 5038) — yalnız bizim serverimiz, başqa alətləri toxunmur
_ADB_SERVER_PROC = None
_ADB_SERVER_STARTED = False


def _adb_server_start() -> bool:
    """İzole ADB serveri (port 5038) subprocess kimi başlatır. Uğurlu olarsa True qaytarır."""
    global _ADB_SERVER_PROC, _ADB_SERVER_STARTED
    if not ADB_EXE or _ADB_SERVER_STARTED:
        return _ADB_SERVER_PROC is not None
    try:
        # adb -a -P 5038 server nodaemon — foreground-da işləyir, stdout/stderr-ni oxuyuruq
        _ADB_SERVER_PROC = subprocess.Popen(
            [ADB_EXE, "-a", "-P", str(ADB_PORT), "server", "nodaemon"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        # Serverin hazır olmasını gözlə (maks 3 saniyə)
        for _ in range(30):
            if _port_listening(ADB_PORT):
                _ADB_SERVER_STARTED = True
                return True
            time.sleep(0.1)
        # Server başlamadı — prosesi bağla
        _adb_server_stop()
        return False
    except Exception as e:
        log_error("_adb_server_start", e)
        return False


def _adb_server_stop():
    """İzole ADB serverini yumuşaq bağlayır."""
    global _ADB_SERVER_PROC, _ADB_SERVER_STARTED
    if _ADB_SERVER_PROC is not None:
        try:
            _ADB_SERVER_PROC.terminate()
            _ADB_SERVER_PROC.wait(timeout=3)
        except Exception:
            try:
                _ADB_SERVER_PROC.kill()
            except Exception:
                pass
        _ADB_SERVER_PROC = None
    _ADB_SERVER_STARTED = False


def _adb_server_ensure():
    """Server işləyirsə heç nə etmir, yoxdursa başlatır."""
    if not _ADB_SERVER_STARTED or not _port_listening(ADB_PORT):
        _adb_server_start()


def _port_listening(port: int) -> bool:
    """Lokal portda server var? (yoxdursa 'adb devices' yeni server açardı)"""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def adb_release():
    """Öz ADB serverimizi söndürür — telefonun USB-si başqa proqramlar üçün
    boşalır (eyni anda yalnız bir server telefonu aça bilər). Telefonda icazə
    sorğusu gözlənirsə söndürmür (sorğu itərdi)."""
    if not ADB_EXE or _ADB_WAITING["on"]:
        return
    if os.environ.get("ANDROID_ADB_SERVER_PORT") != str(ADB_PORT):
        return   # başqa proqramın serveridir (5037) — onu söndürmürük
    # Yalnız bizim serverimizi bağlayırıq (taskkill /IM adb.exe YOXDUR)
    _adb_server_stop()

import tkinter as tk
from tkinter import messagebox, ttk
import tkinter.font as tkfont

UI_FONT = "Times New Roman"   # interfeys şrifti; telefon məlumatı/cədvəl/tarixçə Consolas qalır

# Xəta baş verərsə, exe-nin yanında log faylına yazırıq ki, izlənilə bilsin
# (--windowed rejimdə konsol olmadığı üçün başqa yolla xətanı görmək olmaz)
_base_dir = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
# Bütün data (ayarlar, CSC bazası, tarixçə) quraşdırılmış qovluqda saxlanır.
# Yazmaq olmursa (Program Files, icazə yoxdursa) ehtiyat olaraq LOCALAPPDATA-da.
def _pick_data_dir() -> str:
    fallback = os.path.join(os.environ.get("LOCALAPPDATA") or _base_dir, "A-SERVICE")
    for root in (_base_dir, fallback):
        try:
            os.makedirs(root, exist_ok=True)
            probe = os.path.join(root, ".w")
            with open(probe, "w") as f:
                f.write("")
            os.remove(probe)
            return root
        except OSError:
            continue
    return _base_dir


_log_dir = _pick_data_dir()


def _migrate_old_data():
    """Köhnə versiyanın ayarlarını və CSC bazasını (LOCALAPPDATA) yeni yerə bir dəfə köçürür."""
    import shutil
    old = os.path.join(os.environ.get("LOCALAPPDATA") or "", "A-SERVICE")
    if not os.path.isdir(old) or os.path.abspath(old) == os.path.abspath(_log_dir):
        return
    for name in ("settings.json", "csc_by_model.json"):
        src, dst = os.path.join(old, name), os.path.join(_log_dir, name)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except OSError:
                pass


_migrate_old_data()
# Bütün tarixçə (loglar + history.jsonl) BİR qovluqda: proqramın yanında "history"
# (yazmaq olmursa LOCALAPPDATA-da ehtiyat). "Tarixçəni sil" bu qovluğu təmizləyir.
def _pick_history_dir() -> str:
    for root in (_base_dir, _log_dir):
        folder = os.path.join(root, "history")
        try:
            os.makedirs(folder, exist_ok=True)
            probe = os.path.join(folder, ".w")
            with open(probe, "w") as f:
                f.write("")
            os.remove(probe)
            return folder
        except OSError:
            continue
    return _log_dir


HISTORY_DIR = LOG_DIR = _pick_history_dir()
LOG_PATH = os.path.join(LOG_DIR, "telefon_detektoru_log.txt")

# ---- İstifadəçi ayarları (settings.json). EXE yanında "portable.flag" faylı varsa
# portativ rejim: ayarlar EXE yanında saxlanır, kompüterdə iz qalmır.
_SETTINGS_DEFAULT = {"autoupdate": True, "sound": True, "hotkey": True, "lang": "az",
                      "theme": "dark", "accent": "green", "detail": True, "beyan": True,
                      "info_theme": "auto", "info_accent": "auto", "info_bg": True,   # balaca info pəncərəsi: öz tema/rəngi
                      "start_mini": True,   # açılışda küncdə gizli başla (standart)
                      "keepalive": True,    # my.gov.az sessiyasını aktiv saxla
                      "keepalive_s": 60,    # toxunma aralığı (saniyə)
                      "at_silent": {},      # model → səssiz qalan AT əmrləri
                      "at_port": {},        # cavab verən modem portu (keş)
                      "badge_pos": None,    # sağ kənar nişanı: hündürlüyün payı (0..1)
                      "badge_pinned": False,  # nişan sabitlənib? (sürükləmə kilidi)
                      "badge_mode": "hover"}  # "hover" — siçan üstünə gələndə açılsın, "click" — kiçik oxa basmaqla
_settings_cache = None


def _settings_path():
    if os.path.exists(os.path.join(_base_dir, "portable.flag")):
        return os.path.join(_base_dir, "settings.json")
    return os.path.join(_log_dir, "settings.json")


def settings():
    global _settings_cache
    if _settings_cache is None:
        data = dict(_SETTINGS_DEFAULT)
        try:
            import json
            with open(_settings_path(), encoding="utf-8") as f:
                data.update({k: v for k, v in json.load(f).items() if k in _SETTINGS_DEFAULT})
        except Exception:
            pass
        _settings_cache = data
    return _settings_cache


def save_settings():
    try:
        import json
        with open(_settings_path(), "w", encoding="utf-8") as f:
            json.dump(settings(), f, ensure_ascii=False, indent=2)
    except Exception as e:
        log_error("save_settings", e)


def cleanup_old_logs(days=30):
    """30 gündən köhnə log fayllarını silir (aktiv log tez-tez yazıldığı üçün qalır)."""
    try:
        cutoff = time.time() - days * 86400
        for folder in {_log_dir, LOG_DIR}:
            for name in os.listdir(folder):
                fp = os.path.join(folder, name)
                if name.startswith(("telefon_detektoru", "gov_debug")) \
                        and name.endswith((".txt", ".old", ".log")) \
                        and os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
    except Exception:
        pass


# ---- Dil (AZ/RU/EN): bütün interfeys mətnləri i18n_ui.py-dədir; tapılan məlumat (model adı, IMEI...) tərcümə olunmur ----
from i18n_ui import (LABELS as _LABELS_I18N, L, set_lang, get_lang, LANG_NAMES,
                     localize_block, localize_line, localize_tree, patch_messagebox)


def tr_label(label):
    """Bloklar daxildə həmişə AZ etiketlərlə qurulur (axtarışlar buna bağlıdır);
    tərcümə yalnız ekrana çıxanda edilir (localize_block)."""
    return label


set_lang(settings().get("lang", "az"))
patch_messagebox(messagebox)


def play_sound(connected: bool):
    """Telefon qoşulanda/çıxanda qısa səs (ayarlardan söndürülə bilər)."""
    if not settings().get("sound", True):
        return
    def _beep():
        try:
            import winsound
            winsound.Beep(1100 if connected else 600, 110)
        except Exception:
            pass
    threading.Thread(target=_beep, daemon=True).start()


_COM_HOLDER_NAMES = ("odin", "odin3", "smartswitch", "smart switch", "smart_switch", "kies",
                     "kiesserver", "adb", "z3x", "zxw", "samfw", "unlocktool",
                     "miracle", "chimera", "octoplus", "pandora", "hydra", "dctool", "sigma", "nck")


def likely_com_holders():
    """COM portu tutan proqramı Windows birbaşa vermir — bilinən servis proqramlarından
    hansının işlədiyini göstərir (təxminidir)."""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=6, creationflags=_no_window()).stdout
        names = {l.split('","')[0].strip('"') for l in out.splitlines() if l}
        return sorted(n for n in names if any(k in n.lower() for k in _COM_HOLDER_NAMES))[:3]
    except Exception:
        return []


LOG_MAX_BYTES = 1_000_000   # log bu ölçünü keçəndə .old-a köçürülür (sonsuz böyüməsin)


def _log_open(path: str):
    """Log faylını əlavə rejimində açır; 1 MB-dan böyükdürsə əvvəl köhnəsini
    <ad>.old faylına köçürür (yalnız son 2 hissə saxlanır)."""
    try:
        if os.path.getsize(path) > LOG_MAX_BYTES:
            os.replace(path, path + ".old")
    except OSError:
        pass
    return open(path, "a", encoding="utf-8")


def mask_private(text: str) -> str:
    """Loga yazmazdan əvvəl IMEI və seriya nömrələrini gizlədir:
    353912341234567 → 35391234*******, SN(R58N12ABCDE) → SN(R58N*******)."""
    text = re.sub(r"(?<!\d)(\d{8})(\d{6,7})(?!\d)",
                  lambda m: m.group(1) + "*" * len(m.group(2)), text)
    # SN(R58N...), 'sn': 'RFCW...', +SERIALNO:1,RZGL..., SerialNumber=...
    return re.sub(r"\b(SN|UN|SERIAL(?:NO|NUMBER)?)(['\"]?\s*[(:=,\s]+\s*['\"]?(?:\d,)?)"
                  r"([A-Za-z0-9]{4})([A-Za-z0-9]{2,})",
                  lambda m: m.group(1) + m.group(2) + m.group(3) + "*" * len(m.group(4)),
                  text, flags=re.I)


def log_error(context: str, exc: Exception):
    try:
        with _log_open(LOG_PATH) as f:
            f.write(f"[{datetime.now()}] {context}: {exc}\n")
            f.write(traceback.format_exc() + "\n")
    except Exception:
        pass

# ---------------------------------------------------------------------
# TANIMA QAYDALARI
# ---------------------------------------------------------------------

# Dəqiq model kodu şablonları (marka + model birlikdə göstərilir)
MODEL_PATTERNS = [
    ("Oppo",           re.compile(r"\bCPH\d{3,5}\b", re.I)),
    ("Realme",         re.compile(r"\bRMX\d{3,5}\b", re.I)),
    ("Samsung",        re.compile(r"\b(SM|GT|SCV|SC|SGH)-[A-Z0-9]{3,10}\b", re.I)),
    ("Xiaomi/Redmi/POCO", re.compile(r"\b(2\d{5}[A-Z]{2,4}|M20\d\d[A-Z]?|21\d{6}[A-Z]{2})\b", re.I)),
    ("Vivo",           re.compile(r"\bV\d{4}[A-Z]?\b|\bPD\d{4}[A-Z]?\b", re.I)),
    ("Huawei/Honor",   re.compile(r"\b(ELS|VOG|ANE|LYA|JNY|JSN|TAS|MAR|COL|STK|ANY|EVR|NOH|MRX)-[A-Z0-9]{2,4}\b", re.I)),
    ("OnePlus",        re.compile(r"\bKB20\d\d\b|\bIN20\d\d\b|\bLE20\d\d\b", re.I)),
    ("Google",         re.compile(r"\bPixel\s?\d[a-z]?\b", re.I)),
]

# Marka açar sözləri (model kodu tapılmasa, heç olmasa marka göstərilsin)
KEYWORD_BRANDS = [
    ("Oppo", ["oppo"]),
    ("Realme", ["realme"]),
    ("Samsung", ["samsung"]),
    ("Xiaomi/Redmi/POCO", ["xiaomi", "redmi", "poco"]),
    ("Vivo", ["vivo"]),
    ("Huawei/Honor", ["huawei", "honor"]),
    ("OnePlus", ["oneplus"]),
    ("Google", ["pixel", "google"]),
    ("Nokia", ["nokia"]),
    ("Motorola", ["motorola", " moto "]),
    ("Asus", ["asus", "zenfone"]),
    ("Infinix/Tecno/itel", ["infinix", "tecno", "itel"]),
    ("Apple", ["iphone", "ipad", "apple mobile"]),
]

# Flash / EDL rejimində çip istehsalçısının portları
CHIP_PORTS = [
    ("MediaTek (MTK) Port", ["mediatek", "mtk usb port", "preloader", "mtk da usb", "mtk pc suite"]),
    ("Qualcomm Port (EDL/9008)", ["qualcomm hs-usb", "qdloader 9008", "qualcomm hs-usb diagnostics", "qualcomm hs-usb android diag"]),
    ("Spreadtrum / Unisoc (SPD) Port", ["spreadtrum", "sprd u2s", "spd u2s", "unisoc"]),
]


CHIP_LABELS = {
    "Qualcomm EDL", "Qualcomm Diag", "Qualcomm",
    "MediaTek BROM", "MediaTek Preloader", "MediaTek DA", "MediaTek",
    "Spreadtrum Download", "Spreadtrum Diag", "Spreadtrum",
}
QUALCOMM_DIAG_PIDS = {"901D", "9091", "9025", "9018", "900E", "9020"}

# Telefon olmayan, amma eyni istehsalçının adını daşıyan cihazlar
# (məs. "Qualcomm Atheros Bluetooth", "MediaTek Wi-Fi", "Samsung Portable SSD T7")
# (məs. "ASUS AURA LED Controller", "Google Titan Security Key") — bunlar
# proqram açılanda da artıq qoşulu olduğu üçün telefon kimi göstərilməməlidir
NON_PHONE_KEYWORDS = [
    "bluetooth", "wireless", "wi-fi", "wifi", "wlan", "802.11", "atheros",
    "ethernet", "audio", "webcam", "camera", "ssd", "flash drive", "card reader",
    "disk", "printer", "monitor", "keyboard", "mouse", "led", "aura",
    "controller", "hub", "receiver", "dongle", "security key", "touchpad",
    "fingerprint", "smart card", "smartcard", "headset", "speaker", "gamepad",
]
_NON_PHONE_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in NON_PHONE_KEYWORDS) + r")\b", re.I)


def is_non_phone(text: str) -> bool:
    return bool(_NON_PHONE_RE.search(text or ""))


def chip_port_label(name: str, extra: str = "", dev_id: str = ""):
    """Qualcomm / MediaTek / Spreadtrum portunun rejimini təyin edir və yalnız
    qısa ad qaytarır (COM nömrəsi və s. olmadan). Rejim USB identifikatorundan
    (VID/PID) götürülür — Windows-un verdiyi ad sürücüdən asılı dəyişir."""
    text = f"{name} {extra}".lower()
    if is_non_phone(text):
        return None
    did = dev_id.upper()
    vid_m = re.search(r"VID_([0-9A-F]{4})", did)
    pid_m = re.search(r"PID_([0-9A-F]{4})", did)
    vid = vid_m.group(1) if vid_m else ""
    pid = pid_m.group(1) if pid_m else ""

    # Qualcomm
    if "qualcomm" in text or "qdloader" in text or (vid == "05C6" and (pid in ("9008", "9006") or pid in QUALCOMM_DIAG_PIDS)):
        if pid in ("9008", "9006") or "qdloader" in text or "9008" in text:
            return "Qualcomm EDL"
        if pid in QUALCOMM_DIAG_PIDS or "diag" in text:
            return "Qualcomm Diag"
        return "Qualcomm"

    # MediaTek
    if "mediatek" in text or "mtk" in text or "preloader" in text \
            or (vid == "0E8D" and pid in ("0003", "2000", "2001")):
        if pid == "0003" or "brom" in text or "boot rom" in text or "bootrom" in text:
            return "MediaTek BROM"
        if pid == "2000" or "preloader" in text:
            return "MediaTek Preloader"
        if pid == "2001" or "da usb" in text or "mtk da" in text:
            return "MediaTek DA"
        return "MediaTek"

    # Spreadtrum / Unisoc
    if any(k in text for k in ("spreadtrum", "sprd", "spd u2s", "unisoc", "sci usb2serial")) \
            or (vid == "1782" and pid == "4D00"):
        if "u2s diag" in text or "usb2serial" in text or pid == "4D00":
            return "Spreadtrum Download"
        if "diag" in text:
            return "Spreadtrum Diag"
        return "Spreadtrum"

    return None


# COM portu nömrəsini adın içindən tapmaq üçün (məs: "...Diagnostics (COM4)")
COM_PATTERN = re.compile(r"\(COM(\d+)\)", re.I)


# Bunlar telefonla əlaqəsi olmayan, adi COM portlarıdır — göstərilməsin
COM_EXCLUDE_KEYWORDS = [
    "bluetooth", "communications port", "modem", "printer",
    "gps", "mouse", "infrared",
]


# Samsung model kodunun (regiondan asılı olmayan ilk hissəsi) bazar adı.
# Məs. SM-S931B / SM-S931U / SM-S931N hamısı "S931" → Galaxy S25
SAMSUNG_NAMES = {
    "S931": "Galaxy S25", "S936": "Galaxy S25+", "S938": "Galaxy S25 Ultra",
    "S937": "Galaxy S25 Edge", "S731": "Galaxy S25 FE",
    "S921": "Galaxy S24", "S926": "Galaxy S24+", "S928": "Galaxy S24 Ultra",
    "S721": "Galaxy S24 FE",
    "S911": "Galaxy S23", "S916": "Galaxy S23+", "S918": "Galaxy S23 Ultra",
    "S711": "Galaxy S23 FE",
    "S901": "Galaxy S22", "S906": "Galaxy S22+", "S908": "Galaxy S22 Ultra",
    "G991": "Galaxy S21", "G996": "Galaxy S21+", "G998": "Galaxy S21 Ultra",
    "A566": "Galaxy A56", "A366": "Galaxy A36", "A266": "Galaxy A26",
    "A556": "Galaxy A55", "A356": "Galaxy A35", "A256": "Galaxy A25",
    "A156": "Galaxy A15", "A166": "Galaxy A16", "A057": "Galaxy A05s",
    "A546": "Galaxy A54", "A346": "Galaxy A34", "A146": "Galaxy A14 5G",
    "A536": "Galaxy A53", "A336": "Galaxy A33", "A236": "Galaxy A23 5G",
    "F966": "Galaxy Z Fold7", "F766": "Galaxy Z Flip7",
    "F956": "Galaxy Z Fold6", "F741": "Galaxy Z Flip6",
    "F946": "Galaxy Z Fold5", "F731": "Galaxy Z Flip5",
}


def samsung_marketing_name(model: str):
    """'SM-S931B' → 'Galaxy S25' (cədvəldə yoxdursa None)."""
    m = re.match(r"SM-([A-Z]\d{3})", model.upper())
    name = SAMSUNG_NAMES.get(m.group(1)) if m else None
    if not name:
        hit = model_lookup(model)   # kiçik cədvəldə yoxdursa — ümumi baza
        name = hit[1] if hit and hit[1] else None
    return name


def with_marketing_name(model: str) -> str:
    """Model kodunun yanına bazar adını əlavə edir: 'SM-S931B (Galaxy S25)'."""
    name = samsung_marketing_name(model)
    return f"{model} ({name})" if name else model


# ---- "Öyrət" rejimi: naməlum USB cihazına (VID:PID) istifadəçi ad verir, lokal saxlanır ----
_LAST_UNKNOWN = None        # son görünən naməlum cihazın dev_id-si
_learned_cache = None


def _vidpid(dev_id: str):
    m = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", dev_id or "", re.I)
    return f"{m.group(1)}:{m.group(2)}".upper() if m else None


def _learn_path():
    return os.path.join(_log_dir, "learned_devices.json")


def learned_devices() -> dict:
    global _learned_cache
    if _learned_cache is None:
        try:
            import json
            with open(_learn_path(), encoding="utf-8") as f:
                _learned_cache = {k: str(v) for k, v in json.load(f).items()}
        except Exception:
            _learned_cache = {}
    return _learned_cache


def learn_device(vidpid: str, name: str):
    import json
    learned_devices()[vidpid] = name.strip()
    try:
        with open(_learn_path(), "w", encoding="utf-8") as f:
            json.dump(_learned_cache, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log_error("learn_device", e)


def classify(name: str, extra: str = "", dev_id: str = ""):
    """Cihaz adına (və mümkünsə əlavə Description/Caption mətninə) baxıb
    marka/model müəyyən edir. `extra` yalnız modeli daha dəqiq tapmaq üçün
    əlavə mənbədir — COM port və əsas ad yenə `name`-dən götürülür."""
    if not name:
        return None

    search_text = f"{name} {extra}".strip() if extra else name
    com_match = COM_PATTERN.search(name)
    com_suffix = f"  [COM{com_match.group(1)}]" if com_match else ""
    low = name.lower()

    vp = _vidpid(dev_id)
    if vp and vp in learned_devices():          # istifadəçinin öyrətdiyi ad
        return f"{learned_devices()[vp]} (öyrədilib){com_suffix}"

    # 1) Dəqiq model kodu axtar (əvvəlcə əsas addan, sonra əlavə mətndən)
    for brand, pattern in MODEL_PATTERNS:
        m = pattern.search(search_text)
        if m:
            return f"{brand} — {with_marketing_name(m.group(0).upper())}{com_suffix}"

    # 2) Flash portları — yalnız qısa ad (COM nömrəsi və s. olmadan)
    chip = chip_port_label(name, extra, dev_id)
    if chip:
        return chip

    # 3) Marka açar sözü (model tapılmasa, heç olmasa cihazın göstərdiyi
    #    tam adı yazaq — bəzən marketinq adı (məs. "Galaxy A54") faydalı olur)
    padded = f" {low} "   # " moto " kimi açar sözlər adın əvvəlində/sonunda da tapılsın
    for brand, keywords in KEYWORD_BRANDS:
        if any(k in padded for k in keywords) and not is_non_phone(search_text):
            extra_info = ""
            if brand.startswith("Xiaomi"):
                cn = xiaomi_codename(f"{name} {extra}")
                if cn:
                    extra_info = f"  (codename: {cn})"
            return f"{brand} — {name}{extra_info}{com_suffix}"

    # 4) Heç bir markaya uyğun gəlmədi, amma COM portu kimi göründü —
    #    telefonla əlaqəsi olmayan adi portları (Bluetooth, modem və s.) çıxarıb,
    #    qalanını göstər ki, naməlum drayver/chipset əldən qaçmasın
    if com_match and not any(k in low for k in COM_EXCLUDE_KEYWORDS):
        global _LAST_UNKNOWN
        if vp:
            _LAST_UNKNOWN = dev_id
        vp_txt = f" [{vp}]" if vp else ""
        return f"Naməlum cihaz — COM{com_match.group(1)} portu{vp_txt}  (Fayl adı: {name})"

    return None


# Xiaomi/Redmi/POCO bazar adı → codename (fastboot/ADB-də görünən ad).
# Qeyd: eyni adlı model regiona görə fərqli codename-ə malik ola bilər (məs.
# Hindistan versiyası). Dəqiq codename üçün ADB (USB debugging) və ya fastboot
# rejimi daha etibarlıdır — cədvəl yalnız ad əsasında təxmindir.
XIAOMI_CODENAMES = {
    "redmi note 7 pro": "violet", "redmi note 7": "lavender",
    "redmi note 8 pro": "begonia", "redmi note 8t": "willow", "redmi note 8": "ginkgo",
    "redmi note 9 pro": "joyeuse", "redmi note 9s": "curtana",
    "redmi note 10s": "rosemary", "redmi note 10 pro": "sweet", "redmi note 10": "mojito",
    "redmi 7a": "pine", "redmi 8a": "olivelite", "redmi 8": "olive",
    "redmi 9a": "dandelion", "redmi 9c": "angelica", "redmi 9": "lancelot",
    "redmi 10": "selene",
    "mi 9t": "davinci", "mi 9": "cepheus", "mi 10t": "apollo",
    "mi 11 lite": "courbet",
    "poco x3 pro": "vayu", "poco x3": "surya", "poco f3": "alioth", "poco m3": "citrus",
}


def xiaomi_codename(text: str):
    """Ən uzun uyğun açarı seçir ('redmi note 8 pro' → 'begonia')."""
    low = text.lower()
    matches = [k for k in XIAOMI_CODENAMES if re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", low)]
    if not matches:
        return None
    return XIAOMI_CODENAMES[max(matches, key=len)]


def xiaomi_name_from_codename(codename: str):
    """'begonia' → 'Redmi Note 8 Pro' (cədvəldə yoxdursa None)."""
    if not codename:
        return None
    cn = codename.strip().lower()
    for key in (cn, cn.split("_")[0]):
        for name, code in XIAOMI_CODENAMES.items():
            if code == key:
                return name.title()
    hit = device_lookup(cn)   # kiçik cədvəldə yoxdursa — ümumi baza
    return hit[1] if hit else None


# ---------------------------------------------------------------------
# ÜMUMİ TELEFON BLOKU (Samsung-dan başqa bütün markalar)
# ---------------------------------------------------------------------
# Hər marka üçün tək, səliqəli blok. Eyni telefonu USB (MTP), ADB, Mi Assistant
# və Fastboot izləyiciləri görə bilər — hamısı eyni bloku yeniləyir. Yalnız
# həmin rejimdə həqiqətən oxunan sahələr göstərilir, boş sətir olmur.

PHONE_FIELDS = [
    # (açar, etiket) — göstərilmə sırası. "os" etiketi markaya görə dəyişir.
    ("model", "Model"),
    ("model_code", "Kod"),      # Motorola XT kodu (ad→XT cədvəlindən)
    ("codename", "Codename"),
    ("cpu", "CPU"),             # Apple çipi (A7/A15/M1...) ProductType-dan
    ("os", None),
    ("android", "Android"),
    ("patch", "Patch"),
    ("build", "Build"),
    ("baseband", "Baseband"),
    ("sn", "SN"),
    ("imei", "IMEI"),
    ("imei2", "IMEI 2"),
    ("sim", "SIM"),
    ("wifi_mac", "Wi-Fi MAC"),
    ("bt_mac", "BT MAC"),
    ("battery", "Batareya"),
    ("usb_speed", "USB sürəti"),
    ("touch", "Touch Panel"),
    ("radios", "Wi-Fi/BT"),
    ("vboot", "Verified boot"),
    ("storage", "Yaddaş"),
    ("region", "Region/Model №"),
    ("ram", "RAM"),
    ("activation", "Aktivləşmə"),
    ("root", "Root"),
    ("jailbreak", "Jailbreak"),
    ("os_latest", "Ən son iOS"),
    ("sensors", "Sensor"),
    ("spy", "Casus proqram"),
    ("ecid", "ECID"),
    ("fmip", "Find My"),
    ("bootloader", "Bootloader"),
    ("frp", "FRP"),
    ("anti", "Anti"),
]

# Ekranda sıra: əvvəl əsas sahələr, sonra ətraflı (ayar bağlıdırsa "Ətraflı ▾"
# altında gizlənir), sonra qalan hər şey. Etiketlər göstərilən adlardır.
# Blokda GÖRÜNƏN sahələr — yalnız bunlar (həm "Ətraflı" açıq, həm bağlı):
# Model · Codename · Android versiya · OneUI/MIUI · IMEI(lər) · Bit · CSC ·
# Bootloader (+ Bəyan / Qeydiyyat — IMEI yoxlamasının nəticəsi).
BASIC_LABELS = ["Model", "Codename", "Android version", "OneUI version", "MIUI",
                "HyperOS", "OS", "iOS", "IMEI", "IMEI 1", "IMEI 2", "Bit", "CPU", "CSC",
                "Bootloader", "FRP", "Bəyan", "Qeydiyyat"]
# Qalan hər şey "Ətraflı ▾" altındadır. Boş dəyər üçün sətir HEÇ VAXT yazılmır
# (əvvəl "Lock status : —" kimi sətirlər 20-30 s görünüb sonra dolurdu).
# "Ətraflı ▾" açılanda görünənlər — sabit sıra.
DETAIL_LABELS = ["SN", "Serial number", "AP version", "BL version",
                 "CP version", "CSC version", "Batareya", "Patch",
                 "Security patch level", "RAM", "Yaddaş", "SIM",
                 "Wi-Fi MAC", "BT MAC", "USB sürəti", "Touch Panel", "Wi-Fi/BT",
                 "Verified boot", "Sensor", "Casus proqram", "Root"]
DETAIL_TOGGLE = "Ətraflı"

# Samsung sırası (Model … Root görünür, qalanı "Ətraflı" altında).
SAMSUNG_BASIC = ["Model", "Codename", "Bit", "IMEI", "IMEI 1", "IMEI 2", "CPU", "CSC",
                 "FRP", "Android version", "OneUI version", "Bootloader", "RAM", "Yaddaş",
                 "Root"]
SAMSUNG_DETAIL = ["Bəyan", "Qeydiyyat", "SN", "Serial number", "AP version", "BL version",
                  "CP version", "CSC version", "Batareya", "Patch", "Security patch level",
                  "SIM", "BT MAC", "USB sürəti", "Touch Panel", "Wi-Fi/BT", "Verified boot",
                  "Sensor", "Casus proqram"]
# Digər Android-lər (Xiaomi, Motorola və s.).
OTHER_BASIC = ["Model", "Codename", "Kod", "IMEI", "IMEI 1", "IMEI 2", "MIUI", "HyperOS",
               "OS", "Android", "Android version", "CPU", "Bootloader", "FRP", "RAM", "Yaddaş",
               "Root"]
OTHER_DETAIL = ["Bəyan", "Qeydiyyat", "Batareya", "Patch", "Security patch level", "SIM",
                "BT MAC", "USB sürəti", "Touch Panel", "Wi-Fi/BT", "Verified boot", "Sensor",
                "Casus proqram", "Region/Model №"]
_APPLE_LABELS = {"iOS", "ECID", "Jailbreak", "Find My", "Aktivləşmə", "Ən son iOS"}
# iPhone: əsas sahələr və "Ətraflı" altındakılar (Emin-in təsdiq etdiyi sıra).
APPLE_BASIC = ["Model", "Codename", "iOS", "Find My", "SN", "Serial number",
               "IMEI", "IMEI 1", "IMEI 2", "Bəyan", "Qeydiyyat", "Yaddaş"]
APPLE_DETAIL = ["Ən son iOS", "CPU", "Batareya", "Wi-Fi MAC", "BT MAC", "Build",
                "Baseband", "Aktivləşmə", "Jailbreak", "ECID"]


def _block_lists(items):
    """Blokun markasına görə (əsas, ətraflı) sıra siyahıları: Apple köhnə sıranı saxlayır."""
    labels = {lbl for lbl, _ in items}
    if labels & _APPLE_LABELS:
        return APPLE_BASIC, APPLE_DETAIL
    model = ""
    for lbl, lines in items:
        if lbl == "Model":
            model = lines[0].split(" : ", 1)[-1].strip().upper()
    if model.startswith("SM-") or labels & {"OneUI version", "AP version", "CSC version"}:
        return SAMSUNG_BASIC, SAMSUNG_DETAIL
    return OTHER_BASIC, OTHER_DETAIL


def _az_label(label):
    """Tərcümə olunmuş etiketi (ru/en) Azərbaycanca açara qaytarır."""
    for table in _LABELS_I18N.values():
        for az, tr in table.items():
            if tr == label:
                return az
    return label


def arrange_block(block: str, show_all: bool, opened: bool) -> str:
    """Telefon blokunu sabit sıraya düzür. show_all=False: yalnız əsas sahələr və
    xəbərdarlıqlar, qalanı "Ətraflı ▾" altında (opened=True olanda açılır)."""
    out = []
    for phone in block.split("\n\n"):
        items = []          # [(etiket, [sətirlər])] — "   • x" sətirləri əvvəlkinə aiddir
        for line in phone.split("\n"):
            if line.startswith(" ") and items:
                items[-1][1].append(line)
            else:
                label = _az_label(line.split(" : ", 1)[0]) if " : " in line else ""
                items.append((label, [line]))
        if not any(lbl == "Model" for lbl, _ in items):
            out.append(phone)
            continue
        alerts = [it for it in items if it[0] in ("", "Qeyd")]
        b_lbls, d_lbls = _block_lists(items)
        basic = sorted((it for it in items if it[0] in b_lbls),
                       key=lambda it: b_lbls.index(it[0]))
        detail = sorted((it for it in items if it[0] in d_lbls and it not in basic),
                        key=lambda it: d_lbls.index(it[0]))
        rest = [it for it in items if it not in alerts and it not in basic and it not in detail]
        lines = [l for it in basic + alerts for l in it[1]]
        more = [l for it in detail + rest for l in it[1]]
        if show_all:
            lines += more
        elif more:
            lines.append(" ")      # boş sətir: "Ətraflı" bir sətir aşağıda
            lines.append(f"{DETAIL_TOGGLE} {'▴' if opened else '▾'}")
            if opened:
                lines += more
        out.append("\n".join(lines))
    return "\n\n".join(out)


# Telefon qoşulanda 5 s görünən kiçik məlumat pəncərəsi üçün SADƏ görünüş:
# yalnız bu dörd sahə. Oxunmayan sahə tamamilə buraxılır (boş "-" yazılmır).
SIMPLE_FIELDS = ("Model", "Codename", "Android version", "OneUI version",
                 "IMEI", "IMEI 2", "Bit", "CSC", "Bootloader")


def simple_phone_block(block: str) -> str:
    """Tam blokdan yalnız Model / Codename / Bit / IMEI sətirlərini çıxarır.
    Bit yalnız telefonun həqiqi firmware biti varsa görünür (Xiaomi/Apple-də
    yoxdur → sətir buraxılır). Heç biri yoxdursa "" qaytarır (pəncərə açılmır)."""
    vals = {}
    for line in (block or "").split("\n"):
        label, sep, value = line.partition(" : ")
        if not sep or not value.strip():
            continue
        label = _az_label(label.strip())
        if label in SIMPLE_FIELDS and label not in vals:
            vals[label] = value.strip()
    return "\n".join(f"{k} : {vals[k]}" for k in SIMPLE_FIELDS if k in vals)


# Bloklar markaya görə birləşdirilir: KEYWORD_BRANDS-dəki ad → qrup
_phones = {}                 # qrup → {"usb_model": str|None, "info": dict|None}
_phones_lock = threading.Lock()


def phone_key(group: str) -> str:
    return f"phone:{group}"


def brand_group(text: str):
    """'Xiaomi' / 'HONOR' / 'OPPO A74' → KEYWORD_BRANDS qrup adı (yoxdursa None)."""
    padded = f" {(text or '').lower()} "
    for brand, keywords in KEYWORD_BRANDS:
        if any(k in padded for k in keywords):
            return brand
    return None


def brand_short(group: str, text: str = "") -> str:
    """Model sətrində göstərmək üçün qısa marka adı. Qrup bir neçə markadırsa
    ("Infinix/Tecno/itel"), mətndə həqiqətən keçən markanı götürür (heç biri
    yoxdursa birincisini) — "Infinix/Tecno/itel NOTE 50" yazılmasın."""
    if group == "Xiaomi/Redmi/POCO" and not text:
        return "Xiaomi"
    if "/" in (group or ""):
        low = (text or "").lower()
        for part in group.split("/"):
            if part.lower() in low:
                return part
        return group.split("/")[0]
    return group


_NOTE_SEEN = set()


def log_note(subject, msg):
    """Cihaz blokundan ÇIXARILAN izahat/xəbərdarlıq mətni buraya yazılır.
    UI-da yalnız real məlumat qalır; səbəblər DB/telefon_detektoru_at_log.txt-də
    (tarix + cihaz) saxlanılır. Eyni mətn təkrar yazılmır (hər yenilənmədə
    log şişməsin)."""
    key = (str(subject or ""), str(msg or ""))
    if key in _NOTE_SEEN:
        return
    _NOTE_SEEN.add(key)
    try:
        log_at(str(subject or "—"), "NOT: " + str(msg or ""))
    except Exception:
        pass


def _looks_like_code(tok: str) -> bool:
    """Mötərizədəki hissə MODEL KODUDURMU? 'CPH2219', 'SM-A105F/DS', 'X6858',
    '220733SFG' → kod; 'Note 9 Pro', 'Redmi Note 9S' → sadəcə ad (kod sayılmır)."""
    t = (tok or "").strip()
    if not t or " " in t or not (4 <= len(t) <= 18):
        return False
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", t):
        return False
    if not re.search(r"\d", t):
        return False
    return bool(re.search(r"[A-Za-z]", t)) or len(t) >= 6


def format_phone_block(group: str, usb_model=None, info=None, usb_mode="MTP") -> str:
    info = dict(info or {})
    if re.fullmatch(r"Apple \d+", group or ""):
        group = "Apple"   # ikinci/üçüncü iPhone ayrı blokdadır, amma Apple kimi formatlanır
    model = info.get("model") or usb_model or ""
    full_model = model   # kod daxil (mötərizədəki) — codename axtarışı üçün saxla
    # "Ad (KOD)" → ayrı sətirlər: Model : Ad  /  Kod : KOD.
    # DİQQƏT: mötərizədəki "(COM28)" port nömrəsidir — model kodu DEYİL, split etmə.
    mc = re.match(r"^(.*\S)\s*\(([^()]+)\)\s*$", model)
    # Yalnız KOD görünüşlü mötərizə ayrılır. Əvvəl "Ad (Note 9 Pro)" də kod
    # sayılırdı və blokda "Kod : Note 9 Pro" kimi səhv sətir görünürdü.
    if mc and not re.fullmatch(r"COM\d+", mc.group(2).strip(), re.I) \
            and _looks_like_code(mc.group(2)):
        model = mc.group(1).strip()
        info.setdefault("model_code", mc.group(2).strip())
    # Kodun əvvəlindəki marka sözünü at: "Infinix X6858" → "X6858"
    code = info.get("model_code")
    if code and group and group not in ("Android", "Apple"):
        for part in group.split("/"):
            if code.lower().startswith(part.lower() + " "):
                info["model_code"] = code[len(part):].strip()
                break
    # Model adında marka yoxdursa (məs. "CPH2179"), qabağına əlavə et — qrupun
    # bütöv adı yox, mətndə keçən əsl marka ("Infinix", "Infinix/Tecno/itel" yox)
    if model and not brand_group(model) and group not in ("Android",):
        model = f"{brand_short(group, full_model)} {model}"
    info["model"] = model or (brand_short(group, full_model) if group != "Android" else None)
    if not info.get("codename") and group != "Apple":
        # Codename-i TAM model (mötərizədəki kod daxil) ilə axtar — split kodu
        # itirməsin (Oppo/Realme codename-i koddan tapılır). Sonra kodsuz ad və
        # Xiaomi ehtiyat cədvəli ilə yoxla.
        info["codename"] = codename_from_model(full_model) or codename_from_model(model) or (
            xiaomi_codename(model) if group.startswith("Xiaomi") else None)
    # Motorola: MTP XT kodunu vermir — marketinq adından ad→XT cədvəli ilə tapırıq
    if not info.get("model_code") and (
            group == "Motorola" or " moto " in f" {(model or '').lower()} "):
        info["model_code"] = moto_xt_code(model)
    if not info.get("mode"):
        info["mode"] = usb_mode or "MTP"   # MTP, ya da "USB" (MIDI/şarj/PTP)

    # Blokda izahat sətri GÖSTƏRİLMİR — səbəb loga yazılır (log_note), UI təmiz qalır.
    for _k, _lbl in (("charge", "Şarj"), ("usb_hint", "USB ipucu"), ("uptime", "İşləyir"),
                     ("imei_warn", "IMEI yoxlaması"), ("hint", "Qeyd"), ("note", "Qeyd")):
        if info.get(_k):
            log_note(model or usb_model or group, f"{_lbl}: {info[_k]}")
    if (info.get("mode") in ("MTP", "USB") and not info.get("imei")
            and group not in ("Apple", "Samsung")):
        log_note(info.get("model") or usb_model or group,
                 "IMEI oxunmadı — USB debugging (ADB) bağlıdır; «İMEI» menyusundan əl ilə yoxla")
    lines = []
    for key, label in PHONE_FIELDS:
        value = info.get(key)
        if not value:
            continue
        if key == "os":
            label = info.get("os_label") or "OS"
        lines.append(f"{tr_label(label)} : {value}")
    return "\n".join(lines)


def _phone_info(st):
    """ADB/Fastboot məlumatı + USB-dən gələn əlavə (çip, SN — MIDI rejimi).
    ADB-nin verdiyi üstündür; dəqiq model gələndə "Qeyd" sətri itir."""
    extra = st.get("usb_extra")
    if not extra:
        return st["info"]
    merged = {k: v for k, v in extra.items() if v}
    merged.update({k: v for k, v in (st["info"] or {}).items() if v})
    if (st["info"] or {}).get("model") or st.get("usb_mode") == "MTP":
        merged.pop("hint", None)
    return merged


def phone_publish(on_detect, group, usb_model=None, info=None, usb_mode=None, usb_extra=None):
    """Yeni məlumatı ortaq vəziyyətə yazıb markanın tək blokunu yeniləyir."""
    with _phones_lock:
        st = _phones.setdefault(group, {"usb_model": None, "info": None, "usb_mode": "MTP",
                                        "usb_extra": None})
        if usb_model:
            st["usb_model"] = usb_model
            st["usb_mode"] = usb_mode or "MTP"
            if usb_extra is not None:
                st["usb_extra"] = usb_extra
        if info:
            st["info"] = info
        text = format_phone_block(group, st["usb_model"], _phone_info(st), st["usb_mode"])
    on_detect(phone_key(group), text, group)


def phone_drop(on_detect, on_remove, group, usb=False, info=False):
    """USB tərəfi (usb=True) və ya ADB/Fastboot tərəfi (info=True) itəndə:
    o biri hələ varsa blok yenilənir, heç biri qalmayıbsa silinir."""
    with _phones_lock:
        st = _phones.get(group)
        if not st:
            return
        if usb:
            st["usb_model"] = None
            st["usb_extra"] = None
        if info:
            st["info"] = None
        alive = st["usb_model"] or st["info"]
        if not alive:
            del _phones[group]
        text = format_phone_block(group, st["usb_model"], _phone_info(st), st.get("usb_mode")) if alive else None
    if text:
        on_detect(phone_key(group), text, group)
    else:
        on_remove(phone_key(group))


# Model kodu → bazar adı (Oppo / Realme / OnePlus...). Yalnız yoxlanmış kodlar
# yazılır; cədvəldə olmayan kod olduğu kimi göstərilir. Yeni kod əlavə etmək
# üçün: "KOD": "Bazar adı".
MODEL_MARKET_NAMES = {
    "CPH2577": "OPPO A58 4G",
    "CPH2481": "OPPO Reno8 T",
}


# Ümumi baza: Google Play-in rəsmi "supported devices" siyahısından (44 000+
# model, bütün markalar) hazırlanmış phone_models.json.gz — EXE-nin içindədir.
# Format: {"MODEL KODU": [marka, bazar adı, codename]}
_MODEL_DB = None
_DEVICE_INDEX = None

# Avtomatik yeniləmə: proqram həftədə bir dəfə Google-dan təzə siyahını
# yükləyib bazanı yeniləyir. Yenilənmiş baza EXE-nin yanında saxlanır (yazmaq
# olmursa — %LOCALAPPDATA%\TelefonDetektoru). EXE-nin içindəki baza ehtiyatdır.
MODEL_DB_URL = "https://storage.googleapis.com/play_public/supported_devices.csv"
MODEL_DB_UPDATE_DAYS = 7
MODEL_DB_MIN_MODELS = 10000     # bundan azdırsa — yükləmə yarımçıqdır, istifadə etmə
MODEL_DB_NAME = "phone_models.json.gz"


def _db_dir() -> str:
    """Baza qovluğu: proqramın quraşdırıldığı yerdə 'DB' (məs. D:\\A-Service\\DB).
    Yazmaq olmursa LOCALAPPDATA-da ehtiyat qovluq."""
    folder = os.path.join(_base_dir, "DB")
    try:
        os.makedirs(folder, exist_ok=True)
        if os.access(folder, os.W_OK):
            return folder
    except OSError:
        pass
    folder = os.path.join(os.environ.get("LOCALAPPDATA", _base_dir), "TelefonDetektoru")
    os.makedirs(folder, exist_ok=True)
    return folder


def _user_db_path() -> str:
    return os.path.join(_db_dir(), MODEL_DB_NAME)


# ---- Tarixçə: hər telefon ayrılanda son məlumat bloku history.jsonl-a yazılır (limitsiz)
_last_history = None


def _history_path() -> str:
    return os.path.join(HISTORY_DIR, "history.jsonl")


def history_add(text: str):
    global _last_history
    if not text or text == _last_history:
        return
    _last_history = text
    try:
        import json
        rec = json.dumps({"t": datetime.now().strftime("%Y-%m-%d %H:%M"), "text": text},
                         ensure_ascii=False)
        with open(_history_path(), "a", encoding="utf-8") as f:
            f.write(rec + "\n")
    except Exception as e:
        log_error("history_add", e)


def history_load() -> list:
    """[(tarix, mətn), ...] — köhnədən yeniyə."""
    rows = []
    try:
        import json
        with open(_history_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    rows.append((d["t"], d["text"]))
                except Exception:
                    pass
    except FileNotFoundError:
        pass
    except Exception as e:
        log_error("history_load", e)
    return rows


def _is_bad(line: str) -> bool:
    """Xəbərdarlıq sətirləri (⚠) və köhnə yamaq qırmızı göstərilir."""
    return "⚠" in line or ("✘" in line and not line.startswith("Wi-Fi/BT"))


# Rəngli emoji Tk-da yoxdur — sadə, başa düşülən işarələrlə əvəz olunur
# (✔ yaşıl, ✘ qırmızı, ⚠ sarı; _render onları rəngləyir)
_GLYPHS = (("✅", "✔"), ("❌", "✘"), ("⛔️", "✘"), ("⛔", "✘"), ("🛑", "!"), ("⏲️", "⚠"), ("⏲", "⚠"),
           ("🟢", "✔"), ("🔴", "✘"), ("🟡", "⚠"), ("💯", "✔"), ("💢", "✘"), ("🛡️", "✔"), ("🛡", "✔"),
           ("☣️", "✘"), ("☣", "✘"), ("🔒", "✔"), ("🔓", "✘"), ("💾", ""), ("🕜", ""), ("✍️", "✘"))


def plain_glyphs(text):
    for a, b in _GLYPHS:
        text = text.replace(a, b)
    return text


# Vurğu rəngləri: ad, tünd temada rəng, açıq temada rəng
ACCENTS = {
    "green": ("Yaşıl", "#39ff7a", "#0b8a3a"),
    "teal": ("Firuzəyi", "#4fd1c0", "#0a8f84"),
    "blue": ("Mavi", "#5aa9ff", "#1f6fd1"),
    "amber": ("Sarı", "#ffc94a", "#b07a00"),
    "purple": ("Bənövşəyi", "#b583ff", "#7a43c7"),
    "red": ("Qırmızı", "#ff7a7a", "#cc2f2f"),
    "white": ("Ağ", "#ffffff", "#3a3a3a"),      # açıq temada ağ yazı görünməz — tünd boz
}
THEMES = {
    "dark": {"BG": "#16181d", "BAR_BG": "#1b1e24", "BTN_BG": "#20232a",
             "BTN_ACTIVE_BG": "#2b2f39", "LINE": "#2c3039", "MUT": "#8b919c", "BAD": "#ff5c5c"},
    "light": {"BG": "#f2f4f7", "BAR_BG": "#e3e7ec", "BTN_BG": "#dde2e8",
              "BTN_ACTIVE_BG": "#cfd5dc", "LINE": "#c2c8d0", "MUT": "#5b6370", "BAD": "#cc2f2f"},
}


def _load_db_file(path: str) -> dict:
    import gzip
    import json
    with gzip.open(path, "rb") as f:
        data = json.loads(f.read().decode("utf-8"))
    if not isinstance(data, dict):
        return {}
    # YADDAŞ: marka adları çox təkrarlanır (44k girişdə ~3.5k unikal). intern ilə
    # eyni string bir dəfə saxlanır → bir neçə MB qənaət. Dəyər [brand, ad, codename].
    for v in data.values():
        if isinstance(v, list) and v and isinstance(v[0], str):
            v[0] = sys.intern(v[0])
    return data


def _model_db() -> dict:
    """Əvvəl yenilənmiş baza (EXE-nin yanında), yoxdursa EXE-nin içindəki."""
    global _MODEL_DB
    if _MODEL_DB is None:
        bundled = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
                               MODEL_DB_NAME)
        for path in (_user_db_path(), bundled):
            try:
                if os.path.isfile(path):
                    _MODEL_DB = _load_db_file(path)
                    if _MODEL_DB:
                        break
            except Exception as e:
                log_error(f"{MODEL_DB_NAME} ({path})", e)
        _MODEL_DB = _MODEL_DB or {}
    return _MODEL_DB


def build_model_db(raw_csv: bytes) -> dict:
    """Google Play 'supported_devices.csv' (UTF-16) → {"MODEL": [marka, ad, codename]}."""
    import collections
    import csv
    import io
    rows = list(csv.reader(io.StringIO(raw_csv.decode("utf-16"))))[1:]
    clean = lambda s: re.sub(r"\s+", " ", (s or "").strip())
    by_model = collections.defaultdict(list)
    for row in rows:
        if len(row) < 4:
            continue
        brand, name, device, model = (clean(x) for x in row[:4])
        if not model or len(model) > 40:
            continue
        by_model[model.upper()].append((brand, name, device))
    db = {}
    for model, cands in by_model.items():
        # Ən yaxşı ad: model kodunun özü olmayan, ən çox təkrarlanan ad
        names = collections.Counter(n for _, n, _ in cands if n and n.upper() != model)
        best = names.most_common(1)[0][0] if names else ""
        row = next((c for c in cands if c[1] == best), cands[0])
        db[model] = [row[0], best, row[2]]
    return db


def model_db_date():
    """Yenilənmiş bazanın tarixi (datetime) və ya None (yalnız EXE-dəki baza)."""
    try:
        return datetime.fromtimestamp(os.path.getmtime(_user_db_path()))
    except OSError:
        return None


def update_model_db(force=False) -> bool:
    """Baza 7 gündən köhnədirsə (və ya force) Google-dan yeniləyir.
    Yeniləndisə True. Xəta olarsa köhnə baza qalır."""
    global _MODEL_DB, _DEVICE_INDEX, _NAME_INDEX, _CODE_INDEX, _MOTO_DB_INDEX
    import gzip
    import json
    import urllib.request
    path = _user_db_path()
    date = model_db_date()
    if not force and date and (datetime.now() - date).days < MODEL_DB_UPDATE_DAYS:
        return False
    with urllib.request.urlopen(MODEL_DB_URL, timeout=60) as r:
        raw = r.read()
    db = build_model_db(raw)
    if len(db) < MODEL_DB_MIN_MODELS:
        raise ValueError(f"siyahı yarımçıqdır: {len(db)} model")
    old_n = len(_MODEL_DB or {})
    if old_n and len(db) < old_n * 0.8:   # yeni baza şübhəli dərəcədə kiçikdir — köhnəni saxla
        raise ValueError(f"yeni baza kiçikdir: {len(db)} < {old_n}")
    tmp = path + ".tmp"
    with gzip.open(tmp, "wb", compresslevel=9) as f:
        f.write(json.dumps(db, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    try:                            # geri qayıtmaq üçün əvvəlki bazanın nüsxəsi
        if os.path.exists(path):
            shutil.copy2(path, path + ".bak")
    except Exception:
        pass
    os.replace(tmp, path)          # yalnız tam yazılandan sonra köhnəni əvəz et
    # bütün keşlənmiş indeksləri sıfırla ki, yeni bazadan yenidən qurulsun
    # (əks halda "Baza yenilə"-dən sonra CPH/RMX axtarışı köhnə indeksdən işləyərdi)
    _MODEL_DB, _DEVICE_INDEX, _NAME_INDEX, _CODE_INDEX = db, None, None, None
    _MOTO_DB_INDEX = None          # Moto XT indeksi də yeni bazadan təzədən qurulsun
    return True


# ---------------------------------------------------------------------
# APPLE BAZASI (iPhone/iPad model adı + çip) — ipsw.me-dən yenilənir
# ---------------------------------------------------------------------
# ProductType (iPad4,7) → [bazar adı, çip]. "Baza yenilə" və həftəlik avto-yeniləmə
# bunu da onlayn çəkir — yeni iPhone/iPad həm ADI, həm ÇİPİ ilə avtomatik gəlir.
# Əsas mənbə AppleDB (appledb.dev): hər cihazın dəqiq 'soc'-u var ("A18 Pro").
# Ehtiyat mənbə ipsw.me: yalnız cpid verir, çip adı CPID_CHIP-dən tapılır.
APPLE_DB_URL = "https://api.appledb.dev/device/main.json"
APPLE_DB_URL_FALLBACK = "https://api.ipsw.me/v4/devices"
APPLE_DB_NAME = "apple_models.json.gz"
_APPLE_DB = None

# cpid (çip ID) → çip adı. ipsw 'platform'u bəzən boş verir, 'cpid' həmişə var.
CPID_CHIP = {
    0x8900: "APL0098", 0x8920: "S5L8920", 0x8930: "A4", 0x8940: "A5",
    0x8942: "A5", 0x8945: "A5X", 0x8950: "A6", 0x8955: "A6X", 0x8960: "A7",
    0x7000: "A8", 0x7001: "A8X", 0x8000: "A9", 0x8003: "A9", 0x8001: "A9X",
    0x8010: "A10 Fusion", 0x8011: "A10X Fusion", 0x8015: "A11 Bionic",
    0x8020: "A12 Bionic", 0x8027: "A12X Bionic", 0x8030: "A13 Bionic",
    0x8101: "A14 Bionic", 0x8103: "M1", 0x8110: "A15 Bionic", 0x8112: "M2",
    0x8120: "A16 Bionic", 0x8122: "M3", 0x8130: "A17 Pro", 0x8132: "M4",
    0x8140: "A18",
    # 0x8142/0x8150/... (gələcək nəsillər) — chip_from_cpid ardıcıllıqdan tapır
}


def chip_from_cpid(cpid):
    """cpid → çip adı. Əvvəl CPID_CHIP, yoxdursa Apple-ın sabit ardıcıllığı:
    0x81X0 → A(14+X) (0x8150=A19), 0x81X2 → M(X+1) (0x8142=M5). Yeni nəsil
    çip çıxanda da əl ilə əlavə etmədən ad tapılır. Tapılmasa None."""
    try:
        cpid = int(cpid, 16) if isinstance(cpid, str) else int(cpid)
    except (TypeError, ValueError):
        return None
    if cpid in CPID_CHIP:
        return CPID_CHIP[cpid]
    if (cpid & 0xFF00) == 0x8100:
        x, low = (cpid >> 4) & 0xF, cpid & 0xF
        if x >= 1 and low == 0:
            return f"A{14 + x}"
        if x >= 1 and low == 2:
            return f"M{x + 1}"
    return None


def _clean_apple_name(name: str) -> str:
    """'iPad mini 3 Wi-Fi + Cellular' / 'iPad mini 3 (WiFi)' → 'iPad mini 3'."""
    name = re.sub(r"\s*\((WiFi|Wi-Fi|Cellular|GSM|CDMA|Global|China|WiFi\+Cellular)\)",
                  "", name or "")
    name = re.sub(r"\s+Wi-?Fi(\s*\+\s*Cellular)?\s*$", "", name)
    return name.strip()


def build_apple_db(raw_json: bytes) -> dict:
    """Onlayn Apple cihaz siyahısı → {ProductType: [bazar adı, çip]} (iPhone/iPad).
    İki formatı oxuyur: AppleDB (dəqiq 'soc' var) və ipsw.me (yalnız cpid)."""
    import json as _json
    data = _json.loads(raw_json.decode("utf-8"))
    out = {}
    for x in data if isinstance(data, list) else []:
        ids = x.get("identifier") or []
        if isinstance(ids, str):
            ids = [ids]
        name = _clean_apple_name(x.get("name", ""))
        chip = x.get("soc") or chip_from_cpid(x.get("cpid"))
        for idf in ids:
            if idf.startswith(("iPhone", "iPad")):
                out[idf] = [name, chip]
    return out


def _apple_db() -> dict:
    """Yenilənmiş Apple bazası (EXE yanında), yoxdursa EXE-nin içindəki."""
    global _APPLE_DB
    if _APPLE_DB is None:
        bundled = os.path.join(getattr(sys, "_MEIPASS",
                               os.path.dirname(os.path.abspath(__file__))), APPLE_DB_NAME)
        for path in (os.path.join(os.path.dirname(_user_db_path()), APPLE_DB_NAME), bundled):
            try:
                if os.path.isfile(path):
                    _APPLE_DB = _load_db_file(path)
                    if _APPLE_DB:
                        break
            except Exception as e:
                log_error(f"{APPLE_DB_NAME} ({path})", e)
        _APPLE_DB = _APPLE_DB or {}
    return _APPLE_DB


def update_apple_db(force=False) -> bool:
    """Apple bazasını ipsw.me-dən yeniləyir (model DB ilə eyni cədvəldə)."""
    global _APPLE_DB
    import gzip
    import json
    import urllib.request
    path = os.path.join(os.path.dirname(_user_db_path()), APPLE_DB_NAME)
    try:
        date = datetime.fromtimestamp(os.path.getmtime(path))
        if not force and (datetime.now() - date).days < MODEL_DB_UPDATE_DAYS:
            return False
    except OSError:
        pass
    db, last_err = {}, None
    for url in (APPLE_DB_URL, APPLE_DB_URL_FALLBACK):   # əsas, alınmasa ehtiyat
        try:
            # AppleDB User-Agent-siz sorğunu 403 ilə rədd edir
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 TelefonDetektoru"})
            with urllib.request.urlopen(req, timeout=60) as r:
                db = build_apple_db(r.read())
            if len(db) >= 50:
                break
        except Exception as e:
            last_err = e
    if len(db) < 50:
        raise ValueError(f"Apple siyahısı alınmadı ({len(db)}): {last_err}")
    tmp = path + ".tmp"
    with gzip.open(tmp, "wb", compresslevel=9) as f:
        f.write(json.dumps(db, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    os.replace(tmp, path)
    _APPLE_DB = db
    return True


def apple_name_chip(ptype: str):
    """ProductType → (ad, çip). ƏVVƏL yenilənən onlayn baza (AppleDB — dəqiq və
    həmişə təzə), yalnız orada yoxdursa daxili ehtiyat cədvəl. Tapılmasa (None, None)."""
    hit = _apple_db().get(ptype) or [None, None]
    name = hit[0] or IPHONE_NAMES.get(ptype) or IPAD_NAMES.get(ptype)
    chip = hit[1] or APPLE_CHIP.get(ptype)
    return name, chip


IPSW_FW_URL = "https://api.ipsw.me/v4/device/{}?type=ipsw"
_IPSW_SIGNED_CACHE = {}


def latest_signed_ios(ptype: str):
    """ptype (iPhone14,5) üçün ipsw.me-dən bu DƏQIQ modelə imzalanan ən son iOS
    versiyasını qaytarır (əməliyyat üzrə keşlənir). Tapılmasa None."""
    if not ptype:
        return None
    if ptype in _IPSW_SIGNED_CACHE:
        return _IPSW_SIGNED_CACHE[ptype]
    import json
    import urllib.request
    ver = None
    try:
        req = urllib.request.Request(IPSW_FW_URL.format(ptype),
                                      headers={"User-Agent": "Mozilla/5.0 TelefonDetektoru"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        for fw in data.get("firmwares", []):
            if fw.get("signed"):
                ver = fw.get("version")
                break
    except Exception as e:
        log_error("latest_signed_ios", e)
    _IPSW_SIGNED_CACHE[ptype] = ver
    return ver


def model_lookup(code):
    """'CPH2481' → ('Oppo', 'OPPO Reno8 T', 'OP5709L1') və ya None."""
    hit = _model_db().get((code or "").strip().upper())
    return tuple(hit) if hit else None


def device_lookup(codename):
    """Codename → (marka, bazar adı): 'begonia' → ('Redmi', 'Redmi Note 8 Pro')."""
    global _DEVICE_INDEX
    if not codename:
        return None
    if _DEVICE_INDEX is None:
        idx = {}
        for brand, name, device in _model_db().values():
            if device and name:
                idx.setdefault(device.lower(), (brand, name))
        # Transsion (Infinix/Tecno/itel) bazada "Infinix-X6858" kimidir, fastboot
        # isə yalnız "X6858" verir — "-"-dən sonrakı hissə ilə də axtarılsın
        for dev, val in list(idx.items()):
            tail = dev.rsplit("-", 1)[-1] if "-" in dev else ""
            if len(tail) >= 4 and any(ch.isdigit() for ch in tail):
                idx.setdefault(tail, val)
        _DEVICE_INDEX = idx
    cn = codename.strip().lower()
    for key in (cn, cn.split("_")[0], cn.split("-")[0], cn.rsplit("-", 1)[-1]):
        if key and key in _DEVICE_INDEX:
            return _DEVICE_INDEX[key]
    return None


_NAME_INDEX = None


def _norm_name(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def codename_from_model(model: str):
    """Bazar adından və ya mötərizədəki koddan codename (bütün markalar):
    'Redmi 15' → 'creek', 'Oppo A74 (CPH2219)' → 'OP4F11L1'. Yalnız dəqiq
    uyğunluq — 'Redmi 15' heç vaxt 'Redmi 15C'-yə uyğun gəlmir."""
    global _NAME_INDEX
    if not model:
        return None
    code = re.search(r"\(([^)]+)\)\s*$", model)
    if code:
        hit = model_lookup(code.group(1))
        if hit and hit[2]:
            return hit[2]
    if _NAME_INDEX is None:
        import collections
        counts = collections.defaultdict(collections.Counter)
        for brand, name, device in _model_db().values():
            if name and device:
                counts[_norm_name(name)][device] += 1
        _NAME_INDEX = {n: c.most_common(1)[0][0] for n, c in counts.items()}
    name = _norm_name(re.sub(r"\s*\([^)]*\)\s*$", "", model))
    return _NAME_INDEX.get(name)


_CODE_INDEX = None


def code_from_name(name: str, group: str = None):
    """Bazar adından model kodu(ları): 'OPPO A5' → 'CPH1809'.
    Cihaz MTP/USB-də yalnız marketinq adını bildirəndə (CPH kodu yox),
    kodu bazadan əks-axtarışla tapır. Yalnız model-şablonuna (CPH.., RMX..,
    V.., Pixel..) uyğun kodlar qaytarılır. Eyni ada bir neçə kod uyğun
    gələrsə (məs. 'OPPO A3' → CPH1837 həm də CPH2669), '/' ilə birləşir.
    group verilərsə, yalnız həmin markanın kodları seçilir (başqa markanın
    eyniadlı modeli qarışmasın). Tapılmasa None."""
    global _CODE_INDEX
    if not name:
        return None
    if _CODE_INDEX is None:
        import collections
        idx = collections.defaultdict(list)
        for code, (brand, nm, _dev) in _model_db().items():
            if not nm:
                continue
            # YADDAŞ: code_from_name onsuz da yalnız model-şablonuna (CPH/RMX/
            # SM-/V...) uyğun kodları qaytarır. Ona görə yalnız onları indeksə
            # salırıq — qalan ~35k lazımsız giriş yaddaş yeyirdi (8 MB → ~2 MB).
            if not any(p.search(code) for _, p in MODEL_PATTERNS):
                continue
            for key in (_norm_name(nm), _norm_name(f"{brand} {nm}")):
                idx[key].append((brand, code))
        _CODE_INDEX = idx

    key = _norm_name(re.sub(r"\s*\([^)]*\)\s*$", "", name))
    cands = _CODE_INDEX.get(key)
    if not cands:
        return None
    if group:
        same = [(b, c) for b, c in cands if brand_group(b) == group]
        if same:
            cands = same
    # Yalnız model-şablonuna uyğun kodlar (CPH.., RMX..) — digərləri atılır
    codes = []
    for _b, c in cands:
        if any(p.search(c) for _, p in MODEL_PATTERNS) and c.upper() not in codes:
            codes.append(c.upper())
    if not codes:
        return None
    return " / ".join(codes[:3])


def with_market_name(code: str) -> str:
    """'CPH2481' → 'OPPO Reno8 T (CPH2481)'. Əvvəl əl ilə yoxlanmış cədvəl,
    sonra ümumi baza; heç birində yoxdursa kodun özü."""
    name = MODEL_MARKET_NAMES.get((code or "").upper())
    if not name:
        hit = model_lookup(code)
        name = hit[1] if hit and hit[1] else None
    return f"{name} ({code})" if name else code


def phone_identity(name: str, extra: str = ""):
    """WMI cihaz adından (qrup, model) çıxarır; telefon deyilsə None.
    Model kodu (CPH2179, RMX3085...) varsa o, yoxsa cihazın öz adı."""
    if not name or is_non_phone(f"{name} {extra}"):
        return None
    text = f"{name} {extra}"
    for brand, pattern in MODEL_PATTERNS:
        m = pattern.search(text)
        if m:
            code = m.group(0) if brand == "Google" else m.group(0).upper()   # "Pixel 7"
            # "OPPO A74" + "CPH2219" → "OPPO A74 (CPH2219)"
            if brand_group(name) == brand and code.upper() not in name.upper():
                return brand, f"{name.strip()} ({code})"
            return brand, with_market_name(code)
    group = brand_group(name)
    if group == "Apple":
        # "Apple iPhone" / "Apple Mobile Device USB Driver" — eyni telefon
        return "Apple", "iPhone"
    if not group:
        return None
    # Ad var, amma kod yoxdur (məs. "OPPO A5") — kodu bazadan əks-axtar:
    # "OPPO A5" → "OPPO A5 (CPH1809)"
    code = code_from_name(name, group)
    if code and code.upper() not in name.upper():
        return group, f"{name.strip()} ({code})"
    return group, name.strip()


# Telefon istehsalçılarının USB VID-ləri. Telefon MTP-də deyil (MIDI, yalnız
# şarj, PTP) qoşulanda Windows onu sadəcə "USB Composite Device" adlandırır —
# model kodu (məs. CPH2577) yalnız cihazın öz bildirdiyi addadır
# (DEVPKEY_Device_BusReportedDeviceDesc). Bu VID-lərdə həmin ad oxunur.
# Samsung və Apple-ın öz yolları var, ona görə burada yoxdur.
PHONE_VIDS = {
    "22D9": "Oppo",            # Oppo, Realme, yeni OnePlus (model kodu ilə dəqiqləşir)
    "2717": "Xiaomi/Redmi/POCO",
    "12D1": "Huawei/Honor",
    "339B": "Huawei/Honor",    # Honor (2020+)
    "2D95": "Vivo",
    "2A70": "OnePlus",
    "22B8": "Motorola",
    "2E04": "Nokia",
}


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]


def _devpkey(guid: str, pid: int) -> _DEVPROPKEY:
    import uuid
    u = uuid.UUID(guid)
    g = _GUID(u.time_low, u.time_mid, u.time_hi_version,
              (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    return _DEVPROPKEY(g, pid)


# DEVPKEY_Device_BusReportedDeviceDesc
_BUS_DESC_KEY = ("540b947e-8b40-45bc-a8a2-6a0b894cbda2", 4)


def bus_reported_desc(instance_id: str):
    """Cihazın USB-də özünün bildirdiyi ad (məs. 'CPH2577'); yoxdursa None."""
    try:
        cfg = ctypes.windll.cfgmgr32
        devinst = ctypes.c_ulong()
        if cfg.CM_Locate_DevNodeW(ctypes.byref(devinst), ctypes.c_wchar_p(instance_id), 0) != 0:
            return None
        key = _devpkey(*_BUS_DESC_KEY)
        ptype = ctypes.c_ulong()
        size = ctypes.c_ulong(0)
        cfg.CM_Get_DevNode_PropertyW(devinst, ctypes.byref(key), ctypes.byref(ptype),
                                     None, ctypes.byref(size), 0)
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if cfg.CM_Get_DevNode_PropertyW(devinst, ctypes.byref(key), ctypes.byref(ptype),
                                        buf, ctypes.byref(size), 0) != 0:
            return None
        return buf.raw.decode("utf-16-le", errors="ignore").rstrip("\x00").strip() or None
    except Exception:
        return None


def phone_by_vid(dev_id: str):
    """Ad ilə tanınmayan telefon: VID istehsalçınındırsa, cihazın öz
    bildirdiyi addan (qrup, model) çıxarır. Yalnız əsas cihaz (interfeys yox)."""
    m = re.match(r"USB\\VID_([0-9A-F]{4})&PID_[0-9A-F]{4}\\", dev_id.upper())
    if not m or m.group(1) not in PHONE_VIDS:
        return None
    desc = bus_reported_desc(dev_id)
    if not desc or is_non_phone(desc):
        return None
    # Ümumi bazada varsa — marka və ad oradan (şablona uyğun gəlməyən kodlar
    # da tapılır, məs. Honor "REA-NX9", Motorola "XT2343-2")
    hit = model_lookup(desc)
    if hit:
        return brand_group(hit[0]) or PHONE_VIDS[m.group(1)], with_market_name(desc)
    ident = phone_identity(desc)
    return ident if ident else (PHONE_VIDS[m.group(1)], desc)


# Çip kodu → ad. Bəzi telefonlar MIDI / şarj rejimində (və formatdan sonra)
# model əvəzinə platforma adı bildirir: "SM6375-QRD _SN:1624B292" — heç olmasa
# çip görünsün.
SOC_NAMES = {
    "MSM8917": "Snapdragon 425", "MSM8937": "Snapdragon 430", "MSM8940": "Snapdragon 435",
    "MSM8953": "Snapdragon 625", "SDM429": "Snapdragon 429", "SDM439": "Snapdragon 439",
    "SDM450": "Snapdragon 450", "SDM632": "Snapdragon 632", "SDM636": "Snapdragon 636",
    "SDM660": "Snapdragon 660", "SDM670": "Snapdragon 670", "SDM710": "Snapdragon 710",
    "SDM845": "Snapdragon 845",
    "SM4250": "Snapdragon 460", "SM4350": "Snapdragon 480", "SM4375": "Snapdragon 4 Gen 1",
    "SM4450": "Snapdragon 4 Gen 2", "SM6115": "Snapdragon 662", "SM6125": "Snapdragon 665",
    "SM6150": "Snapdragon 675", "SM6225": "Snapdragon 680", "SM6350": "Snapdragon 690",
    "SM6375": "Snapdragon 695", "SM6450": "Snapdragon 6 Gen 1", "SM7125": "Snapdragon 720G",
    "SM7150": "Snapdragon 730", "SM7225": "Snapdragon 750G", "SM7250": "Snapdragon 765G",
    "SM7325": "Snapdragon 778G", "SM7350": "Snapdragon 780G", "SM7435": "Snapdragon 7s Gen 2",
    "SM7450": "Snapdragon 7 Gen 1", "SM7475": "Snapdragon 7+ Gen 2", "SM7550": "Snapdragon 7 Gen 3",
    "SM8150": "Snapdragon 855", "SM8250": "Snapdragon 865", "SM8350": "Snapdragon 888",
    "SM8450": "Snapdragon 8 Gen 1", "SM8475": "Snapdragon 8+ Gen 1", "SM8550": "Snapdragon 8 Gen 2",
    "SM8650": "Snapdragon 8 Gen 3", "SM8750": "Snapdragon 8 Elite",
    # MediaTek (yalnız birmənalı kodlar)
    "MT6833": "Dimensity 700", "MT6853": "Dimensity 720", "MT6873": "Dimensity 800",
    "MT6877": "Dimensity 900", "MT6891": "Dimensity 1100", "MT6893": "Dimensity 1200",
    "MT6895": "Dimensity 8100", "MT6983": "Dimensity 9000", "MT6985": "Dimensity 9200",
    "MT6989": "Dimensity 9300",
    # Samsung Exynos
    "S5E9810": "Exynos 9810", "S5E9820": "Exynos 9820", "S5E9830": "Exynos 990",
    "S5E9840": "Exynos 2100", "S5E9925": "Exynos 2200", "S5E9945": "Exynos 2400",
    "S5E8825": "Exynos 1280",
}


def soc_name(text: str):
    """'SM6375-QRD' → 'Snapdragon 695 ( SM6375 )'; çip kodu yoxdursa None."""
    m = re.search(r"\b(SM\d{4}|SDM\d{3}|MSM\d{4}|MT\d{4})", (text or "").upper())
    if not m:
        return None
    code = m.group(1)
    return f"{SOC_NAMES[code]} ( {code} )" if code in SOC_NAMES else code


def chip_from_props(props):
    """Android property-lərindən çip: 'Exynos 2200 ( s5e9925 )'. Dəqiq çip kodu
    HƏMİŞƏ mötərzidə yazılır; ad bilinmirsə ailə adı ('MediaTek', 'Snapdragon'...)
    ilə göstərilir. Çip tapılmasa None."""
    p = props or {}
    generic = {"", "unknown", "qcom", "mt", "default", "generic", "exynos", "universal"}
    code = ""
    for k in ("ro.soc.model", "ro.vendor.qti.soc_model", "ro.board.platform",
              "ro.hardware.chipname", "ro.hardware", "ro.product.board", "ro.boot.hardware"):
        v = (p.get(k) or "").strip()
        if v and v.lower() not in generic and not v.lower().startswith("unknown"):
            code = v
            break
    if not code:
        return None
    up, low = code.upper(), code.lower()
    name = SOC_NAMES.get(up)
    if not name:
        m = re.fullmatch(r"exynos(\d{3,4})", low)
        if m:
            name = f"Exynos {m.group(1)}"
        elif low.startswith(("s5e", "exynos", "universal")):
            name = "Exynos"
        elif up.startswith(("SM", "SDM", "MSM")) or (p.get("ro.hardware") or "").lower() == "qcom":
            name = "Snapdragon"
        elif low.startswith("mt"):
            name = "MediaTek"
        elif low.startswith(("kirin", "hi")):
            name = "Kirin"
        elif low.startswith(("ums", "sc", "t6", "t7")):
            name = "Unisoc"
        else:
            name = "SoC"
    shown = up if up.startswith(("SM", "SDM", "MSM", "MT")) else low
    return f"{name} ( {shown} )"


def _usb_children(instance_id: str) -> list:
    """Kompozit USB cihazın interfeyslərinin (MI_xx) instance ID-ləri."""
    out = []
    try:
        cm = ctypes.windll.cfgmgr32
        dev = ctypes.c_ulong()
        if cm.CM_Locate_DevNodeW(ctypes.byref(dev), ctypes.c_wchar_p(instance_id), 0) != 0:
            return out
        child = ctypes.c_ulong()
        ok = cm.CM_Get_Child(ctypes.byref(child), dev, 0) == 0
        while ok:
            buf = ctypes.create_unicode_buffer(400)
            if cm.CM_Get_Device_IDW(child, buf, 400, 0) == 0:
                out.append(buf.value)
            nxt = ctypes.c_ulong()
            ok = cm.CM_Get_Sibling(ctypes.byref(nxt), child, 0) == 0
            child = nxt
    except Exception:
        pass
    return out


def usb_device_strings(instance_id: str) -> dict:
    """Telefonun USB-də özünün yazdığı sətirlər (istehsalçı, məhsul, seriya).
    Windows istehsalçı sətrini saxlamır — interfeyslərdən biri WinUSB-yə
    bağlıdırsa (məs. MIDI interfeysi ADB sürücüsü ilə), birbaşa cihazdan
    oxunur. Alınmasa boş dict."""
    import uuid
    import winreg
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
                                ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    cm = ctypes.windll.cfgmgr32
    for child in _usb_children(instance_id):
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                               "SYSTEM\\CurrentControlSet\\Enum\\" + child + "\\Device Parameters")
        except OSError:
            continue
        guids = []
        for n in ("DeviceInterfaceGUIDs", "DeviceInterfaceGUID"):
            try:
                v, _ = winreg.QueryValueEx(k, n)
                guids += v if isinstance(v, list) else [v]
            except OSError:
                pass
        winreg.CloseKey(k)
        for g in guids:
            try:
                u = uuid.UUID(g.strip("{}"))
                gu = _GUID(u.time_low, u.time_mid, u.time_hi_version,
                           (ctypes.c_ubyte * 8)(*u.bytes[8:]))
                size = ctypes.c_ulong()
                cm.CM_Get_Device_Interface_List_SizeW(ctypes.byref(size), ctypes.byref(gu),
                                                      ctypes.c_wchar_p(child), 0)
                if size.value < 2:
                    continue
                lst = ctypes.create_unicode_buffer(size.value)
                cm.CM_Get_Device_Interface_ListW(ctypes.byref(gu), ctypes.c_wchar_p(child),
                                                 lst, size.value, 0)
                paths = [p for p in lst[:size.value].split("\0") if p]
            except Exception:
                continue
            for path in paths:
                strings = _winusb_strings(k32, path)
                if strings:
                    return strings
    return {}


def _winusb_strings(k32, path: str) -> dict:
    try:
        wu = ctypes.WinDLL("winusb", use_last_error=True)
    except OSError:
        return {}
    h = k32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000080, None)
    if not h or h == ctypes.c_void_p(-1).value:
        return {}
    wh = ctypes.c_void_p()
    try:
        if not wu.WinUsb_Initialize(ctypes.c_void_p(h), ctypes.byref(wh)):
            return {}
        try:
            def desc(typ, idx, lang=0):
                b = (ctypes.c_ubyte * 255)()
                n = ctypes.c_ulong()
                if wu.WinUsb_GetDescriptor(wh, ctypes.c_ubyte(typ), ctypes.c_ubyte(idx),
                                           ctypes.c_ushort(lang), b, 255, ctypes.byref(n)):
                    return bytes(b[:n.value])
                return None

            dd = desc(1, 0)   # device descriptor
            if not dd or len(dd) < 17:
                return {}
            out = {}
            for key, idx in (("manufacturer", dd[14]), ("product", dd[15]), ("serial", dd[16])):
                s = desc(3, idx, 0x0409) if idx else None
                if s and len(s) > 2:
                    out[key] = s[2:].decode("utf-16-le", errors="ignore").strip("\x00 ")
            return out
        finally:
            wu.WinUsb_Free(wh)
    except Exception:
        return {}
    finally:
        k32.CloseHandle(h)


def phone_by_platform(dev_id: str):
    """Telefon model bildirmir (MIDI/şarj rejimi, çox vaxt formatdan sonra):
    VID ümumidir (Google 18D1), ad isə platforma adıdır ("SM6375-QRD").
    Marka cihazın istehsalçı sətrindən, çip platforma adından, SN — oradan.
    Qaytarır: (qrup, model sətri, əlavə məlumat, rejim) və ya None."""
    did = dev_id.upper()
    if not did.startswith("USB\\VID_") or "&MI_" in did:
        return None
    desc = bus_reported_desc(dev_id) or ""
    chip = soc_name(desc)
    if not chip and "QRD" not in desc.upper():
        return None
    if is_non_phone(desc):
        return None
    strings = usb_device_strings(dev_id)
    maker = (strings.get("manufacturer") or "").strip()
    group = brand_group(maker) if maker else None
    sn = None
    m = re.search(r"_SN:([0-9A-Za-z]+)", desc)
    if m:
        sn = m.group(1).upper()
    elif strings.get("serial"):
        sn = strings["serial"].upper()
    # Rejim interfeysin adından: "MIDI function", "PTP" ...
    mode = "USB"
    for child in _usb_children(dev_id):
        cd = (bus_reported_desc(child) or "").upper()
        if "MIDI" in cd:
            mode = "MIDI"
            break
        if "PTP" in cd:
            mode = "PTP"
            break
    extra = {
        "cpu": chip,
        "sn": sn,
        "hint": f"model {mode} rejimində ötürülmür — Fayl köçürmə (MTP) və ya ADB lazımdır",
    }
    if group:
        return group, maker, extra, mode
    return "Android", maker or "Android telefon", extra, mode


# ADB getprop → markaya görə OS adı və versiyası
def os_from_props(group: str, props: dict):
    """(etiket, dəyər) — məs. ('MIUI', 'V12.5.8.0.RGGMIXM'); tapılmasa (None, None)."""
    g = (group or "").lower()
    get = lambda k: (props.get(k) or "").strip()
    if g.startswith("xiaomi"):
        if get("ro.mi.os.version.incremental"):
            return "HyperOS", get("ro.mi.os.version.incremental")
        return "MIUI", get("ro.build.version.incremental") or None
    if g.startswith("huawei"):
        magic = get("ro.build.version.magic")
        if magic:
            return "MagicOS", magic.split("_", 1)[-1]
        emui = get("ro.build.version.emui")
        if emui:
            return "EMUI", emui.split("_", 1)[-1]
        return None, None
    if g == "realme" and get("ro.build.version.realmeui"):
        return "Realme UI", get("ro.build.version.realmeui")
    if g in ("oppo", "realme", "oneplus"):
        rom = get("ro.build.version.oplusrom") or get("ro.build.version.opporom")
        if rom:
            return ("OxygenOS" if g == "oneplus" else "ColorOS"), rom
        return None, None
    if g == "vivo" and get("ro.vivo.os.version"):
        name = get("ro.vivo.os.name") or "Funtouch"
        return (name if "os" in name.lower() else f"{name} OS"), get("ro.vivo.os.version")
    return None, None


# ---------------------------------------------------------------------
# iPHONE (Apple Mobile Device Service / usbmuxd vasitəsilə)
# ---------------------------------------------------------------------
# iTunes / "Apple Devices" ilə gələn xidmət 127.0.0.1:27015-də işləyir. Onun
# üzərindən telefonun lockdownd xidmətinə qoşulub "Trust" basılmadan da
# ProductType (iPhone13,4), iOS versiyası, build, baseband və ECID oxunur.
# Seriya nömrəsi və IMEI isə "Trust"-sız verilmir (GetProhibited).

IPHONE_NAMES = {
    "iPhone8,1": "iPhone 6s", "iPhone8,2": "iPhone 6s Plus", "iPhone8,4": "iPhone SE",
    "iPhone9,1": "iPhone 7", "iPhone9,3": "iPhone 7", "iPhone9,2": "iPhone 7 Plus", "iPhone9,4": "iPhone 7 Plus",
    "iPhone10,1": "iPhone 8", "iPhone10,4": "iPhone 8", "iPhone10,2": "iPhone 8 Plus", "iPhone10,5": "iPhone 8 Plus",
    "iPhone10,3": "iPhone X", "iPhone10,6": "iPhone X",
    "iPhone11,2": "iPhone XS", "iPhone11,4": "iPhone XS Max", "iPhone11,6": "iPhone XS Max", "iPhone11,8": "iPhone XR",
    "iPhone12,1": "iPhone 11", "iPhone12,3": "iPhone 11 Pro", "iPhone12,5": "iPhone 11 Pro Max",
    "iPhone12,8": "iPhone SE (2nd)",
    "iPhone13,1": "iPhone 12 mini", "iPhone13,2": "iPhone 12", "iPhone13,3": "iPhone 12 Pro", "iPhone13,4": "iPhone 12 Pro Max",
    "iPhone14,4": "iPhone 13 mini", "iPhone14,5": "iPhone 13", "iPhone14,2": "iPhone 13 Pro", "iPhone14,3": "iPhone 13 Pro Max",
    "iPhone14,6": "iPhone SE (3rd)",
    "iPhone14,7": "iPhone 14", "iPhone14,8": "iPhone 14 Plus", "iPhone15,2": "iPhone 14 Pro", "iPhone15,3": "iPhone 14 Pro Max",
    "iPhone15,4": "iPhone 15", "iPhone15,5": "iPhone 15 Plus", "iPhone16,1": "iPhone 15 Pro", "iPhone16,2": "iPhone 15 Pro Max",
    "iPhone17,3": "iPhone 16", "iPhone17,4": "iPhone 16 Plus", "iPhone17,1": "iPhone 16 Pro", "iPhone17,2": "iPhone 16 Pro Max",
    "iPhone17,5": "iPhone 16e",
    "iPhone18,3": "iPhone 17", "iPhone18,4": "iPhone Air", "iPhone18,1": "iPhone 17 Pro", "iPhone18,2": "iPhone 17 Pro Max",
}

USBMUXD_ADDR = ("127.0.0.1", 27015)
LOCKDOWN_PORT = 62078


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("bağlantı kəsildi")
        buf += chunk
    return buf


def _usbmux_request(sock, payload):
    import plistlib
    data = plistlib.dumps(payload)
    sock.sendall(struct.pack("<IIII", 16 + len(data), 1, 8, 1) + data)
    length = struct.unpack("<I", _recv_exact(sock, 16)[:4])[0]
    return plistlib.loads(_recv_exact(sock, length - 16))


def usbmux_devices():
    """USB ilə qoşulu iPhone-lar: {DeviceID: UDID}. Xidmət yoxdursa {}."""
    try:
        with socket.create_connection(USBMUXD_ADDR, timeout=3) as s:
            r = _usbmux_request(s, {"MessageType": "ListDevices",
                                    "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
        return {d["DeviceID"]: d["Properties"].get("SerialNumber", "")
                for d in r.get("DeviceList", [])
                if d.get("Properties", {}).get("ConnectionType") == "USB"}
    except Exception:
        return {}


def read_iphone(device_id):
    """lockdownd-dən 'Trust'-sız oxunan bütün dəyərlər (dict) və ya None."""
    import plistlib
    try:
        with socket.create_connection(USBMUXD_ADDR, timeout=5) as s:
            r = _usbmux_request(s, {"MessageType": "Connect", "DeviceID": device_id,
                                    "PortNumber": socket.htons(LOCKDOWN_PORT),
                                    "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
            if r.get("Number") != 0:
                return None
            req = plistlib.dumps({"Label": "TelefonDetektoru", "Request": "GetValue"})
            s.sendall(struct.pack(">I", len(req)) + req)
            n = struct.unpack(">I", _recv_exact(s, 4))[0]
            values = plistlib.loads(_recv_exact(s, n)).get("Value")
        return values if isinstance(values, dict) else None
    except Exception as e:
        log_error("read_iphone", e)
        return None


# Apple Mobile Device Service "Trust" (cütləşmə) qeydlərini burada saxlayır.
# <UDID>.plist faylında HostID, SystemBUID və host sertifikat/açarı olur —
# onlarla 3uTools kimi etibarlı (SSL) lockdown sessiyası qurmaq olar.
LOCKDOWN_DIR = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                            "Apple", "Lockdown")


def _lockdown_pairing(udid: str):
    """<UDID>.plist cütləşmə qeydi (Trust-dan sonra yaranır) və ya None."""
    if not udid:
        return None
    import plistlib
    path = os.path.join(LOCKDOWN_DIR, f"{udid}.plist")
    try:
        if os.path.isfile(path):
            with open(path, "rb") as f:
                return plistlib.load(f)
    except Exception as e:
        log_error("lockdown_pairing", e)
    return None


def _ld_send(sock, payload):
    import plistlib
    data = plistlib.dumps(payload)
    sock.sendall(struct.pack(">I", len(data)) + data)


def _ld_recv(sock):
    import plistlib
    n = struct.unpack(">I", _recv_exact(sock, 4))[0]
    return plistlib.loads(_recv_exact(sock, n))


JAILBREAK_BUNDLES = ("com.saurik.Cydia", "org.coolstar.SileoStore", "xyz.willy.Zebra",
                      "com.opa334.TrollStore", "com.ex.substitute", "org.swift.chimera",
                      "com.linusyang.jailbreakenabler", "com.ChISel.Sileo")


def _iphone_jailbreak_check(device_id, lock_sock, rec):
    """com.apple.mobile.installation_proxy ilə quraşdırılmış proqramları gəzib
    məlum jailbreak proqramlarından (Cydia/Sileo/Zebra/TrollStore) biri varmı
    yoxlayır. Tapılarsa True, tapılmazsa False, xidmət açılmazsa None."""
    import ssl
    _ld_send(lock_sock, {"Label": "TelefonDetektoru", "Request": "StartService",
                         "Service": "com.apple.mobile.installation_proxy"})
    r = _ld_recv(lock_sock)
    if not r.get("Port"):
        return None
    s2 = socket.create_connection(USBMUXD_ADDR, timeout=8)
    cert_path = None
    try:
        rr = _usbmux_request(s2, {"MessageType": "Connect", "DeviceID": device_id,
                                  "PortNumber": socket.htons(r["Port"]),
                                  "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
        if rr.get("Number") != 0:
            return None
        c = s2
        if r.get("EnableServiceSSL"):
            fd, cert_path = tempfile.mkstemp(suffix=".pem")
            with os.fdopen(fd, "wb") as f:
                f.write(rec["HostCertificate"] + b"\n" + rec["HostPrivateKey"])
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                ctx.set_ciphers("DEFAULT@SECLEVEL=0")
            except Exception:
                pass
            ctx.load_cert_chain(cert_path)
            c = ctx.wrap_socket(s2, server_side=False)
        _ld_send(c, {"Command": "Browse", "ClientOptions": {"ApplicationType": "User"}})
        found = False
        for _ in range(200):   # Browse bir neçə mesajda gəlir, Complete-ə qədər
            resp = _ld_recv(c)
            if not resp:
                break
            for app in (resp.get("CurrentList") or []):
                if app.get("CFBundleIdentifier") in JAILBREAK_BUNDLES:
                    found = True
            if resp.get("Status") == "Complete":
                break
        return found
    except Exception as e:
        log_error("iphone_jailbreak_check", e)
        return None
    finally:
        try:
            s2.close()
        except Exception:
            pass
        if cert_path:
            try:
                os.unlink(cert_path)
            except Exception:
                pass


def _iphone_battery_diag(device_id, lock_sock, rec, getval=None):
    """diagnostics_relay → IOPMPowerSource: dövr, dizayn və real tutum.
    Qaytarır {"cycles": int, "health": int(%)} (olan hissələr) və ya {}."""
    import ssl
    _ld_send(lock_sock, {"Label": "TelefonDetektoru", "Request": "StartService",
                         "Service": "com.apple.mobile.diagnostics_relay"})
    r = _ld_recv(lock_sock)
    if not r.get("Port"):
        return {}
    s2 = socket.create_connection(USBMUXD_ADDR, timeout=8)
    cert_path = None
    try:
        rr = _usbmux_request(s2, {"MessageType": "Connect", "DeviceID": device_id,
                                  "PortNumber": socket.htons(r["Port"]),
                                  "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
        if rr.get("Number") != 0:
            return {}
        c = s2
        if r.get("EnableServiceSSL"):
            fd, cert_path = tempfile.mkstemp(suffix=".pem")
            with os.fdopen(fd, "wb") as f:
                f.write(rec["HostCertificate"] + b"\n" + rec["HostPrivateKey"])
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                ctx.set_ciphers("DEFAULT@SECLEVEL=0")
            except Exception:
                pass
            ctx.load_cert_chain(cert_path)
            c = ctx.wrap_socket(s2, server_side=False)
        _ld_send(c, {"Request": "IORegistry", "EntryClass": "IOPMPowerSource"})
        resp = _ld_recv(c)
        d = (resp.get("Diagnostics") or {}).get("IORegistry") if isinstance(resp.get("Diagnostics"), dict) else None
        if not isinstance(d, dict):
            return {}
        out = {}
        cyc = d.get("CycleCount")
        if isinstance(cyc, int) and 0 < cyc < 5000:
            out["cycles"] = cyc
        design = d.get("DesignCapacity")
        raw = d.get("AppleRawMaxCapacity") or d.get("NominalChargeCapacity")
        if isinstance(design, int) and isinstance(raw, int) and design > 500 and 0 < raw <= design * 1.1:
            out["health"] = min(100, round(raw * 100 / design))
            out["mah"] = f"{raw}/{design} mAh"
        return out
    finally:
        try:
            s2.close()
        except Exception:
            pass
        if cert_path:
            try:
                os.unlink(cert_path)
            except Exception:
                pass


def iphone_trusted_info(device_id, udid):
    """Telefon 'Trust' edilibsə, cütləşmə qeydi ilə SSL lockdown sessiyası qurub
    yalnız etibarlı sessiyada gələn dəyərləri oxuyur: Find My (com.apple.fmip/
    IsAssociated), seriya nömrəsi və IMEI (bunlar Trust-suz gəlmir). 3uTools
    da belə oxuyur. Qaytarır: {"find_my": bool|None, "sn": str|None,
    "imei": str|None} və ya heç nə alınmasa None."""
    rec = _lockdown_pairing(udid)
    if not rec or "HostID" not in rec:
        return None
    import ssl
    s = None
    sock = None
    cert_path = None
    try:
        s = socket.create_connection(USBMUXD_ADDR, timeout=8)
        r = _usbmux_request(s, {"MessageType": "Connect", "DeviceID": device_id,
                                "PortNumber": socket.htons(LOCKDOWN_PORT),
                                "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
        if r.get("Number") != 0:
            return None
        _ld_send(s, {"Label": "TelefonDetektoru", "Request": "QueryType"})
        _ld_recv(s)
        _ld_send(s, {"Label": "TelefonDetektoru", "Request": "StartSession",
                     "HostID": rec["HostID"], "SystemBUID": rec.get("SystemBUID")})
        ss = _ld_recv(s)
        if ss.get("Error"):
            return None
        sock = s
        if ss.get("EnableSessionSSL"):
            fd, cert_path = tempfile.mkstemp(suffix=".pem")
            with os.fdopen(fd, "wb") as f:
                f.write(rec["HostCertificate"] + b"\n" + rec["HostPrivateKey"])
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                ctx.set_ciphers("DEFAULT@SECLEVEL=0")   # Apple köhnə sertifikat/şifrə işlədir
            except Exception:
                pass
            ctx.load_cert_chain(cert_path)
            sock = ctx.wrap_socket(s, server_side=False)

        def getval(domain=None, key=None):
            req = {"Label": "TelefonDetektoru", "Request": "GetValue"}
            if domain:
                req["Domain"] = domain
            if key:
                req["Key"] = key
            _ld_send(sock, req)
            return _ld_recv(sock).get("Value")

        fm = getval(domain="com.apple.fmip", key="IsAssociated")
        sn = getval(key="SerialNumber")
        imei = getval(key="InternationalMobileEquipmentIdentity")
        log_at("findmy", f"{udid}: IsAssociated={fm!r} SN={sn!r} IMEI={imei!r}")
        extra = {}
        try:   # əlavə (yalnız oxuma): IMEI 2, MAC-lar, batareya faizi, aktivləşmə
            extra["imei2"] = getval(key="InternationalMobileEquipmentIdentity2")
            extra["wifi_mac"] = getval(key="WiFiAddress")
            extra["bt_mac"] = getval(key="BluetoothAddress")
            extra["activation"] = getval(key="ActivationState")
            extra["battery_level"] = getval(domain="com.apple.mobile.battery", key="BatteryCurrentCapacity")
            extra["battery_charging"] = getval(domain="com.apple.mobile.battery", key="BatteryIsCharging")
            extra["disk_total"] = getval(domain="com.apple.disk_usage", key="TotalDiskCapacity")
            extra["disk_free"] = getval(domain="com.apple.disk_usage", key="TotalDataAvailable")
        except Exception as e:
            log_error("iphone_extra", e)
        try:   # pil sağlamlığı və dövr sayı (diagnostics_relay, yalnız oxuma)
            extra.update(_iphone_battery_diag(device_id, sock, rec, getval=None) or {})
        except Exception as e:
            log_error("iphone_batt_diag", e)
        try:   # jailbreak əlamətləri (installation_proxy, yalnız oxuma)
            extra["jailbreak"] = _iphone_jailbreak_check(device_id, sock, rec)
        except Exception as e:
            log_error("iphone_jailbreak", e)
        return {
            "extra": extra,
            "find_my": fm if isinstance(fm, bool) else None,
            "sn": sn if isinstance(sn, str) and sn else None,
            "imei": imei if isinstance(imei, str) and imei else None,
        }
    except Exception as e:
        log_error("iphone_trusted_info", e)
        return None
    finally:
        for c in (sock, s):
            try:
                if c:
                    c.close()
            except Exception:
                pass
        if cert_path:
            try:
                os.unlink(cert_path)
            except Exception:
                pass


# Recovery/DFU-da model yoxdur, yalnız prosessor (CPID) bilinir → telefon ailəsi
IPHONE_CPID_FAMILY = {
    "8000": "iPhone 6s / 6s Plus / SE (A9)", "8003": "iPhone 6s / 6s Plus / SE (A9)",
    "8010": "iPhone 7 / 7 Plus (A10)",
    "8015": "iPhone 8 / 8 Plus / X (A11)",
    "8020": "iPhone XS / XS Max / XR (A12)",
    "8030": "iPhone 11 / 11 Pro / SE 2 (A13)",
    "8101": "iPhone 12 seriyası (A14)",
    "8110": "iPhone 13 / 14 seriyası (A15)",
    "8120": "iPhone 14 Pro / 15 seriyası (A16)",
    "8130": "iPhone 15 Pro seriyası (A17 Pro)",
    "8140": "iPhone 16 seriyası (A18)",
    "8150": "iPhone 17 seriyası",
    "8160": "iPhone 18 seriyası",
}

# Recovery/DFU-da ProductType oxunmur, amma USB sətri CPID (çip) və BDID (board)
# verir — bu ikisi birlikdə DƏQİQ modeli göstərir. Açar: "CPID:BDID" (CPID 4-hex,
# BDID onluq ədəd). Mənbə: ipsw.me cihaz bazası.
RECOVERY_MODELS = {
    "8015:6": "iPhone X (iPhone10,3)", "8015:14": "iPhone X (iPhone10,6)",
    # A9 / A10 / A11 (CPID:BDID — ipsw.me API ilə yoxlanıb; 3uTools da eyni verir)
    "8000:4": "iPhone 6s (iPhone8,1)", "8003:4": "iPhone 6s (iPhone8,1)",
    "8000:6": "iPhone 6s Plus (iPhone8,2)", "8003:6": "iPhone 6s Plus (iPhone8,2)",
    "8003:2": "iPhone SE (iPhone8,4)",
    "8010:8": "iPhone 7 (iPhone9,1)", "8010:10": "iPhone 7 Plus (iPhone9,2)",
    "8010:12": "iPhone 7 (iPhone9,3)", "8010:14": "iPhone 7 Plus (iPhone9,4)",
    "8015:2": "iPhone 8 (iPhone10,1)", "8015:4": "iPhone 8 Plus (iPhone10,2)",
    "8015:10": "iPhone 8 (iPhone10,4)", "8015:12": "iPhone 8 Plus (iPhone10,5)",
    "8020:14": "iPhone XS (iPhone11,2)", "8020:10": "iPhone XS Max CN (iPhone11,4)",
    "8020:26": "iPhone XS Max (iPhone11,6)", "8020:12": "iPhone XR (iPhone11,8)",
    "8030:4": "iPhone 11 (iPhone12,1)", "8030:6": "iPhone 11 Pro (iPhone12,3)",
    "8030:2": "iPhone 11 Pro Max (iPhone12,5)", "8030:16": "iPhone SE 2020 (iPhone12,8)",
    "8101:10": "iPhone 12 mini (iPhone13,1)", "8101:12": "iPhone 12 (iPhone13,2)",
    "8101:14": "iPhone 12 Pro (iPhone13,3)", "8101:8": "iPhone 12 Pro Max (iPhone13,4)",
    "8110:12": "iPhone 13 Pro (iPhone14,2)", "8110:14": "iPhone 13 Pro Max (iPhone14,3)",
    "8110:8": "iPhone 13 mini (iPhone14,4)", "8110:10": "iPhone 13 (iPhone14,5)",
    "8110:16": "iPhone SE 2022 (iPhone14,6)", "8110:24": "iPhone 14 (iPhone14,7)",
    "8110:26": "iPhone 14 Plus (iPhone14,8)",
    "8120:12": "iPhone 14 Pro (iPhone15,2)", "8120:14": "iPhone 14 Pro Max (iPhone15,3)",
    "8120:8": "iPhone 15 (iPhone15,4)", "8120:10": "iPhone 15 Plus (iPhone15,5)",
    "8130:4": "iPhone 15 Pro (iPhone16,1)", "8130:6": "iPhone 15 Pro Max (iPhone16,2)",
    "8140:12": "iPhone 16 Pro (iPhone17,1)", "8140:14": "iPhone 16 Pro Max (iPhone17,2)",
    "8140:8": "iPhone 16 (iPhone17,3)", "8140:10": "iPhone 16 Plus (iPhone17,4)",
    "8140:4": "iPhone 16e (iPhone17,5)",
    "8150:12": "iPhone 17 Pro (iPhone18,1)", "8150:14": "iPhone 17 Pro Max (iPhone18,2)",
    "8150:8": "iPhone 17 (iPhone18,3)", "8150:10": "iPhone Air (iPhone18,4)",
    "8150:22": "iPhone 17e (iPhone18,5)",
    "8160:10": "iPhone 18 Pro (iPhone19,2)", "8160:12": "iPhone 18 Pro Max US (iPhone19,3)",
    "8160:18": "iPhone 18 Pro Max (iPhone19,7)",
}


def iphone_recovery_info(did: str) -> dict:
    """Recovery/DFU cihazının USB identifikatorundan dəqiq model, SN, ECID, BDID.
    CPID+BDID birlikdə dəqiq modeli verir; tapılmasa A-çip ailəsinə düşür."""
    cpid = re.search(r"CPID:([0-9A-F]{4})", did)
    bdid = re.search(r"BDID:([0-9A-F]+)", did)
    ecid = re.search(r"ECID:([0-9A-F]+)", did)
    srnm = re.search(r"SRNM:\[([A-Z0-9]+)\]", did)

    model = None
    if cpid and bdid:
        model = RECOVERY_MODELS.get(f"{cpid.group(1)}:{int(bdid.group(1), 16)}")
    if not model and cpid:
        model = IPHONE_CPID_FAMILY.get(cpid.group(1))
    if not model:
        model = f"iPhone (CPID {cpid.group(1)})" if cpid else "iPhone"

    fam = IPHONE_CPID_FAMILY.get(cpid.group(1), "") if cpid else ""
    chip = re.search(r"\((A\d+[^)]*)\)", fam)
    return {
        "model": model,
        "sn": srnm.group(1) if srnm else None,
        "ecid": ecid.group(1).lstrip("0") if ecid else None,
        "cpu": chip.group(1) if chip else None,
        "mode": "Recovery" if "PID_1281" in did else "DFU",
    }


_MD_DLL = None


def _mobiledevice_dll():
    """Apple-ın MobileDevice.dll-i (iTunes/Apple Devices ilə gəlir). Yoxdursa None."""
    global _MD_DLL
    if _MD_DLL is None:
        amds = os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                            "Common Files", "Apple", "Mobile Device Support")
        try:
            os.add_dll_directory(amds)
            _MD_DLL = ctypes.CDLL(os.path.join(amds, "MobileDevice.dll"))
        except Exception as e:
            log_error("mobiledevice_dll", e)
            _MD_DLL = False
    return _MD_DLL or None


def reboot_recovery_device(timeout=2.0) -> bool:
    """Recovery rejimindəki iPhone-u normal rejimə qaytarır (Apple-ın
    AMRecoveryModeDeviceReboot funksiyası ilə). Cihaz tapılıb reboot
    edilsə True, əks halda False. Yalnız iTunes/Apple Devices qurulu olanda."""
    md = _mobiledevice_dll()
    if not md:
        return False
    from ctypes import c_void_p, c_uint, c_int, CFUNCTYPE
    captured = {}
    CB = CFUNCTYPE(None, c_void_p)
    cbs = [CB(lambda d: None),                       # DFU connect
           CB(lambda d: captured.setdefault("dev", d)),  # Recovery connect
           CB(lambda d: None),                       # DFU disconnect
           CB(lambda d: None)]                       # Recovery disconnect
    try:
        md.AMRestoreRegisterForDeviceNotifications.restype = c_int
        md.AMRestoreRegisterForDeviceNotifications.argtypes = \
            [c_void_p, c_void_p, c_void_p, c_void_p, c_uint, c_void_p]
        md.AMRestoreRegisterForDeviceNotifications(
            ctypes.cast(cbs[0], c_void_p), ctypes.cast(cbs[1], c_void_p),
            ctypes.cast(cbs[2], c_void_p), ctypes.cast(cbs[3], c_void_p), 0, None)
        end = time.time() + timeout
        while time.time() < end and "dev" not in captured:
            time.sleep(0.15)
        dev = captured.get("dev")
        if not dev:
            return False
        # auto-boot=true olmasa iPhone yenidən başlayıb yenə Recovery-yə düşür
        try:
            md.AMRecoveryModeDeviceSetAutoBoot.restype = c_int
            md.AMRecoveryModeDeviceSetAutoBoot.argtypes = [c_void_p, c_int]
            log_at("recovery", f"SetAutoBoot rc={md.AMRecoveryModeDeviceSetAutoBoot(dev, 1)}")
        except Exception as e:
            log_error("recovery_autoboot", e)
        md.AMRecoveryModeDeviceReboot.restype = c_int
        md.AMRecoveryModeDeviceReboot.argtypes = [c_void_p]
        rc = md.AMRecoveryModeDeviceReboot(dev)
        log_at("recovery", f"AMRecoveryModeDeviceReboot rc={rc}")
        return rc == 0
    except Exception as e:
        log_error("reboot_recovery_device", e)
        return False
    finally:
        try:
            md.AMRestoreUnregisterForDeviceNotifications()
        except Exception:
            pass


def _no_window():
    return subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def fastboot_reboot() -> int:
    """Fastboot rejimindəki cihaz(lar)ı normal rejimə qaytarır (`fastboot reboot`).
    İstənilən marka (Xiaomi, və s.) üçün işləyir. Reboot edilən cihaz sayını qaytarır."""
    if not FASTBOOT_EXE:
        return 0
    n = 0
    try:
        out = subprocess.run([FASTBOOT_EXE, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=6, creationflags=_no_window()).stdout
        serials = [ln.split()[0] for ln in out.splitlines()
                   if ln.strip() and "fastboot" in ln.lower()]
        for s in serials:
            r = subprocess.run([FASTBOOT_EXE, "-s", s, "reboot"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=12, creationflags=_no_window())
            if r.returncode == 0:
                n += 1
        # QEYD: Əvvəl burada cihaz tapılmayanda 'fastboot reboot' (serialsız)
        # çağırılırdı — amma cihaz YOXKAN o əmr 12 saniyə İLİŞİR və hər reboot-u
        # (hətta iPhone/Samsung/adb cihazı olsa belə) ləngidirdi. 'fastboot devices'
        # qoşulu fastboot cihazını onsuz da etibarlı göstərir, ona görə o fallback
        # silindi — indi fastboot cihazı yoxdursa dərhal qayıdır.
    except Exception as e:
        log_error("fastboot_reboot", e)
    return n


def adb_supported_csc():
    """SamFw kimi: telefonun dəstəklədiyi CSC siyahısı ADB-dən oxunur
    (/optics/configs/carriers və .../single qovluqları). Tapılmasa boş siyahı."""
    if not ADB_EXE:
        return []
    no_window = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    found = set()
    with _ADB_LOCK:
        try:
            cmd = ("for d in /optics/configs/carriers /optics/configs/carriers/single "
                   "/prism/etc/carriers /prism/etc/carriers/single; do ls $d 2>/dev/null; done")
            out = subprocess.run([ADB_EXE, "shell", cmd], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=8,
                                 creationflags=no_window).stdout
            for name in out.split():
                if re.fullmatch(r"[A-Z0-9]{3}", name):
                    found.add(name)
        except Exception as e:
            log_error("adb_supported_csc", e)
    return sorted(found)


def adb_model() -> str:
    """ADB ilə qoşulu Samsung-un model adı (məs. SM-G981N); tapılmasa boş sətir."""
    if not ADB_EXE:
        return ""
    with _ADB_LOCK:
        try:
            out = subprocess.run([ADB_EXE, "shell", "getprop ro.product.model"], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=6,
                                 creationflags=_no_window()).stdout.strip()
            return out if re.fullmatch(r"SM-[A-Z0-9]{3,8}", out) else ""
        except Exception as e:
            log_error("adb_model", e)
            return ""


# ---- Ortaq "model → CSC" bazası (Cloudflare Worker, loginsiz) ----
# DİQQƏT: bu hissəni dəyişməyin — bütün PC-lərin ortaq bazasıdır (yaddaş: csc-model-database).
# CSC_DB_URL = Worker ünvanı. GET → bütün baza, POST {"model","codes"} → əlavə et.
CSC_DB_URL = "https://a-service-csc.o553115544.workers.dev"
CSC_DB_FILE = os.path.join(_log_dir, "csc_by_model.json")
_CSC_DB_LOCK = threading.Lock()
# Bazada və telefonda yoxdursa: modelin son hərfinə görə təxmini bölgə (N=Koreya, B=Avropa, U=ABŞ)
CSC_SUFFIX_RULE = {
    "N": ["KOO", "SKC", "KTC", "LUC"],
    "B": ["EUX", "XEF", "DBT", "BTU", "ITV", "PHE", "XEO", "XEU"],
    "U": ["XAA", "ATT", "TMB", "VZW", "SPR"],
}


def _csc_db_read() -> dict:
    try:
        with open(CSC_DB_FILE, encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _csc_db_merge(base: dict, extra: dict) -> bool:
    """extra-dakı modelləri base-ə birləşdirir (CSC-lər birləşir); dəyişiklik oldusa True."""
    changed = False
    for model, codes in (extra or {}).items():
        if not (isinstance(model, str) and re.fullmatch(r"SM-[A-Z0-9]{3,8}", model) and isinstance(codes, list)):
            continue
        good = {c for c in codes if isinstance(c, str) and re.fullmatch(r"[A-Z0-9]{3}", c)}
        new = sorted(set(base.get(model, [])) | good)
        if new != base.get(model):
            base[model] = new
            changed = True
    return changed


def _csc_db_save(db: dict):
    try:
        with open(CSC_DB_FILE, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=0, sort_keys=True)
    except Exception as e:
        log_error("csc_db_save", e)


def csc_db_sync():
    """Başlanğıcda fonda: ortaq bazanı endirib yerli nüsxə ilə birləşdirir (internet yoxdursa səssiz)."""
    def work():
        try:
            import urllib.request
            req = urllib.request.Request(CSC_DB_URL, headers={"User-Agent": "TelefonDetektoru"})
            with urllib.request.urlopen(req, timeout=15) as r:
                remote = json.loads(r.read().decode("utf-8"))
            with _CSC_DB_LOCK:
                db = _csc_db_read()
                if _csc_db_merge(db, remote):
                    _csc_db_save(db)
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()


def csc_db_learn(model: str, codes):
    """Telefondan oxunan real CSC siyahısını yerli bazaya yazır və ortaq bazaya göndərir."""
    if not model or not codes:
        return
    with _CSC_DB_LOCK:
        db = _csc_db_read()
        if _csc_db_merge(db, {model: list(codes)}):
            _csc_db_save(db)

    def work():
        try:
            import urllib.request
            body = json.dumps({"model": model, "codes": list(codes)}).encode("utf-8")
            req = urllib.request.Request(CSC_DB_URL, data=body, method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "User-Agent": "TelefonDetektoru"})
            urllib.request.urlopen(req, timeout=15).read()
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()


# ---- Proqramın səssiz özünü yeniləməsi (yalnız quraşdırılmış EXE) ----
# Fayl sizin Cloudflare Worker-dən gəlir: /update/meta və /update/chunk/N. SHA-256 yoxlanır.
UPDATE_URL = CSC_DB_URL + "/update"


def _parse_stamp(text):
    try:
        return datetime.strptime(str(text).strip(), "%d.%m.%y %H:%M")
    except Exception:
        return None


def update_download():
    """Yeni EXE varsa endirib SHA-256 ilə yoxlayır; yolu qaytarır (EXE.new), yoxsa None."""
    import urllib.request, hashlib
    hdr = {"User-Agent": "TelefonDetektoru"}

    def get(path, timeout):
        return urllib.request.urlopen(urllib.request.Request(UPDATE_URL + path, headers=hdr),
                                      timeout=timeout).read()
    meta = json.loads(get("/meta", 20).decode("utf-8"))
    new, cur = _parse_stamp(meta.get("stamp")), _parse_stamp(APP_VERSION)
    if not new or not cur or new <= cur:
        return None
    exe = sys.executable
    dst, tmp = exe + ".new", exe + ".update.part"
    want, size = str(meta.get("sha256", "")).lower(), int(meta.get("size", 0))
    if os.path.isfile(dst):
        h = hashlib.sha256()
        with open(dst, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        if h.hexdigest() == want:
            return dst
    h = hashlib.sha256()
    with open(tmp, "wb") as f:
        for i in range(int(meta.get("chunks", 0))):
            data = get(f"/chunk/{i}", 90)
            f.write(data)
            h.update(data)
    if h.hexdigest() != want or os.path.getsize(tmp) != size:
        os.remove(tmp)
        return None
    os.replace(tmp, dst)
    return dst


def update_apply_script(new_path: str, exe_path: str) -> str:
    """Köhnə EXE bağlanana qədər gözləyib yenisi ilə əvəz edən, sonra proqramı açan .bat yazır."""
    bat = os.path.join(_log_dir, "apply_update.bat")
    text = (
        "@echo off\r\n"
        f'copy /y "{exe_path}" "{exe_path}.old" >nul 2>&1\r\n'
        "set n=0\r\n:w\r\nping 127.0.0.1 -n 2 >nul\r\n"
        f'move /y "{new_path}" "{exe_path}" >nul 2>&1\r\n'
        "if not errorlevel 1 goto d\r\nset /a n+=1\r\nif %n% lss 60 goto w\r\n:d\r\n"
        f'start "" "{exe_path}"\r\n'
        '(goto) 2>nul & del "%~f0"\r\n'
    )
    with open(bat, "w", encoding="mbcs", newline="") as f:
        f.write(text)
    return bat


def csc_for_model(model: str):
    """Baza → son hərf qaydası. (siyahı, mənbə) qaytarır; tapılmasa ([], "")."""
    if model:
        with _CSC_DB_LOCK:
            codes = _csc_db_read().get(model)
        if codes:
            return list(codes), "baza"
        m = re.match(r"SM-[A-Z]\d+([A-Z])", model)
        if m and m.group(1) in CSC_SUFFIX_RULE:
            return list(CSC_SUFFIX_RULE[m.group(1)]), "model qaydası"
    return [], ""


def adb_reboot() -> int:
    """ADB (USB debugging) açıq Android cihaz(lar)ını normal rejimə reboot edir."""
    if not ADB_EXE:
        return 0
    _adb_server_ensure()
    n = 0
    with _ADB_LOCK:
        try:
            out = subprocess.run([ADB_EXE, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=6, creationflags=_no_window()).stdout
            for ln in out.splitlines():
                parts = ln.split()
                if len(parts) >= 2 and parts[1] in ("device", "recovery", "sideload"):
                    r = subprocess.run([ADB_EXE, "-s", parts[0], "reboot"], capture_output=True,
                                       text=True, encoding="utf-8", errors="replace", timeout=12, creationflags=_no_window())
                    if r.returncode == 0:
                        n += 1
        except Exception as e:
            log_error("adb_reboot", e)
        adb_release()   # telefon açılanda server onu yenidən tutmasın
    return n


def adb_reboot_mode(mode: str) -> int:
    """ADB (USB debugging) açıq Android-i seçilmiş rejimə salır: download (Samsung
    Odin), bootloader (Fastboot), recovery. Sayı qaytarır."""
    if not ADB_EXE or mode not in ("download", "bootloader", "recovery", "sideload", "poweroff"):
        return 0
    _adb_server_ensure()
    n = 0
    with _ADB_LOCK:
        try:
            out = subprocess.run([ADB_EXE, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=6, creationflags=_no_window()).stdout
            for ln in out.splitlines():
                parts = ln.split()
                if len(parts) >= 2 and parts[1] in ("device", "recovery", "sideload"):
                    args = ["-p"] if mode == "poweroff" else [mode]
                    r = subprocess.run([ADB_EXE, "-s", parts[0], "reboot", *args], capture_output=True,
                                       text=True, encoding="utf-8", errors="replace", timeout=12, creationflags=_no_window())
                    if r.returncode == 0:
                        n += 1
        except Exception as e:
            log_error("adb_reboot_mode", e)
        adb_release()
    return n


def fastboot_reboot_mode(mode: str) -> int:
    """Fastboot-dakı cihazı bootloader-ə (yenidən) və ya recovery-yə salır."""
    if not FASTBOOT_EXE or mode not in ("bootloader", "recovery", "poweroff"):
        return 0
    n = 0
    try:
        out = subprocess.run([FASTBOOT_EXE, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=6, creationflags=_no_window()).stdout
        for ln in out.splitlines():
            if ln.strip() and "fastboot" in ln.lower():
                if mode == "poweroff":
                    cmd = ["oem", "poweroff"]   # bütün cihazlar dəstəkləmir
                else:
                    cmd = ["reboot-bootloader"] if mode == "bootloader" else ["reboot", "recovery"]
                r = subprocess.run([FASTBOOT_EXE, "-s", ln.split()[0]] + cmd, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=12, creationflags=_no_window())
                if r.returncode == 0:
                    n += 1
    except Exception as e:
        log_error("fastboot_reboot_mode", e)
    return n


def iphone_reboot_mode(mode: str) -> int:
    """Trust edilmiş iPhone-u yenidən başladır (restart) və ya Recovery rejiminə salır
    (3uTools-un "Recovery rejiminə gir"i kimi; lockdown EnterRecovery)."""
    import ssl
    n = 0
    for dev, udid in usbmux_devices().items():
        rec = _lockdown_pairing(udid)
        if not rec or "HostID" not in rec:
            continue
        s = None
        cert_path = None
        try:
            s = socket.create_connection(USBMUXD_ADDR, timeout=8)
            r = _usbmux_request(s, {"MessageType": "Connect", "DeviceID": dev,
                                    "PortNumber": socket.htons(LOCKDOWN_PORT),
                                    "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
            if r.get("Number") != 0:
                continue
            _ld_send(s, {"Label": "TelefonDetektoru", "Request": "QueryType"})
            _ld_recv(s)
            sock = s
            if mode == "recovery":
                _ld_send(s, {"Label": "TelefonDetektoru", "Request": "StartSession",
                             "HostID": rec["HostID"], "SystemBUID": rec.get("SystemBUID")})
                ss = _ld_recv(s)
                if ss.get("Error"):
                    continue
                if ss.get("EnableSessionSSL"):
                    fd, cert_path = tempfile.mkstemp(suffix=".pem")
                    with os.fdopen(fd, "wb") as f:
                        f.write(rec["HostCertificate"] + b"\n" + rec["HostPrivateKey"])
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    try:
                        ctx.set_ciphers("DEFAULT@SECLEVEL=0")
                    except Exception:
                        pass
                    ctx.load_cert_chain(cert_path)
                    sock = ctx.wrap_socket(s, server_side=False)
                _ld_send(sock, {"Label": "TelefonDetektoru", "Request": "EnterRecovery"})
                resp = _ld_recv(sock)
                log_at("iphone", f"EnterRecovery: {resp!r}")
                if not resp.get("Error"):
                    n += 1
            else:
                # normal yenidən başlama: diagnostics_relay Restart (SSL sessiya lazım)
                n += _iphone_diag_restart(dev, rec)
        except Exception as e:
            log_error("iphone_reboot_mode", e)
        finally:
            try:
                if s:
                    s.close()
            except Exception:
                pass
            if cert_path:
                try:
                    os.unlink(cert_path)
                except Exception:
                    pass
    return n


def _iphone_diag_restart(device_id, rec) -> int:
    """diagnostics_relay "Restart" — iPhone-u normal yenidən başladır."""
    import ssl
    s = socket.create_connection(USBMUXD_ADDR, timeout=8)
    cert_path = None
    try:
        r = _usbmux_request(s, {"MessageType": "Connect", "DeviceID": device_id,
                                "PortNumber": socket.htons(LOCKDOWN_PORT),
                                "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
        if r.get("Number") != 0:
            return 0
        _ld_send(s, {"Label": "TelefonDetektoru", "Request": "QueryType"})
        _ld_recv(s)
        _ld_send(s, {"Label": "TelefonDetektoru", "Request": "StartSession",
                     "HostID": rec["HostID"], "SystemBUID": rec.get("SystemBUID")})
        ss = _ld_recv(s)
        if ss.get("Error"):
            return 0
        fd, cert_path = tempfile.mkstemp(suffix=".pem")
        with os.fdopen(fd, "wb") as f:
            f.write(rec["HostCertificate"] + b"\n" + rec["HostPrivateKey"])
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT@SECLEVEL=0")
        except Exception:
            pass
        ctx.load_cert_chain(cert_path)
        sock = ctx.wrap_socket(s, server_side=False) if ss.get("EnableSessionSSL") else s
        _ld_send(sock, {"Label": "TelefonDetektoru", "Request": "StartService",
                        "Service": "com.apple.mobile.diagnostics_relay"})
        sv = _ld_recv(sock)
        if not sv.get("Port"):
            return 0
        s2 = socket.create_connection(USBMUXD_ADDR, timeout=8)
        try:
            rr = _usbmux_request(s2, {"MessageType": "Connect", "DeviceID": device_id,
                                      "PortNumber": socket.htons(sv["Port"]),
                                      "ClientVersionString": "td", "ProgName": "TelefonDetektoru"})
            if rr.get("Number") != 0:
                return 0
            c = ctx.wrap_socket(s2, server_side=False) if sv.get("EnableServiceSSL") else s2
            _ld_send(c, {"Request": "Restart"})
            resp = _ld_recv(c)
            log_at("iphone", f"Restart: {resp!r}")
            return 1 if resp.get("Status") == "Success" else 0
        finally:
            s2.close()
    finally:
        try:
            s.close()
        except Exception:
            pass
        if cert_path:
            try:
                os.unlink(cert_path)
            except Exception:
                pass


def reboot_to(mode: str) -> str:
    """Seçilmiş rejimə salır. mode: normal | download | bootloader | recovery |
    iphone_restart | iphone_exit."""
    if mode == "iphone_restart":
        if iphone_reboot_mode("normal"):
            return "iPhone yenidən başladılır ✓"
        return "iPhone tapılmadı və ya Trust edilməyib (telefonda «Güvən» basın)"
    if mode == "iphone_exit":
        if reboot_recovery_device():
            return "iPhone Recovery-dən çıxarılır ✓ (normal rejimə)"
        if _apple_recovery_present():
            return ("Avtomatik çıxmadı (iTunes/Apple Devices lazımdır). Əl ilə: Power + Home "
                    "(Face ID modellərində Volume Up, Volume Down, sonra Side) 10 san saxlayın")
        return "Recovery rejimində iPhone tapılmadı"
    if mode == "normal":
        # iPhone Trust edilibsə lockdown ilə, qalanı mövcud universal reboot ilə
        if iphone_reboot_mode("normal"):
            return "Yenidən başladılır ✓ (iPhone)"
        return reboot_any_device()
    if mode == "recovery" and iphone_reboot_mode("recovery"):
        return "Recovery rejiminə salınır ✓ (iPhone)"
    if mode == "poweroff":
        if adb_reboot_mode("poweroff"):
            return "Telefon söndürülür ✓ (ADB)"
        if fastboot_reboot_mode("poweroff"):
            return "Telefon söndürülür ✓ (Fastboot, oem poweroff)"
        return "Söndürmək olmadı (ADB və ya Fastboot açıq olmalıdır)"
    ab = adb_reboot_mode(mode)
    if ab:
        names = {"download": "Download", "bootloader": "Fastboot", "recovery": "Recovery", "sideload": "Sideload"}
        return f"{names[mode]} rejiminə salınır ✓"
    if mode in ("bootloader", "recovery") and fastboot_reboot_mode(mode):
        return "Rejimə salınır ✓ (Fastboot)"
    if mode == "download" and samsung_at_force_download():
        return "Download rejiminə salınır ✓ (AT, ADB-siz)"
    return "Rejimə salmaq olmadı (ADB/USB debugging açıq olmalıdır)"


def samsung_at_force_download() -> int:
    """ADB/USB debugging olmadan Samsung-u Download rejiminə salır: telefon
    normal açıq olub kompüterdə Samsung modem COM portu görünürsə (sürücü
    quraşdırılıb), ona "AT+FUS?" əmri göndərilir. Uğurlu portların sayını
    qaytarır."""
    if not serial:
        return 0
    n = 0
    try:
        import serial.tools.list_ports as lp
        ports = [p.device for p in lp.comports()
                 if p.vid == SAMSUNG_VID and p.pid != SAMSUNG_DOWNLOAD_PID
                 and "modem" in (p.description or "").lower()]
        for port in ports:
            try:
                with serial.Serial(port, 115200, timeout=1, write_timeout=2) as ser:
                    _port_acquire(port)
                    ser.write(b"AT+FUS?\r\n")
                    time.sleep(0.3)
                    n += 1
                    log_at(port, "AT+FUS? (Download) göndərildi")
            except Exception as e:
                log_error(f"samsung_at_force_download({port})", e)
            finally:
                _port_release(port)
    except Exception as e:
        log_error("samsung_at_force_download", e)
    return n


def samsung_download_reboot() -> int:
    """Samsung Download (Odin) rejimindəki telefon(lar)ı normal rejimə qaytarır.
    Loke protokolu: ODIN→LOKE handshake → BeginSession (0x64/0x00) →
    EndSession+Reboot (0x67/0x01). Reboot edilən cihaz sayını qaytarır."""
    if not serial:
        return 0
    import struct
    n = 0
    try:
        import serial.tools.list_ports as lp
        ports = [p.device for p in lp.comports()
                 if p.vid == SAMSUNG_VID and p.pid == SAMSUNG_DOWNLOAD_PID]
        for port in ports:
            try:
                with serial.Serial(port, 115200, timeout=1, write_timeout=2) as ser:
                    time.sleep(0.1)
                    ser.reset_input_buffer()
                    ser.write(b"ODIN")
                    time.sleep(0.25)
                    if b"LOKE" not in ser.read(64):
                        continue
                    ser.write(struct.pack("<II", 0x64, 0x00) + b"\x00" * (1024 - 8))  # BeginSession
                    time.sleep(0.2)
                    try:
                        ser.read(1024)
                    except Exception:
                        pass
                    ser.write(struct.pack("<II", 0x67, 0x01) + b"\x00" * (1024 - 8))  # EndSession+Reboot
                    # Reboot əmri göndərildi — UĞUR say (telefon reboot olanda port
                    # ölür və sonrakı read "Access denied" verir, bu normaldır).
                    n += 1
                    log_at(port, "DOWNLOAD REBOOT göndərildi")
            except Exception as e:
                log_error(f"samsung_download_reboot({port})", e)
    except Exception as e:
        log_error("samsung_download_reboot", e)
    return n


_USB_SPEED_NAMES = {0: "USB 1.0 (Low)", 1: "USB 1.1 (Full)", 2: "USB 2.0 (High)", 3: "USB 3.0+ (Super)"}


def usb_speed_for_serial(serial: str):
    """Windows-un hub IOCTL-i ilə verilən ADB seriyasına uyğun USB portunun
    danışıq sürətini oxuyur (2.0/3.0 və s.). Tapılmasa None."""
    if not serial:
        return None
    try:
        from ctypes import wintypes
        cfgmgr32 = ctypes.windll.cfgmgr32
        setupapi = ctypes.windll.setupapi
        kernel32 = ctypes.windll.kernel32

        class DEVPROPKEY(ctypes.Structure):
            _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", wintypes.ULONG)]

        import uuid as _uuid
        g = _uuid.UUID("a45c254e-df1c-4efd-8020-67d146a850e0")
        DEVPKEY_Device_Address = DEVPROPKEY()
        DEVPKEY_Device_Address.fmtid = (ctypes.c_byte * 16)(*g.bytes_le)
        DEVPKEY_Device_Address.pid = 30

        # Serialla bitən qoşulu USB devnode-unu tap (brend/VID-dən asılı olmadan)
        length = wintypes.ULONG(0)
        if cfgmgr32.CM_Get_Device_ID_List_SizeW(ctypes.byref(length), "USB",
                                                 0x00000101) != 0:
            return None
        buf = ctypes.create_unicode_buffer(length.value)
        if cfgmgr32.CM_Get_Device_ID_ListW("USB", buf, length, 0x00000101) != 0:
            return None
        dev_id = None
        pos = 0
        raw = buf[:]
        for part in raw.split("\x00"):
            if part and part.upper().endswith("\\" + serial.upper()):
                dev_id = part
                break
        if not dev_id:
            return None
        devinst = wintypes.ULONG(0)
        if cfgmgr32.CM_Locate_DevNodeW(ctypes.byref(devinst), dev_id, 0) != 0:
            return None
        propbuf = ctypes.create_string_buffer(8)
        propsize = wintypes.ULONG(8)
        proptype = wintypes.ULONG(0)
        if cfgmgr32.CM_Get_DevNode_PropertyW(devinst, ctypes.byref(DEVPKEY_Device_Address),
                                              ctypes.byref(proptype), propbuf,
                                              ctypes.byref(propsize), 0) != 0:
            return None
        port = ctypes.cast(propbuf, ctypes.POINTER(wintypes.ULONG)).contents.value
        parent = wintypes.ULONG(0)
        if cfgmgr32.CM_Get_Parent(ctypes.byref(parent), devinst, 0) != 0:
            return None

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_byte * 8)]

        hg = _uuid.UUID("f18a0e88-c30c-11d0-8815-00a0c906bed8")
        f = hg.fields
        guid = GUID(f[0], f[1], f[2], (ctypes.c_byte * 8)(*hg.bytes[8:]))

        class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                        ("Flags", wintypes.DWORD), ("Reserved", ctypes.POINTER(wintypes.ULONG))]

        class SP_DEVINFO_DATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                        ("DevInst", wintypes.DWORD), ("Reserved", ctypes.POINTER(wintypes.ULONG))]

        hinfo = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, 0x12)
        if hinfo in (0, -1):
            return None
        hub_path = None
        try:
            idx = 0
            while True:
                ifdata = SP_DEVICE_INTERFACE_DATA()
                ifdata.cbSize = ctypes.sizeof(ifdata)
                if not setupapi.SetupDiEnumDeviceInterfaces(hinfo, None, ctypes.byref(guid),
                                                             idx, ctypes.byref(ifdata)):
                    break
                idx += 1
                devdata = SP_DEVINFO_DATA()
                devdata.cbSize = ctypes.sizeof(devdata)
                needed = wintypes.DWORD(0)
                setupapi.SetupDiGetDeviceInterfaceDetailW(hinfo, ctypes.byref(ifdata), None, 0,
                                                           ctypes.byref(needed), ctypes.byref(devdata))
                detbuf = ctypes.create_string_buffer(needed.value)
                ctypes.cast(detbuf, ctypes.POINTER(wintypes.DWORD))[0] = 8
                if not setupapi.SetupDiGetDeviceInterfaceDetailW(hinfo, ctypes.byref(ifdata), detbuf,
                                                                 needed, ctypes.byref(needed),
                                                                 ctypes.byref(devdata)):
                    continue
                if devdata.DevInst == parent.value:
                    hub_path = ctypes.wstring_at(ctypes.addressof(detbuf) + 4)
                    break
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(hinfo)
        if not hub_path:
            return None

        class USB_NODE_CONNECTION_INFORMATION_EX(ctypes.Structure):
            _fields_ = [("ConnectionIndex", wintypes.ULONG),
                        ("DeviceDescriptor", ctypes.c_byte * 18),
                        ("CurrentConfigurationValue", ctypes.c_ubyte),
                        ("Speed", ctypes.c_ubyte),
                        ("DeviceIsHub", ctypes.c_ubyte),
                        ("DeviceAddress", wintypes.USHORT),
                        ("NumberOfOpenPipes", wintypes.ULONG),
                        ("ConnectionStatus", wintypes.ULONG)]

        h = kernel32.CreateFileW(hub_path, 0x40000000, 3, None, 3, 0, None)
        if h in (0, -1):
            return None
        try:
            info = USB_NODE_CONNECTION_INFORMATION_EX()
            info.ConnectionIndex = port
            outsize = ctypes.sizeof(info) + 64
            outbuf = ctypes.create_string_buffer(outsize)
            ctypes.memmove(outbuf, ctypes.byref(info), ctypes.sizeof(info))
            bret = wintypes.DWORD(0)
            ok = kernel32.DeviceIoControl(h, 0x220448, outbuf, outsize, outbuf, outsize,
                                          ctypes.byref(bret), None)
            if not ok:
                return None
            ctypes.memmove(ctypes.byref(info), outbuf, ctypes.sizeof(info))
            return _USB_SPEED_NAMES.get(info.Speed)
        finally:
            kernel32.CloseHandle(h)
    except Exception as e:
        log_error("usb_speed_for_serial", e)
        return None


def _usb_ids_present() -> str:
    """Hazırda qoşulu bütün USB cihaz ID-lərini (VID/PID) TEZ qaytarır —
    subprocess yox, cfgmgr32 ilə ~50ms. Tapılmasa boş sətir."""
    try:
        cm = ctypes.windll.cfgmgr32
        FLAGS = 0x00000101   # CM_GETIDLIST_FILTER_ENUMERATOR | CM_GETIDLIST_FILTER_PRESENT
        length = ctypes.c_ulong(0)
        if cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(length),
                                          ctypes.c_wchar_p("USB"), FLAGS) != 0:
            return ""
        buf = ctypes.create_unicode_buffer(length.value)
        if cm.CM_Get_Device_ID_ListW(ctypes.c_wchar_p("USB"), buf, length, FLAGS) != 0:
            return ""
        return buf[:].lower()
    except Exception:
        return ""


def _apple_recovery_present() -> bool:
    """Apple Recovery (PID 1281) / DFU (1227) / Restore USB cihazı qoşulubmu —
    sürətli yoxlama (yavaş iPhone callback gözləməsindən qaçmaq üçün)."""
    ids = _usb_ids_present()
    if "vid_05ac" not in ids:
        return False
    return any(p in ids for p in (
        "pid_1281", "pid_1227", "pid_1222", "pid_1223", "pid_1224",
        "pid_1225", "pid_1226", "pid_1338", "pid_1339", "pid_1340"))


# Telefon/Android/flash cihazlarının USB VID-ləri — fastboot/adb kimi subprocess
# yalnız bunlardan biri qoşulanda işə salınsın (telefon yoxkən CPU yeməsin).
_ANY_PHONE_VIDS = {
    "04e8", "05ac", "12d1", "339b", "22d9", "2717", "2a70", "2d95", "22b8",
    "2e04", "18d1", "05c6", "0e8d", "1782", "1004", "0bb4", "0fce", "19d2",
    "2d47", "1bbb", "2207", "1f3a", "0409", "2916", "17ef",
    "0b05", "2a45", "04dd", "0fca", "0482",   # Asus, Meizu, Sharp, BlackBerry, Kyocera
}

# Cihaz siyahısının "barmaq izi" — dəyişəndə (taxılma/çıxarılma) watcher-lər
# dərhal və bir müddət sıx yoxlayır, dəyişməyəndə bahalı WMI/subprocess etmir.
# Beləliklə istənilən VID-li telefon tanınır, amma boş vaxtda CPU yeyilmir.
_DEV_SIG = {"sig": None, "changed": 0.0}
_DEV_SIG_LOCK = threading.Lock()


def _present_device_ids() -> str:
    """Bütün mövcud cihazların ID siyahısı (USB, WPD/MTP, COM və s.), ~2 ms."""
    try:
        cm = ctypes.windll.cfgmgr32
        n = ctypes.c_ulong(0)
        if cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(n), None, 0x100) != 0:
            return ""
        buf = ctypes.create_unicode_buffer(n.value)
        if cm.CM_Get_Device_ID_ListW(None, buf, n, 0x100) != 0:
            return ""
        return buf[:]
    except Exception:
        return ""


def devices_changed_within(seconds: float) -> bool:
    """Cihaz siyahısı son `seconds` saniyədə dəyişibmi? İlk çağırış — dəyişmiş
    sayılır. Yoxlama alınmasa (boş) ehtiyatlı olub True qaytarır."""
    now = time.time()
    with _DEV_SIG_LOCK:
        # 4 izləyici ayrı-ayrı soruşur — son 0.5 s-dəki nəticə ortaq işlənir
        # (siyahını saniyədə ~3 dəfə yox, ən çox 2 dəfə oxuyuruq)
        if now - _DEV_SIG.get("read", 0.0) < 0.5 and _DEV_SIG["sig"]:
            return now - _DEV_SIG["changed"] < seconds
    sig = _present_device_ids()
    if not sig:
        return True
    with _DEV_SIG_LOCK:
        _DEV_SIG["read"] = now
        if sig != _DEV_SIG["sig"]:
            _DEV_SIG["sig"] = sig
            _DEV_SIG["changed"] = now
        return now - _DEV_SIG["changed"] < seconds


def poll_due(last_poll: float, every: float = 10.0) -> bool:
    """Bahalı yoxlama (fastboot/adb spawn, WPD açma) indi lazımdırmı?
    Tanış telefon VID-i qoşuludur, cihaz siyahısı son 20 s-də dəyişib, ya da
    son yoxlamadan `every` s keçib (siyahıda olmayan markalar da tapılsın)."""
    return (_any_phone_usb() or devices_changed_within(20)
            or time.time() - last_poll > every)


def usb_hot(seconds: float = 12.0) -> bool:
    """USB siyahisi son `seconds` saniyede deyisibmi (telefon tezece taxilib)?
    Beledirse butun izleyiciler suretli dovruye kechir, sonra CPU-ya qenaet
    rejimine qayidir."""
    return devices_changed_within(seconds)


def _any_phone_usb() -> bool:
    """Hər hansı telefon/Android/flash USB cihazı qoşulubmu (tez, ~2 ms).
    Yoxdursa fastboot/adb kimi bahalı subprocess-ləri işə salmağa ehtiyac yoxdur.
    Yoxlama alınmasa (boş) — ehtiyatlı olub True qaytarır."""
    ids = _usb_ids_present()
    if not ids:
        return True
    return any(("vid_" + v) in ids for v in _ANY_PHONE_VIDS)


def reboot_any_device() -> str:
    """Nə qoşulubsa onu normal rejimə qaytarır — MODELDƏN ASILI OLMAYARAQ:
    iPhone Recovery, Android Fastboot (Xiaomi və s.), Samsung Download, ADB."""
    # iPhone Recovery/DFU-nu ƏVVƏL tez USB yoxlaması ilə tut: varsa DƏRHAL reboot
    # et. Belə olmasa, yavaş adb/fastboot subprocess-ləri iPhone-dan əvvəl işləyib
    # reboot-u ləngidirdi. Apple yoxdursa bu yoxlama ~50ms-dir — Android/Samsung-a
    # təsir etmir.
    if _apple_recovery_present() and reboot_recovery_device():
        return "Reboot edildi ✓  (iPhone Recovery)"
    # ARDICIL: ilk uğurlu rejim reboot edilib DƏRHAL qayıdır — yalnız qoşulu
    # cihazı reboot edir, başqa rejimdəki telefona TOXUNMUR. (Əvvəl paralel idi,
    # çünki fastboot ilişirdi; indi fastboot düzəlib, ona görə ardıcıl həm sürətli,
    # həm də təhlükəsizdir — çoxlu cihaz birdən reboot olmur.)
    sd = samsung_download_reboot()          # yalnız download-rejim portu (PID 685D)
    if sd:
        return f"Reboot edildi ✓  (Samsung Download: {sd})"
    fb = fastboot_reboot()                  # cihaz yoxdursa dərhal 0 qaytarır
    if fb:
        return f"Reboot edildi ✓  (Fastboot: {fb})"
    ab = adb_reboot()
    if ab:
        return f"Reboot edildi ✓  (ADB: {ab})"
    # Ehtiyat: sürətli yoxlama iPhone-u əldən versə, qısa gözləmə ilə yenə yoxla
    if reboot_recovery_device(timeout=1.5):
        return "Reboot edildi ✓  (iPhone Recovery)"
    return "Reboot üçün cihaz tapılmadı (Recovery/Fastboot/Download/ADB)"


# iPad ProductType → bazar adı (IPHONE_NAMES yalnız iPhone-ları saxlayır)
IPAD_NAMES = {
    "iPad4,1": "iPad Air", "iPad4,2": "iPad Air", "iPad4,3": "iPad Air",
    "iPad4,7": "iPad mini 3", "iPad4,8": "iPad mini 3", "iPad4,9": "iPad mini 3",
    "iPad5,1": "iPad mini 4", "iPad5,2": "iPad mini 4",
    "iPad5,3": "iPad Air 2", "iPad5,4": "iPad Air 2",
    "iPad6,3": "iPad Pro 9.7", "iPad6,4": "iPad Pro 9.7",
    "iPad6,7": "iPad Pro 12.9", "iPad6,8": "iPad Pro 12.9",
    "iPad6,11": "iPad (5th)", "iPad6,12": "iPad (5th)",
    "iPad7,1": "iPad Pro 12.9 (2nd)", "iPad7,2": "iPad Pro 12.9 (2nd)",
    "iPad7,3": "iPad Pro 10.5", "iPad7,4": "iPad Pro 10.5",
    "iPad7,5": "iPad (6th)", "iPad7,6": "iPad (6th)",
    "iPad7,11": "iPad (7th)", "iPad7,12": "iPad (7th)",
    "iPad8,1": "iPad Pro 11", "iPad8,2": "iPad Pro 11", "iPad8,3": "iPad Pro 11", "iPad8,4": "iPad Pro 11",
    "iPad8,5": "iPad Pro 12.9 (3rd)", "iPad8,6": "iPad Pro 12.9 (3rd)", "iPad8,7": "iPad Pro 12.9 (3rd)", "iPad8,8": "iPad Pro 12.9 (3rd)",
    "iPad8,9": "iPad Pro 11 (2nd)", "iPad8,10": "iPad Pro 11 (2nd)",
    "iPad8,11": "iPad Pro 12.9 (4th)", "iPad8,12": "iPad Pro 12.9 (4th)",
    "iPad11,1": "iPad mini (5th)", "iPad11,2": "iPad mini (5th)",
    "iPad11,3": "iPad Air (3rd)", "iPad11,4": "iPad Air (3rd)",
    "iPad11,6": "iPad (8th)", "iPad11,7": "iPad (8th)",
    "iPad12,1": "iPad (9th)", "iPad12,2": "iPad (9th)",
    "iPad13,1": "iPad Air (4th)", "iPad13,2": "iPad Air (4th)",
    "iPad13,4": "iPad Pro 11 (3rd)", "iPad13,5": "iPad Pro 11 (3rd)", "iPad13,6": "iPad Pro 11 (3rd)", "iPad13,7": "iPad Pro 11 (3rd)",
    "iPad13,8": "iPad Pro 12.9 (5th)", "iPad13,9": "iPad Pro 12.9 (5th)", "iPad13,10": "iPad Pro 12.9 (5th)", "iPad13,11": "iPad Pro 12.9 (5th)",
    "iPad13,16": "iPad Air (5th)", "iPad13,17": "iPad Air (5th)",
    "iPad13,18": "iPad (10th)", "iPad13,19": "iPad (10th)",
    "iPad14,1": "iPad mini (6th)", "iPad14,2": "iPad mini (6th)",
    "iPad14,3": "iPad Pro 11 (4th)", "iPad14,4": "iPad Pro 11 (4th)",
    "iPad14,5": "iPad Pro 12.9 (6th)", "iPad14,6": "iPad Pro 12.9 (6th)",
    "iPad14,8": "iPad Air 11 (M2)", "iPad14,9": "iPad Air 11 (M2)",
    "iPad14,10": "iPad Air 13 (M2)", "iPad14,11": "iPad Air 13 (M2)",
    "iPad16,3": "iPad Pro 11 (M4)", "iPad16,4": "iPad Pro 11 (M4)",
    "iPad16,5": "iPad Pro 13 (M4)", "iPad16,6": "iPad Pro 13 (M4)",
}

# ProductType → çip (SoC). iPhone/iPad cihazında çip birbaşa gəlmir.
APPLE_CHIP = {
    # iPhone
    "iPhone8,1": "A9", "iPhone8,2": "A9", "iPhone8,4": "A9",
    "iPhone9,1": "A10 Fusion", "iPhone9,2": "A10 Fusion", "iPhone9,3": "A10 Fusion", "iPhone9,4": "A10 Fusion",
    "iPhone10,1": "A11 Bionic", "iPhone10,2": "A11 Bionic", "iPhone10,3": "A11 Bionic",
    "iPhone10,4": "A11 Bionic", "iPhone10,5": "A11 Bionic", "iPhone10,6": "A11 Bionic",
    "iPhone11,2": "A12 Bionic", "iPhone11,4": "A12 Bionic", "iPhone11,6": "A12 Bionic", "iPhone11,8": "A12 Bionic",
    "iPhone12,1": "A13 Bionic", "iPhone12,3": "A13 Bionic", "iPhone12,5": "A13 Bionic", "iPhone12,8": "A13 Bionic",
    "iPhone13,1": "A14 Bionic", "iPhone13,2": "A14 Bionic", "iPhone13,3": "A14 Bionic", "iPhone13,4": "A14 Bionic",
    "iPhone14,2": "A15 Bionic", "iPhone14,3": "A15 Bionic", "iPhone14,4": "A15 Bionic", "iPhone14,5": "A15 Bionic",
    "iPhone14,6": "A15 Bionic", "iPhone14,7": "A15 Bionic", "iPhone14,8": "A15 Bionic",
    "iPhone15,2": "A16 Bionic", "iPhone15,3": "A16 Bionic", "iPhone15,4": "A16 Bionic", "iPhone15,5": "A16 Bionic",
    "iPhone16,1": "A17 Pro", "iPhone16,2": "A17 Pro",
    "iPhone17,1": "A18 Pro", "iPhone17,2": "A18 Pro", "iPhone17,3": "A18", "iPhone17,4": "A18", "iPhone17,5": "A18",
    # iPad
    "iPad4,1": "A7", "iPad4,2": "A7", "iPad4,3": "A7",
    "iPad4,7": "A7", "iPad4,8": "A7", "iPad4,9": "A7",
    "iPad5,1": "A8", "iPad5,2": "A8", "iPad5,3": "A8X", "iPad5,4": "A8X",
    "iPad6,3": "A9X", "iPad6,4": "A9X", "iPad6,7": "A9X", "iPad6,8": "A9X",
    "iPad6,11": "A9", "iPad6,12": "A9",
    "iPad7,1": "A10X Fusion", "iPad7,2": "A10X Fusion", "iPad7,3": "A10X Fusion", "iPad7,4": "A10X Fusion",
    "iPad7,5": "A10 Fusion", "iPad7,6": "A10 Fusion", "iPad7,11": "A10 Fusion", "iPad7,12": "A10 Fusion",
    "iPad8,1": "A12X Bionic", "iPad8,2": "A12X Bionic", "iPad8,3": "A12X Bionic", "iPad8,4": "A12X Bionic",
    "iPad8,5": "A12X Bionic", "iPad8,6": "A12X Bionic", "iPad8,7": "A12X Bionic", "iPad8,8": "A12X Bionic",
    "iPad8,9": "A12Z Bionic", "iPad8,10": "A12Z Bionic", "iPad8,11": "A12Z Bionic", "iPad8,12": "A12Z Bionic",
    "iPad11,1": "A12 Bionic", "iPad11,2": "A12 Bionic", "iPad11,3": "A12 Bionic", "iPad11,4": "A12 Bionic",
    "iPad11,6": "A12 Bionic", "iPad11,7": "A12 Bionic",
    "iPad12,1": "A13 Bionic", "iPad12,2": "A13 Bionic",
    "iPad13,1": "A14 Bionic", "iPad13,2": "A14 Bionic",
    "iPad13,4": "M1", "iPad13,5": "M1", "iPad13,6": "M1", "iPad13,7": "M1",
    "iPad13,8": "M1", "iPad13,9": "M1", "iPad13,10": "M1", "iPad13,11": "M1",
    "iPad13,16": "M1", "iPad13,17": "M1",
    "iPad13,18": "A14 Bionic", "iPad13,19": "A14 Bionic",
    "iPad14,1": "A15 Bionic", "iPad14,2": "A15 Bionic",
    "iPad14,3": "M2", "iPad14,4": "M2", "iPad14,5": "M2", "iPad14,6": "M2",
    "iPad14,8": "M2", "iPad14,9": "M2", "iPad14,10": "M2", "iPad14,11": "M2",
    "iPad16,3": "M4", "iPad16,4": "M4", "iPad16,5": "M4", "iPad16,6": "M4",
}


def iphone_block_info(v: dict) -> dict:
    """lockdownd dəyərləri → ümumi blokun sahələri."""
    ptype = v.get("ProductType") or ""
    name, chip = apple_name_chip(ptype)   # daxili cədvəl + yenilənən ipsw bazası
    ecid = v.get("UniqueChipID")
    return {
        "model": f"{name} ({ptype})" if name else (ptype or "iPhone"),
        "ptype": ptype,
        "cpu": chip,
        "os_label": "iOS",
        "os": v.get("HumanReadableProductVersionString") or v.get("ProductVersion"),
        "build": v.get("BuildVersion"),
        "baseband": v.get("BasebandVersion"),
        "ecid": f"{ecid:X}" if isinstance(ecid, int) else None,
        "mode": "Normal",
        "region": (f"{v.get('ModelNumber', '')}{v.get('RegionInfo', '')}" or None),
    }


# ---------------------------------------------------------------------
# ƏLAVƏ İMKANLAR: batareya, yaddaş, root, MAC/SIM, sensor, casus proqram,
# patch yaşı, Apple SN tarixi. Hamısı yalnız OXUMADIR (telefona heç nə yazılmır).
# ---------------------------------------------------------------------
import datetime as _dt

# Casus (stalkerware) proqram adlarında rast gəlinən açar sözlər — TƏXMİNİ yoxlamadır,
# nəticə "şübhəli"dir, qəti hökm deyil.
SPY_KEYWORDS = ("mspy", "flexispy", "thetruthspy", "hoverwatch", "xnspy", "spyzie", "spyic",
                "eyezy", "cocospy", "phonesheriff", "stalkerware", "spyphone", "mobilespy",
                "spyera", "spy.", ".spy", "spyapp")

_BATT_HEALTH = {"1": "naməlum", "2": "yaxşı", "3": "həddən artıq isti ⚠", "4": "ölü ⚠",
                "5": "həddən artıq gərginlik ⚠", "6": "xəta ⚠", "7": "soyuq"}


def patch_with_age(patch):
    """'2024-05-01' → patch 12 aydan köhnədirsə xəbərdarlıq əlavə edir."""
    if not patch or not isinstance(patch, str):
        return patch
    try:
        txt = patch.strip()
        d = _dt.date.fromisoformat(txt if len(txt) == 10 else txt[:7] + "-01")
    except Exception:
        return patch
    t = _dt.date.today()
    months = (t.year - d.year) * 12 + (t.month - d.month)
    return f"{patch} · ⏲️ ({months} ay)" if months >= 12 else f"{patch} ✔"


def _split_sections(text: str) -> dict:
    parts = re.split(r"^@@(\w+)[ \t]*\r?$", text or "", flags=re.M)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def _parcel_imei(text):
    """'service call iphonesubinfo' Parcel cavabından 15 rəqəmli IMEI çıxarır."""
    digits = "".join(re.findall(r"'([^']*)'", text or "")).replace(".", "")
    m = re.search(r"\d{15}", digits)
    return m.group(0) if m else None


def _sim_line(state, oper):
    """'LOADED,LOADED' + 'BAKCELL,Nar' -> 'Bakcell · Nar' (təkrarsız, texniki sözsüz)."""
    sts = [x.strip().upper() for x in (state or "").split(",") if x.strip()]
    ops = []
    for x in (oper or "").split(","):
        x = x.strip()
        if x and x.lower() not in ("unknown", "null", "none") and x.lower() not in [o.lower() for o in ops]:
            ops.append(x.title() if x.isupper() else x)
    odd = [x for x in dict.fromkeys(sts) if x not in ("LOADED", "ABSENT")]
    parts = list(ops) + (["/".join(odd)] if odd else [])
    if parts:
        return " · ".join(parts)
    if sts and all(x == "ABSENT" for x in sts):
        return "SIM yoxdur"
    return "SIM var" if sts else None


def _health_glyph(pct) -> str:
    """Batareya sağlamlıq faizinə görə rəng işarəsi: ≥80 yaşıl, 50-79 sarı, <50 qırmızı."""
    try:
        p = int(pct)
    except (TypeError, ValueError):
        return ""
    if p >= 80:
        return " ✔"
    if p >= 50:
        return " ⚠"
    return " ✘"


def _luhn_ok(num: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(num)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def adb_extras(serial, props):
    """ADB ilə tək shell çağırışında batareya, yaddaş, root, MAC, SIM, sensor, casus
    proqram yoxlaması. Heç nə tapılmasa sahə boş qalır (göstərilmir)."""
    _adb_server_ensure()
    cmd = ("echo @@BAT; dumpsys battery 2>/dev/null; "
            "echo @@CYC; cat /sys/class/power_supply/battery/cycle_count 2>/dev/null; "
            "echo @@FULL; cat /sys/class/power_supply/battery/charge_full 2>/dev/null; "
            "echo @@DES; cat /sys/class/power_supply/battery/charge_full_design 2>/dev/null; "
            "echo @@CUR; cat /sys/class/power_supply/battery/current_now 2>/dev/null; "
            "echo @@DF; df /data 2>/dev/null; "
            "echo @@SU; ls /system/xbin/su /system/bin/su /sbin/su /su/bin/su /data/adb/magisk 2>/dev/null; "
            "echo @@WIFI; cat /sys/class/net/wlan0/address 2>/dev/null; "
            "echo @@BT; settings get secure bluetooth_address 2>/dev/null; "
            "echo @@UP; cat /proc/uptime 2>/dev/null; "
            "echo @@MEM; grep MemTotal /proc/meminfo 2>/dev/null; "
            "echo @@FEAT; pm list features 2>/dev/null; "
            "echo @@SENS; dumpsys sensorservice 2>/dev/null | grep -E '^0x[0-9a-fA-F]+\\)' | head -80; "
            "echo @@IB; service call iphonesubinfo 4 i32 0 s16 com.android.shell 2>/dev/null; "
            "echo @@IC; service call iphonesubinfo 4 i32 1 s16 com.android.shell 2>/dev/null; "
            "echo @@IE; service call iphonesubinfo 3 i32 0 s16 com.android.shell 2>/dev/null; "
            "echo @@IF; service call iphonesubinfo 3 i32 1 s16 com.android.shell 2>/dev/null; "
            "echo @@IA; service call iphonesubinfo 1 s16 com.android.shell 2>/dev/null; "
            "echo @@ID; service call iphonesubinfo 1 2>/dev/null; "
            "echo @@IH; service call iphonesubinfo 7 i32 0 s16 com.android.shell 2>/dev/null; "
            "echo @@II; service call iphonesubinfo 7 i32 1 s16 com.android.shell 2>/dev/null; "
            "echo @@IJ; service call iphonesubinfo 8 i32 0 s16 com.android.shell 2>/dev/null; "
            "echo @@IK; service call iphonesubinfo 8 i32 1 s16 com.android.shell 2>/dev/null; "
            "echo @@TCH; getevent -p 2>/dev/null | grep -E 'name:' | head -20; "
            "echo @@WST; dumpsys wifi 2>/dev/null | grep -m1 -E 'Wi-Fi is (enabled|disabled)'; "
            "echo @@BTS; settings get global bluetooth_on 2>/dev/null; "
            "echo @@VB; getprop ro.boot.verifiedbootstate; "
            "echo @@FRP; getprop ro.frp.pst 2>/dev/null; getprop ro.frp.status 2>/dev/null; settings get secure device_provisioned 2>/dev/null; dumpsys account 2>/dev/null | head -15; "
            "echo @@PKG; pm list packages 2>/dev/null")
    try:
        out = subprocess.run([ADB_EXE, "-s", serial, "shell", cmd], capture_output=True,
                             timeout=15, encoding="utf-8", errors="ignore",
                             creationflags=_no_window()).stdout
    except Exception as e:
        log_error("adb_extras", e)
        return {}
    sec = _split_sections(out)
    r = {}
    props = props or {}

    # --- batareya + canlı şarj ---
    kv = {}
    for k, v in re.findall(r"^\s*([A-Za-z ]+):\s*(.+)$", sec.get("BAT", ""), re.M):
        kv.setdefault(k.strip().lower(), v.strip())     # ilk dəyər (sonrakı bölmələr üstündən yazmasın)
    bits = []
    if kv.get("level", "").isdigit():
        lvl_pct = int(kv["level"])
        if kv.get("scale", "").isdigit() and int(kv["scale"]) not in (0, 100):
            lvl_pct = round(lvl_pct * 100 / int(kv["scale"]))
        bits.append(f"{lvl_pct}%")
    if kv.get("temperature", "").lstrip("-").isdigit():
        t_c = int(kv["temperature"]) / 10
        bits.append(f"{t_c:.1f} °C" + (" ⚠ isti" if t_c >= 45 else ""))
    full, des = sec.get("FULL", ""), sec.get("DES", "")
    if full.isdigit() and des.isdigit() and 0 < int(full) < int(des):   # full==design: nominal dəyər, sağlamlıq deyil
        _hp = min(100, round(int(full) * 100 / int(des)))
        bits.append(f"sağlamlıq {_hp}%{_health_glyph(_hp)}")
    if sec.get("CYC", "").isdigit() and 0 < int(sec["CYC"]) <= 3000:    # daha böyük say etibarsızdır
        bits.append(f"{sec['CYC']} dövr")
    if kv.get("health") in _BATT_HEALTH and kv["health"] != "2":
        bits.append(_BATT_HEALTH[kv["health"]])
    if bits:
        r["battery"] = " · ".join(bits)
    chg = []
    if kv.get("voltage", "").isdigit():
        chg.append(f"{int(kv['voltage']) / 1000:.2f} V")
    cur = sec.get("CUR", "").lstrip("-")
    if cur.isdigit():
        ma = int(cur) / 1000 if int(cur) > 10000 else int(cur)   # µA və ya mA
        sign = "-" if sec.get("CUR", "").startswith("-") else "+"
        chg.append(f"{sign}{ma:.0f} mA")
    if chg:
        r["charge"] = ", ".join(chg)
    # USB ipucu: ADB işləyir (data xətti var), amma şarj zəifdir — ehtimaldır, qəti deyil
    lvl = int(kv["level"]) if kv.get("level", "").isdigit() else 100
    if kv.get("usb powered") == "true" and cur.isdigit() and lvl < 90 and not sec.get("CUR", "").startswith("-"):
        if ma < 150:
            r["usb_hint"] = f"şarj çox zəifdir ({ma:.0f} mA) — kabel/konnektor, VBUS və ya GND kontaktı şübhəli"

    # --- yaddaş ---
    for line in sec.get("DF", "").splitlines():
        nums = re.findall(r"\b(\d{6,})\b", line)
        if len(nums) >= 3:
            total_gb = int(nums[0]) / 1024 / 1024
            avail_gb = int(nums[2]) / 1024 / 1024
            nominal = next((n for n in (8, 16, 32, 64, 128, 256, 512, 1024, 2048) if n >= total_gb), None)
            r["storage"] = (f"{nominal} GB💾 ({total_gb:.0f}/{avail_gb:.0f} GB)"
                            if nominal else f"{total_gb:.0f} GB💾")
            dev = ((props.get("ro.boot.bootdevice") or "") + (props.get("ro.boot.storage_type") or "")).lower()
            kind = "UFS" if "ufs" in dev else ("eMMC" if ("mmc" in dev or "sdhci" in dev) else "")
            if kind:
                r["storage"] += f" · {kind}"
            break

    # --- toxunma paneli, Wi-Fi/BT, verified boot ---
    for nm in re.findall(r'name:\s+"([^"]+)"', sec.get("TCH", "")):
        if re.search(r"touch|_ts|ts$|tp|goodix|fts|synaptics|focaltech|himax|novatek|gt9", nm, re.I):
            r["touch"] = nm
            break
    ws = re.search(r"Wi-Fi is (enabled|disabled)", sec.get("WST", ""))
    bs = sec.get("BTS", "").strip()
    if ws or bs in ("0", "1"):
        r["radios"] = ", ".join(x for x in (
            f"Wi-Fi {'🟢' if ws.group(1) == 'enabled' else '🔴'}" if ws else "",
            f"Bluetooth {'🟢' if bs == '1' else '🔴'}" if bs in ("0", "1") else "") if x)
    vb = sec.get("VB", "").strip().lower()
    if vb in ("green", "yellow", "orange", "red"):
        r["vboot"] = {"green": "green (🟢,💯)", "yellow": "yellow (🟡)",
                      "orange": "orange (🔴,💢)", "red": "red (🔴,💢)"}[vb]

    # --- işləmə müddəti, RAM ---
    up = sec.get("UP", "").split()
    if up and re.fullmatch(r"\d+(\.\d+)?", up[0]):
        secs = int(float(up[0]))
        d, h = secs // 86400, secs % 86400 // 3600
        r["uptime"] = "🕜" + (f"{d} gün {h} saat" if d else f"{h} saat {secs % 3600 // 60} dəq")
    spd = usb_speed_for_serial(serial)
    if spd:
        r["usb_speed"] = spd

    m = re.search(r"MemTotal:\s+(\d+)", sec.get("MEM", ""))
    if m:
        ram_gb = int(m.group(1)) / 1024 / 1024
        nom = next((n for n in (1, 2, 3, 4, 6, 8, 12, 16, 24) if n >= ram_gb), None)
        r["ram"] = f"{nom} GB" if nom else f"{ram_gb:.1f} GB"

    # --- root / bootloader ---
    su = [l for l in sec.get("SU", "").splitlines() if l.startswith("/") and "No such" not in l]
    if su:
        r["root"] = "VAR ⚠"
    elif props.get("ro.debuggable") == "1":
        r["root"] = "Yoxdur"
        log_note(r.get("model") or "ADB", "root: debuggable build ⚠ (root yoxdur, build açıqdır)")
    else:
        r["root"] = "Yoxdur"
    locked = props.get("ro.boot.flash.locked")
    vb = (props.get("ro.boot.verifiedbootstate") or "").lower()
    if locked == "0" or vb == "orange":
        r["bootloader"] = "AÇIQ (🔓) ⚠"
    elif locked == "1" or vb == "green":
        r["bootloader"] = "Bağlı (🔒)"

    # --- FRP (Factory Reset Protection) ---
    frp_txt = sec.get("FRP", "").strip().lower()
    frp_status = None
    if frp_txt:
        # ro.frp.pst / ro.frp.status: 0/1, on/off, true/false
        if re.search(r"\b(1|on|true|enabled)\b", frp_txt):
            frp_status = "ON (🔒)"
        elif re.search(r"\b(0|off|false|disabled)\b", frp_txt):
            frp_status = "OFF (🔓)"
        else:
            # device_provisioned: 1 = provisioned (FRP active), 0 = not
            m = re.search(r"device_provisioned[=:]\s*(\d)", frp_txt)
            if m:
                frp_status = "ON (🔒)" if m.group(1) == "1" else "OFF (🔓)"
            elif "account" in frp_txt and "required" in frp_txt:
                frp_status = "ON (🔒)"
    # Fallback: check props from getprop (ro.frp.pst, ro.frp.status)
    if not frp_status:
        for pkey in ("ro.frp.pst", "ro.frp.status", "ro.frp"):
            pv = (props.get(pkey) or "").strip().lower()
            if pv:
                if pv in ("1", "on", "true", "enabled", "yes"):
                    frp_status = "ON (🔒)"
                    break
                elif pv in ("0", "off", "false", "disabled", "no"):
                    frp_status = "OFF (🔓)"
                    break
    if frp_status:
        r["frp"] = frp_status

    # --- MAC, IMEI 2, SIM ---
    mac = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
    if mac.match(sec.get("WIFI", "")):
        r["wifi_mac"] = sec["WIFI"].upper()
    if mac.match(sec.get("BT", "")):
        r["bt_mac"] = sec["BT"].upper()
    imeis = []
    for key in ("ril.imei", "persist.radio.imei", "persist.radio.imei1", "ro.ril.oem.imei",
                "ro.ril.oem.imei1", "ril.imei1", "persist.radio.imei2", "ro.ril.oem.imei2", "ril.imei2",
                "persist.sys.imei", "persist.sys.imei1", "persist.sys.imei2", "ro.serialno",
                "ro.boot.serialno", "gsm.imei", "gsm.imei1", "gsm.imei2"):
        v = props.get(key)
        if v and re.fullmatch(r"\d{15}", v) and v not in imeis:
            imeis.append(v)
    for key in ("IB", "IC", "IE", "IF", "IA", "ID"):          # Android 13+ üçün service call yolları
        v = _parcel_imei(sec.get(key))
        if v and v not in imeis:
            imeis.append(v)
    # Huawei/Honor: əlavə service call transaction kodları (bazi modellar üçün)
    for key in ("IH", "II", "IJ", "IK"):
        v = _parcel_imei(sec.get(key))
        if v and v not in imeis:
            imeis.append(v)
    for v in props.values():                       # istənilən prop-da Luhn-uyğun 15 rəqəm
        for c in re.findall(r"(?<!\d)\d{15}(?!\d)", v):
            if _luhn_ok(c) and c not in imeis:
                imeis.append(c)
    if not imeis:
        # IMEI sətri blokda "səbəb mətni" ilə görünmür — səbəb loga yazılır
        log_note(r.get("model") or "ADB",
                 "IMEI oxunmadı — telefonda *#06# yığın (ADB icazə vermir)")
    if imeis:
        r["imei"] = imeis[0]
        if not _luhn_ok(imeis[0]):
            r["imei_warn"] = "yoxlama rəqəmi (Luhn) səhvdir ⚠"
        if len(imeis) > 1:
            r["imei2"] = imeis[1]
    sim_state = props.get("gsm.sim.state")
    oper = (props.get("gsm.operator.alpha") or "").strip(", ")
    sim = _sim_line(sim_state, oper)
    if sim:
        r["sim"] = sim

    # --- sensorlar ---
    feats = sec.get("FEAT", "")
    if feats:
        need = {"accelerometer": "akselerometr", "gyroscope": "giroskop",
                "proximity": "yaxınlıq", "light": "işıq", "compass": "kompas"}
        missing = [az for en, az in need.items() if f"android.hardware.sensor.{en}" not in feats]
        sens = []
        for line in sec.get("SENS", "").splitlines():
            m = re.match(r"^0x[0-9a-fA-F]+\)\s*([^|]+)\|", line)
            if m:
                name = re.sub(r"\s*(non-?wake-?up|wake-?up)\s*$", "", m.group(1).strip(), flags=re.I).strip()
                if name and name not in sens:
                    sens.append(name)
        detail = "; ".join(sens[:40]) if sens else "akselerometr; giroskop; yaxınlıq; işıq; kompas"
        r["sensors"] = (f"hamısı var ({detail})" if not missing
                        else f"çatışmır ⚠: {', '.join(missing)} ({detail})")

    # --- şübhəli (casus) proqramlar ---
    pk = [p[8:] for p in sec.get("PKG", "").splitlines() if p.startswith("package:")]
    spy = sorted({p for p in pk if any(k in p.lower() for k in SPY_KEYWORDS)})
    if pk:
        r["spy"] = f"☣️ {len(spy)}" if spy else "🛡️ 0"
    return r


def adb_service(serial, service, timeout=4):
    """ADB server-ə (127.0.0.1:ADB_PORT) birbaşa qoşulub cihazın istənilən xidmətini
    çağırır. Xiaomi Mi Assistant (sideload) rejimində 'adb shell' işləmir, amma
    'getdevice:', 'getversion:' kimi xüsusi xidmətlər cavab verir — Mi Assistant
    alətləri də məlumatı məhz belə oxuyur."""
    def send(sock, text):
        data = text.encode()
        sock.sendall(f"{len(data):04x}".encode() + data)

    try:
        with socket.create_connection(("127.0.0.1", ADB_PORT), timeout=timeout) as sock:
            send(sock, f"host:transport:{serial}")
            if sock.recv(4) != b"OKAY":
                return None
            send(sock, service)
            if sock.recv(4) != b"OKAY":
                return None
            chunks = []
            sock.settimeout(timeout)
            while True:
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    break
                if not data:
                    break
                chunks.append(data)
        text = b"".join(chunks).decode(errors="ignore")
        text = re.sub(r"[^\x20-\x7e]", " ", text).strip()
        return text[:80] or None
    except Exception:
        return None


# Samsung-un "Mobile USB Modem/Serial Port" interfeysi, AT əmrini qəbul edir
SAMSUNG_AT_PORT_KEYWORDS = ["samsung mobile usb modem", "samsung mobile usb serial port"]

SAMSUNG_VID = 0x04E8
SAMSUNG_DOWNLOAD_PID = 0x685D   # Download (Odin) rejimi — AT əmrlərinə cavab vermir

# WPD (MTP) cihaz xassələri: WPD_DEVICE_FIRMWARE_VERSION=3, WPD_DEVICE_MODEL=8
WPD_DEVICE_FMTID = "{26D4979A-E643-4626-9E2B-736DC0C92FDC}"


# WPD (MTP) cihaz xassələrinin rəsmi adları (PortableDevice.h, WPD_DEVICE_FMTID)
WPD_DEVICE_PROP_NAMES = {
    2: "SYNC_PARTNER", 3: "FIRMWARE_VERSION", 4: "POWER_LEVEL", 5: "POWER_SOURCE",
    6: "PROTOCOL", 7: "MANUFACTURER", 8: "MODEL", 9: "SERIAL_NUMBER",
    10: "SUPPORTS_NON_CONSUMABLE", 11: "DATETIME", 12: "FRIENDLY_NAME",
}
WPD_DUMP_VIDS = ("vid_04e8", "vid_2717")      # Samsung, Xiaomi
WPD_FUNC_CATEGORIES = {
    "{08EA466B-E3A4-4336-A1F3-A44D2B5C438C}": "FUNCTIONAL_CATEGORY_DEVICE",
    "{23F05BBC-15DE-4C2A-A55B-A9AF5CE412EF}": "FUNCTIONAL_CATEGORY_STORAGE",
    "{7F0779B5-FA2B-4756-9CB2-8DBA2D6F8F3B}": "FUNCTIONAL_CATEGORY_NETWORK",
}
_WPD_DUMPED = set()          # bu sessiyada yazılan dump-lar (seriya)


def _wpd_best_value(vals, key):
    """PROPERTYKEY-in dəyərini hansı tipdə varsa çıxarır."""
    for g in ("GetStringValue", "GetUnsignedIntegerValue", "GetUnsignedLargeIntegerValue",
              "GetSignedIntegerValue", "GetBoolValue", "GetFloatValue", "GetGuidValue"):
        try:
            v = getattr(vals, g)(ctypes.pointer(key))
            if v is not None:
                return v
        except Exception:
            continue
    return None


def wpd_dump_devices(force=False, vids=WPD_DUMP_VIDS):
    """Qoşulu Samsung/Xiaomi telefonlarının BÜTÜN WPD (MTP) xassələrini
    DB/wpd_dump_<seriya>.txt faylına yazır. Yalnız OXUYUR — modem portuna
    toxunmur. Hər seriya üçün bir dəfə (fayl varsa keçilir). Fon thread-ində
    çağırılmalıdır: UI bloklanmır. Qaytarır: yazılan fayl yolları."""
    try:
        import comtypes
        import comtypes.client
    except ImportError:
        return []
    out_paths = []
    comtypes.CoInitialize()
    try:
        comtypes.client.GetModule("portabledeviceapi.dll")
        comtypes.client.GetModule("portabledevicetypes.dll")
        from comtypes.gen import PortableDeviceApiLib as port
        from comtypes.gen import PortableDeviceTypesLib as types

        def dump_props(props, oid):
            """Bir WPD obyektinin bütün xassələri: (sətirlər, {pid: dəyər})."""
            lines, by_pid = [], {}
            try:
                keys = props.GetSupportedProperties(oid)
                n = ctypes.c_ulong(0)
                keys.GetCount(ctypes.byref(n))
            except Exception as e:
                return [f"  <xassə siyahısı alınmadı: {e}>"], by_pid
            vals = None
            try:
                vals = props.GetValues(oid, None)
            except Exception as e:
                lines.append(f"  <dəyərlər alınmadı: {e}>")
            for i in range(n.value):
                k = port._tagpropertykey()
                try:
                    keys.GetAt(i, ctypes.byref(k))
                except Exception:
                    continue
                v = _wpd_best_value(vals, k) if vals is not None else None
                nm = (WPD_DEVICE_PROP_NAMES.get(k.pid, "")
                      if str(k.fmtid).upper() == WPD_DEVICE_FMTID else "")
                if nm:
                    by_pid[nm] = v
                lines.append(f"  {k.fmtid} pid={k.pid:<6} {nm:<22} = {v!r}")
            return lines, by_pid

        ctx = comtypes.CLSCTX_INPROC_SERVER
        mgr = comtypes.client.CreateObject(port.PortableDeviceManager, clsctx=ctx,
                                           interface=port.IPortableDeviceManager)
        mgr.RefreshDeviceList()
        count = ctypes.c_ulong(0)
        mgr.GetDevices(ctypes.POINTER(ctypes.c_wchar_p)(), ctypes.pointer(count))
        if not count.value:
            return []
        ids = (ctypes.c_wchar_p * count.value)()
        mgr.GetDevices(ctypes.cast(ids, ctypes.POINTER(ctypes.c_wchar_p)), ctypes.pointer(count))
        log_at("WPD", f"WPD cihaz sayı: {count.value}")

        for wpd_id in ids:
            low = (wpd_id or "").lower()
            if not any(v in low for v in vids):
                continue
            dev = comtypes.client.CreateObject(port.PortableDevice, clsctx=ctx,
                                               interface=port.IPortableDevice)
            client = comtypes.client.CreateObject(types.PortableDeviceValues, clsctx=ctx,
                                                  interface=types.IPortableDeviceValues)
            lines = [f"WPD DUMP  {datetime.now():%Y-%m-%d %H:%M:%S}", f"device : {wpd_id}"]
            pnp = ""
            props = None
            try:
                dev.Open(wpd_id, client)
                pnp = dev.GetPnPDeviceID() or ""
                props = dev.Content().Properties()
            except Exception as e:
                lines.append(f"<açılmadı: {e}>")
            lines.append(f"pnp    : {pnp}")
            dev_props = {}
            if props is not None:
                body, dev_props = dump_props(props, "DEVICE")
                lines.append("")
                lines.append(f"== DEVICE ({len(body)} xassə) ==")
                lines += body
                # 1) funksional kateqoriyalar (mövcud olanların sayı)
                try:
                    caps = dev.Capabilities()
                    for guid, gname in WPD_FUNC_CATEGORIES.items():
                        try:
                            objs = caps.GetFunctionalObjects(comtypes.GUID(guid))
                            oc = ctypes.c_ulong(0)
                            objs.GetCount(ctypes.byref(oc))
                            lines.append(f"\n== {gname}: {oc.value} obyekt ==")
                            if not oc.value:
                                continue
                            oids = []
                            try:
                                oids = [o for o in objs]          # __iter__ dəstəyi
                            except Exception:
                                oids = []
                            for oid in oids:
                                lines.append(f"-- {oid}")
                                sub, _ = dump_props(props, oid)
                                lines += sub
                        except Exception as e:
                            lines.append(f"\n== {gname}: <{e}> ==")
                except Exception as e:
                    lines.append(f"\n<capabilities: {e}>")
                # 2) uşaq obyektlər (storage/konteyner) — bir səviyyə
                try:
                    eo = dev.Content().EnumObjects(0, "DEVICE", None)
                    kids = []
                    for oid in eo:
                        kids.append(oid)
                    lines.append(f"\n== UŞAQLAR: {len(kids)} ==")
                    for oid in kids:
                        lines.append(f"-- {oid}")
                        sub, _ = dump_props(props, oid)
                        lines += sub
                except Exception as e:
                    lines.append(f"\n<uşaqlar: {e}>")
            try:
                dev.Close()
            except Exception:
                pass
            # seriya: WPD SERIAL_NUMBER → pnp seriyası → model
            serial = str(dev_props.get("SERIAL_NUMBER") or "").strip()
            if not serial or len(serial) > 40 or not re.fullmatch(r"[A-Za-z0-9._-]+", serial):
                m = re.search(r"\\([A-Za-z0-9]{8,})\s*$", pnp)
                serial = m.group(1) if m else (str(dev_props.get("MODEL") or "wpd")).replace(" ", "_")
            serial = re.sub(r"[^A-Za-z0-9._-]", "_", serial)[:40] or "wpd"
            path = os.path.join(_db_dir(), f"wpd_dump_{serial}.txt")
            if os.path.exists(path) and not force:
                log_at("WPD", f"dump KEŞDƏ: {path} (yenidən yazılmadı)")
                out_paths.append(path)
                continue
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
                _WPD_DUMPED.add(serial)
                log_at("WPD", f"dump yazıldı: {path} ({len(lines)} sətir, "
                              f"{len(dev_props)} əsas xassə)")
                out_paths.append(path)
            except Exception as e:
                log_error("wpd_dump_write", e)
    except Exception as e:
        log_error("wpd_dump", e)
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass
    return out_paths


def wpd_dump_async(force=False):
    """Dump-ı FON thread-ində başladır (bir dəfə işləyir, UI-ni saxlamır)."""
    global _WPD_DUMP_THREAD
    if _WPD_DUMP_THREAD is not None and _WPD_DUMP_THREAD.is_alive():
        return
    def run():
        try:
            wpd_dump_devices(force=force)
        except Exception as e:
            log_error("wpd_dump_async", e)
    _WPD_DUMP_THREAD = threading.Thread(target=run, daemon=True)
    _WPD_DUMP_THREAD.start()


_WPD_DUMP_THREAD = None


def read_samsung_mtp():
    """Auto Blocker AT-ni bloklasa da, MTP (fayl ötürmə) işləyir və Windows-a
    model kodunu (SM-A266B) və firmware versiyasını (AP: A266BXXSCCZH3) verir.
    Bit və təxmini patch tarixi AP-dən hesablanır. CSC MTP-də yoxdur."""
    try:
        import comtypes
        import comtypes.client
    except ImportError:
        return None
    comtypes.CoInitialize()
    try:
        comtypes.client.GetModule("portabledeviceapi.dll")
        comtypes.client.GetModule("portabledevicetypes.dll")
        from comtypes.gen import PortableDeviceApiLib as port
        from comtypes.gen import PortableDeviceTypesLib as types

        ctx = comtypes.CLSCTX_INPROC_SERVER
        mgr = comtypes.client.CreateObject(port.PortableDeviceManager, clsctx=ctx,
                                           interface=port.IPortableDeviceManager)
        count = ctypes.c_ulong(0)
        mgr.GetDevices(ctypes.POINTER(ctypes.c_wchar_p)(), ctypes.pointer(count))
        ids = (ctypes.c_wchar_p * count.value)()
        mgr.GetDevices(ctypes.cast(ids, ctypes.POINTER(ctypes.c_wchar_p)), ctypes.pointer(count))

        found = []
        for wpd_id in ids:
            if not wpd_id or "vid_04e8" not in wpd_id.lower():
                continue
            dev = comtypes.client.CreateObject(port.PortableDevice, clsctx=ctx,
                                               interface=port.IPortableDevice)
            client = comtypes.client.CreateObject(types.PortableDeviceValues, clsctx=ctx,
                                                  interface=types.IPortableDeviceValues)
            dev.Open(wpd_id, client)
            try:
                vals = dev.Content().Properties().GetValues("DEVICE", None)

                def get(pid):
                    key = port._tagpropertykey()
                    key.fmtid = comtypes.GUID(WPD_DEVICE_FMTID)
                    key.pid = pid
                    try:
                        return (vals.GetStringValue(ctypes.pointer(key)) or "").strip() or None
                    except Exception:
                        return None

                model, ap = get(8), get(3)
                sn = get(9)              # WPD_DEVICE_SERIAL_NUMBER (real S/N)
                friendly = get(12) or model
                # MTP-də IMEI varsa (bəzi modellər verir) — yalnız Luhn keçən
                imei = None
                try:
                    keys = dev.Content().Properties().GetSupportedProperties("DEVICE")
                    kn = ctypes.c_ulong(0)
                    keys.GetCount(ctypes.byref(kn))
                    for _i in range(kn.value):
                        _k = port._tagpropertykey()
                        keys.GetAt(_i, ctypes.byref(_k))
                        _v = _wpd_best_value(vals, _k)
                        if isinstance(_v, str):
                            for _c in re.findall(r"(?<!\d)(\d{15})(?!\d)", _v):
                                if _luhn_ok(_c):
                                    imei = _c
                                    break
                        if imei:
                            break
                except Exception:
                    pass
            finally:
                dev.Close()
            if model and model.upper().startswith("SM-"):
                found.append({"model": model.upper(), "ap": ap.upper() if ap else None,
                              "csc": None, "android": None, "patch": None,
                              "sn": sn, "name": friendly, "imei": imei,
                              "source": "MTP"})
        # geriyə uyğunluq: tək telefon üçün ilk dict, birincisini qaytarırıq;
        # bütün telefonlar üçün read_samsung_mtp_all istifadə olunur
        _samsung_mtp_cache["all"] = found
        _samsung_mtp_cache["time"] = time.time()
        return found[0] if found else None
    except Exception as e:
        log_error("read_samsung_mtp", e)
    finally:
        comtypes.CoUninitialize()
    return None


_samsung_mtp_cache = {"all": [], "time": 0.0}


def read_samsung_mtp_all():
    """Qoşulu BÜTÜN Samsung telefonlarını MTP-dən oxuyur (hər biri üçün model
    və AP). AT lazım deyil, kilidsiz, dərhal. Qaytarır: [{'model','ap',...}, ...]."""
    read_samsung_mtp()
    return list(_samsung_mtp_cache.get("all") or [])


# Motorola marketinq adı → XT model kodu. MTP XT kodunu vermir (yalnız adı),
# ona görə ad→XT cədvəli ilə tapırıq. Baza XT göstərilir (regional suffiks
# -2/-3 MTP-də yoxdur). Ad MTP-dəki kimi normallaşdırılıb uyğunlaşdırılır.
# Mənbə: aryktech "Model ID and Codename for All Motorola Devices".

def _moto_core(name):
    """Marketinq adını uyğunlaşdırma üçün normal hala salır:
    kiçik hərf, 'moto/motorola' prefiksi, mötərizə və durğu işarələri atılır."""
    s = (name or "").lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\bmotorola\b|\bmoto\b", " ", s)
    s = re.sub(r"[^a-z0-9+ ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


# (marketinq adı, baza XT) — mənbədən olduğu kimi; uyğunluq _moto_core ilə
_MOTO_XT_RAW = [
    ("moto g57 power", "XT2537"), ("moto g play 2026", "XT2615"),
    ("moto g 2026", "XT2613"), ("moto g power 2026", "XT2617"),
    ("moto g power 2025", "XT2515"), ("moto edge 60", "XT2505"),
    ("moto edge 60 fusion", "XT2503"), ("moto edge 70 5G", "XT2601"),
    ("moto g36", "XT2533"), ("moto edge 2025", "XT2519"),
    ("moto g86", "XT2527"), ("moto g stylus 5G 2025", "XT2517"),
    ("motorola razr 60 ultra", "XT2551"), ("motorola razr ultra 2025", "XT2551"),
    ("moto g05 2025", "XT2523"), ("moto g06 2025", "XT2535"),
    ("moto g 5G 2025", "XT2513"), ("motorola edge 60 pro", "XT2507"),
    ("moto g96", "XT2531"), ("moto g56 5G", "XT2529"),
    ("motorola razr+ 2025", "XT2557"), ("motorola razr 60", "XT2553"),
    ("motorola edge 50 neo", "XT2409"), ("motorola thinkphone 2025", "XT2409"),
    ("motorola edge 50", "XT2407"), ("moto g55 5G", "XT2435"),
    ("moto g75 5G", "XT2437"), ("moto g35 5G", "XT2433"),
    ("moto g85 5G", "XT2427"), ("moto e14", "XT2421"),
    ("moto g04s", "XT2421"), ("moto g04", "XT2421"),
    ("moto e15 5G", "XT2523"), ("moto g15 power", "XT2521"),
    ("moto g15 5G", "XT2521"), ("moto g05 5G", "XT2523"),
    ("moto g24 power", "XT2425"), ("moto g24", "XT2423"),
    ("moto g play 2024", "XT2413"), ("moto g 5G 2024", "XT2417"),
    ("moto edge 50 pro", "XT2403"), ("moto edge 50 fusion", "XT2429"),
    ("moto edge 50 ultra", "XT2401"), ("moto g64 5G", "XT2431"),
    ("moto g power 5G 2024", "XT2415"), ("moto g stylus 5G 2024", "XT2419"),
    ("moto edge 2024", "XT2405"), ("motorola razr 50 ultra", "XT2451"),
    ("motorola razr plus 2024", "XT2451"), ("motorola razr 50", "XT2453"),
    ("motorola razr 2024", "XT2453"), ("motorola razr 40 ultra", "XT2321"),
    ("moto e13", "XT2345"), ("moto x40", "XT2301"),
    ("moto edge 40 pro", "XT2301"), ("moto edge plus 2023", "XT2301"),
    ("moto g 5G 2023", "XT2313"), ("moto g23", "XT2333"),
    ("moto g13", "XT2331"), ("moto g53 5G", "XT2335"),
    ("motorola edge 40 neo", "XT2303"), ("motorola edge 40", "XT2303"),
    ("motorola razr 40", "XT2323"), ("moto g stylus 2023", "XT2317"),
    ("moto g stylus 5G 2023", "XT2315"), ("moto g34 5G", "XT2363"),
    ("moto g power 5G 2023", "XT2311"), ("moto g73 5G", "XT2237"),
    ("moto g54 5G", "XT2343"), ("moto g54 power", "XT2343"),
    ("moto g14", "XT2341"), ("motorola thinkphone", "XT2309"),
    ("moto g84 5G", "XT2347"), ("motorola edge 2023", "XT2305"),
    ("moto g72", "XT2255"), ("motorola edge 30 neo", "XT2243"),
    ("moto edge 2022", "XT2205"), ("moto g82 5G", "XT2225"),
    ("moto g71s", "XT2225"), ("moto g62 5G", "XT2223"),
    ("moto g52", "XT2221"), ("motorola razr 2022", "XT2251"),
    ("moto g stylus 5G 2022", "XT2215"), ("moto g stylus 2022", "XT2211"),
    ("motorola edge 30 pro", "XT2201"), ("motorola edge plus 2022", "XT2201"),
    ("moto g42", "XT2233"), ("moto e32", "XT2227"),
    ("moto g22", "XT2231"), ("moto edge 30 ultra", "XT2241"),
    ("moto edge 30", "XT2203"), ("moto g32", "XT2235"),
    ("moto g52j", "XT2219"), ("moto e22", "XT2239"),
    ("moto e22i", "XT2239"), ("moto g 5G 2022", "XT2213"),
    ("moto g200 5G", "XT2175"), ("moto g power 2022", "XT2165"),
    ("moto g50 5G", "XT2149"), ("moto g50", "XT2137"),
    ("motorola edge 20 pro", "XT2153"), ("motorola edge s", "XT2125"),
    ("motorola g100", "XT2125"), ("moto g stylus 2021", "XT2115"),
    ("moto g60s", "XT2133"), ("motorola edge 20 lite", "XT2139"),
    ("moto g20", "XT2128"), ("moto g50 china", "XT2137"),
    ("moto g60", "XT2135"), ("moto g play 2021", "XT2093"),
    ("moto g pure", "XT2163"), ("moto g stylus 5G 2021", "XT2131"),
    ("moto e40", "XT2159"), ("moto e30", "XT2159"),
    ("moto g51 5G", "XT2171"), ("moto g71 5G", "XT2169"),
    ("moto g41", "XT2167"), ("moto g31", "XT2173"),
    ("moto g30", "XT2129"), ("moto g10", "XT2127"),
    ("motorola g power 2021", "XT2117"), ("motorola edge 2021", "XT2141"),
    ("motorola edge 20", "XT2143"), ("moto e20", "XT2155"),
    ("moto g8 power", "XT2041"), ("moto g pro", "XT2043"),
    ("moto g stylus 2020", "XT2043"), ("motorola moto g power 2020", "XT2041"),
    ("motorola razr 2020", "XT2071"), ("moto g8", "XT2045"),
    ("moto edge", "XT2063"), ("moto g9 plus", "XT2087"),
    ("moto one 5G", "XT2075"), ("moto edge plus 2020", "XT2061"),
    ("moto g9 play", "XT2083"), ("moto g9 power", "XT2091"),
    ("moto g60", "XT2135"), ("moto g40 fusion", "XT2147"),
    ("moto e20", "XT2155"), ("moto e40", "XT2159"),
    ("moto g8 power lite", "XT2055"), ("moto one fusion plus", "XT2067"),
    ("moto one fusion", "XT2073"), ("moto one action", "XT2013"),
    ("moto one 5G uw ace", "XT2113"), ("moto one 5G ace", "XT2113"),
    ("moto e7i power", "XT2097"), ("moto e7 power", "XT2097"),
    ("moto e7 plus", "XT2081"), ("moto e7", "XT2095"),
    ("moto e6i", "XT2053"), ("moto e6s", "XT2053"),
    ("moto g pro", "XT2043"), ("moto g fast", "XT2045"),
    ("moto edge plus 2020", "XT2061"), ("moto one zoom", "XT2010"),
    ("moto one hyper", "XT2027"), ("moto one macro", "XT2016"),
    ("moto one vision", "XT1970"), ("moto one power", "XT1942"),
    ("moto one", "XT1941"), ("moto g8 plus", "XT2019"),
    ("moto g8 play", "XT2015"), ("moto z4", "XT1980"),
    ("motorola razr 2019", "XT2000"), ("moto g7", "XT1962"),
    ("moto g7 plus", "XT1965"), ("moto g7 power", "XT1955"),
    ("moto g7 play", "XT1952"), ("moto e6 plus", "XT2025"),
    ("moto e6 play", "XT2029"), ("moto e6", "XT2005"),
    ("moto e5 plus", "XT1924"), ("moto e5 play", "XT1920"),
    ("moto e5", "XT1944"), ("moto z3", "XT1929"),
    ("moto z3 play", "XT1929"), ("moto g6 plus", "XT1926"),
    ("moto g6", "XT1925"), ("moto g6 play", "XT1922"),
    ("moto x4", "XT1900"), ("moto z2 force", "XT1789"),
    ("moto z2 play", "XT1710"), ("moto g5s plus", "XT1800"),
    ("moto g5 plus", "XT1680"), ("moto g5s", "XT1790"),
    ("moto g5", "XT1670"), ("moto e4 plus", "XT1770"),
    ("moto e4", "XT1760"), ("moto g4 play", "XT1600"),
    ("moto g4 plus", "XT1621"), ("moto g4", "XT1621"),
    ("moto z play", "XT1635"), ("moto z", "XT1650"),
    ("moto x play", "XT1562"), ("moto x force", "XT1580"),
    ("moto x 3rd gen", "XT1572"), ("moto g 3rd gen", "XT1540"),
    ("moto e 2nd gen", "XT1505"),
]

MOTO_XT = {}
for _n, _xt in _MOTO_XT_RAW:
    MOTO_XT.setdefault(_moto_core(_n), _xt)


_MOTO_DB_INDEX = None


def _moto_db_index():
    """Model bazasından (Google CSV) Motorola marketinq adı → baza XT indeksi.
    'Baza yenilə' ilə avtomatik təzələnir (update_model_db _MOTO_DB_INDEX-i sıfırlayır).
    Qeyd: Google CSV yeni modellərdə gecikir, ona görə əsas mənbə daxili MOTO_XT
    cədvəlidir; bu yalnız əlavədir (çox vaxt köhnə modelləri tutur)."""
    global _MOTO_DB_INDEX
    if _MOTO_DB_INDEX is None:
        idx = {}
        try:
            for code, row in _model_db().items():
                if not row or len(row) < 2:
                    continue
                brand, name = (row[0] or ""), (row[1] or "")
                if not name:
                    continue
                m = re.match(r"(XT\d{3,4})", (code or "").upper())
                if not m:
                    continue
                if "motorola" not in brand.lower() and " moto " not in f" {name.lower()} ":
                    continue
                idx.setdefault(_moto_core(name), m.group(1))
        except Exception as e:
            log_error("moto_db_index", e)
        _MOTO_DB_INDEX = idx
    return _MOTO_DB_INDEX


def moto_xt_code(name, model=None):
    """MTP adından Motorola XT kodunu tapır: əvvəl daxili cədvəl (yeni/dəqiq),
    sonra model bazası (yeniləndikcə böyüyür). Tapılmasa None."""
    for nm in (name, model):
        if not nm:
            continue
        key = _moto_core(nm)
        xt = MOTO_XT.get(key) or _moto_db_index().get(key)
        if xt:
            return xt
    return None


# Generic MTP telefonlar üçün VID → marka/çipset ipucu (Samsung/Apple xaric)
MTP_VID_BRAND = {
    "0e8d": "MediaTek", "2717": "Xiaomi", "2a70": "OnePlus/Oppo",
    "22d9": "Oppo", "2d95": "Vivo", "12d1": "Huawei", "18d1": "Google/Android",
    "1004": "LG", "0bb4": "HTC", "0fce": "Sony", "19d2": "ZTE",
    "1bbb": "Alcatel/TCL", "2d47": "Realme", "0409": "NEC",
    "2207": "Rockchip", "1f3a": "Allwinner",
}


def read_mtp_generic():
    """Samsung və Apple XARİC qoşulu bütün MTP (WPD) cihazlarını oxuyur:
    hər biri üçün ad/model/istehsalçı + VID/PID. Debugging/modem lazım deyil —
    MTP yalnız adı verir. Qaytarır: [{'id','name','model','manufacturer','vid','pid'}, ...]."""
    try:
        import comtypes
        import comtypes.client
    except ImportError:
        return []
    comtypes.CoInitialize()
    try:
        comtypes.client.GetModule("portabledeviceapi.dll")
        comtypes.client.GetModule("portabledevicetypes.dll")
        from comtypes.gen import PortableDeviceApiLib as port
        from comtypes.gen import PortableDeviceTypesLib as types

        ctx = comtypes.CLSCTX_INPROC_SERVER
        mgr = comtypes.client.CreateObject(port.PortableDeviceManager, clsctx=ctx,
                                           interface=port.IPortableDeviceManager)
        count = ctypes.c_ulong(0)
        mgr.GetDevices(ctypes.POINTER(ctypes.c_wchar_p)(), ctypes.pointer(count))
        if not count.value:
            return []
        ids = (ctypes.c_wchar_p * count.value)()
        mgr.GetDevices(ctypes.cast(ids, ctypes.POINTER(ctypes.c_wchar_p)), ctypes.pointer(count))

        out = []
        for wpd_id in ids:
            if not wpd_id:
                continue
            low = wpd_id.lower()
            if "vid_04e8" in low or "vid_05ac" in low:
                continue   # Samsung və Apple ayrı yolla oxunur
            vid = pid = None
            mv = re.search(r"vid_([0-9a-f]{4})", low)   # Huawei kimi 'vid_12d1&subclass_ff' da tutulsun
            if mv:
                vid = mv.group(1)
            mp = re.search(r"pid_([0-9a-f]{4})", low)
            if mp:
                pid = mp.group(1)
            # Tanınan marka VID-i (Huawei/Xiaomi/Oppo/moto/Nokia...) əsas izləyici
            # ilə göstərilir — burada hər 2s açıb-oxuma lazımsız, həm də telefonun
            # MTP-sini məşğul edir. Yalnız naməlum cihazları aç.
            if vid and vid.upper() in PHONE_VIDS:
                continue
            dev = comtypes.client.CreateObject(port.PortableDevice, clsctx=ctx,
                                               interface=port.IPortableDevice)
            client = comtypes.client.CreateObject(types.PortableDeviceValues, clsctx=ctx,
                                                  interface=types.IPortableDeviceValues)
            model = manuf = friendly = serial = None
            try:
                dev.Open(wpd_id, client)
                vals = dev.Content().Properties().GetValues("DEVICE", None)

                def get(pid_):
                    key = port._tagpropertykey()
                    key.fmtid = comtypes.GUID(WPD_DEVICE_FMTID)
                    key.pid = pid_
                    try:
                        return (vals.GetStringValue(ctypes.pointer(key)) or "").strip() or None
                    except Exception:
                        return None

                model = get(8)       # WPD_DEVICE_MODEL
                manuf = get(7)       # WPD_DEVICE_MANUFACTURER
                friendly = get(12)   # WPD_DEVICE_FRIENDLY_NAME
                serial = get(9)      # WPD_DEVICE_SERIAL_NUMBER
            except Exception:
                pass
            finally:
                try:
                    dev.Close()
                except Exception:
                    pass
            name = friendly or model
            if not name:
                continue
            out.append({"id": wpd_id, "name": name, "model": model,
                        "manufacturer": manuf, "vid": vid, "pid": pid,
                        "serial": serial})
        return out
    except Exception as e:
        log_error("read_mtp_generic", e)
        return []
    finally:
        comtypes.CoUninitialize()


class MtpWatcher(threading.Thread):
    """Samsung/Apple xaric generic MTP telefonları izləyir və adını göstərir.
    Bu cür telefonlar (çox vaxt MediaTek) debugging/modem vermir — heç olmasa
    ad, marka və çipset ipucu çıxsın."""

    def __init__(self, on_detect, on_remove):
        super().__init__(daemon=True)
        self.on_detect = on_detect
        self.on_remove = on_remove
        self._stop = threading.Event()
        self._seen = {}

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                self._scan()
            except Exception as e:
                log_error("MtpWatcher.run", e)
            self._stop.wait(0.5 if usb_hot(12) else 2.0)

    def _scan(self):
        # WPD enumerasiyası (CoInitialize + cihaz açma) yalnız lazım olanda;
        # lazım deyilsə əvvəlki nəticə ekranda qalır (silinmir)
        if not poll_due(getattr(self, "_last_poll", 0.0)):
            return
        self._last_poll = time.time()
        cur = {}
        branded = {}
        wpd_dump_async()          # Samsung/Xiaomi WPD xassələri → DB/ (fon, keşli)
        devs = read_mtp_generic()
        for d in devs:
            # Adında marka olan telefon (moto/xiaomi/oppo...) əsas izləyici ilə
            # göstərilir (Kod/XT daxil) — burada ikiləşməsin deyə atla
            if brand_group(d.get("name") or ""):
                continue
            # Ad markasızdır ("Mi 11 Lite"), amma istehsalçı məlumdur: əsas izləyici bunu
            # tanımır, ona görə markanın ortaq blokuna yazırıq (ADB açılanda eyni blok yenilənir)
            grp = brand_group(d.get("manufacturer") or "")
            if grp in ("Samsung", "Apple"):
                continue
            if grp:
                branded[d["id"]] = (grp, d.get("model") or d.get("name"))
                continue
            cur["mtp:" + d["id"]] = self._format(d)
        seen_b = getattr(self, "_branded_seen", {})
        for dev_id, (grp, model) in branded.items():
            if dev_id not in seen_b:
                phone_publish(self.on_detect, grp, usb_model=model, usb_mode="MTP")
        # WPD siyahısı bir skanda boş qaytara bilir (3 telefonla daha tez-tez) —
        # 3 ardıcıl boş skandan SONRA sil, yoxsa telefon ekrandan itib-yox olur
        miss = getattr(self, "_miss", {})
        for dev_id, (grp, model) in seen_b.items():
            if dev_id in branded:
                miss.pop(dev_id, None)
                continue
            c = miss.get(dev_id, 0) + 1
            if c >= 3:
                miss.pop(dev_id, None)
                phone_drop(self.on_detect, self.on_remove, grp, usb=True)
            else:
                miss[dev_id] = c
        self._miss = miss
        self._branded_seen = branded
        for dev_id, block in cur.items():
            if self._seen.get(dev_id) != block:
                self.on_detect(dev_id, block, "")
        for dev_id in list(self._seen):
            if dev_id not in cur:
                key = "g:" + dev_id
                c = miss.get(key, 0) + 1
                if c >= 3:
                    miss.pop(key, None)
                    self.on_remove(dev_id)
                else:
                    miss[key] = c
        self._seen = cur

    def _format(self, d):
        name = d.get("name") or "Naməlum MTP cihaz"
        lines = [f"{name}  (MTP)"]
        if d.get("manufacturer"):
            lines.append(f"Marka : {d['manufacturer']}")
        if d.get("model") and d["model"] != name:
            lines.append(f"Model : {d['model']}")
        # Motorola: MTP XT kodunu vermir — ad→XT cədvəlindən tapırıq
        if (d.get("vid") == "22b8") or (d.get("manufacturer") or "").lower().startswith("moto"):
            xt = moto_xt_code(name, d.get("model"))
            if xt:
                lines.append(f"Kod   : {xt}")
        s = (d.get("serial") or "").strip()
        # WPD-nin sintetik 32-lik hash-i seriya nömrəsi DEYİL — göstərmirik
        if s and not re.fullmatch(r"[0-9A-Fa-f]{32}", s):
            lines.append(f"SN  : {s}")
        brand = MTP_VID_BRAND.get((d.get("vid") or "").lower())
        if brand:
            lines.append(f"Çipset: {brand}")
        return "\n".join(lines)


SAMSUNG_KEY = "samsung-info"   # Samsung üçün tək, birləşdirilmiş sətrin açarı

def list_samsung_ports():
    """Samsung COM portlarını pyserial ilə tapır. Windows bəzi cihazların
    adına '(COM21)' yazmır, ona görə port nömrəsini adın içindən yox, port
    siyahısından götürürük. 'Modem' portu birinci gəlir.
    Qaytarır: [(port, pid)] — pid bilinmirsə None."""
    found = []
    try:
        import serial.tools.list_ports as lp
        for p in lp.comports():
            desc = f"{p.description} {p.manufacturer or ''}".lower()
            if "samsung" in desc or p.vid == SAMSUNG_VID:
                found.append((0 if "modem" in desc else 1, p.device, p.pid))
    except Exception as e:
        log_error("list_samsung_ports", e)
    found.sort(key=lambda t: (t[0], t[1]))
    return [(dev, pid) for _, dev, pid in found]


def _at_exchange(ser, cmd: bytes, wait: float = 6.0, first_byte: float = 2.5) -> str:
    """AT əmri göndərib 'OK'/'ERROR' gələnə, ya da cavab bir müddət kəsildikdə
    oxuyur. Cavab hissə-hissə gələ bilər, ona görə ilk boşluqda dayanmırıq.
    Telefon ÜMUMİYYƏTLƏ cavab vermirsə (bəzi yeni Samsung-lar AT qəbul etmir),
    `first_byte` saniyədən sonra boşuna gözləmirik — bu, oxumanı xeyli sürətləndirir."""
    try:
        ser.reset_input_buffer()
        ser.reset_output_buffer()
    except Exception:
        pass
    ser.write(cmd)
    try:
        ser.flush()
    except Exception:
        pass
    start = time.time()
    end = start + wait
    buf = b""
    last = start
    while time.time() < end:
        chunk = ser.read(512)
        if chunk:
            buf += chunk
            last = time.time()
            if b"\r\nOK\r\n" in buf or b"\r\nERROR" in buf or buf.rstrip().endswith(b"OK"):
                break
        else:
            # cavab başlayıb, amma 1 saniyə yeni məlumat yoxdursa — bitib say
            if buf and (time.time() - last) > 1.0:
                break
            # heç bir bayt gəlmirsə, first_byte saniyədən sonra ümidi kəs
            if not buf and (time.time() - start) > first_byte:
                break
    return buf.decode(errors="ignore")


def _is_echo(cmd, resp) -> bool:
    """Bəzi telefonlar modem portunda əmri sadəcə GERİ ƏKS ETDİRİR (cavab
    vermir): 'AT+DEVCONINFO' → 'AT+DEVCONINFO'. Belə cavab HƏQİQİ cavab
    sayılmamalıdır — əks halda blok boş qalır, amma «cavab verdi» görünür."""
    t = (resp or "").upper()
    if not t.strip():
        return False
    left = t.replace((cmd or "").upper(), "")
    left = left.replace("\x00", "")
    return not left.strip(" \r\n\t")


def log_at(port: str, text: str):
    """Xam AT cavabını faylda saxlayır ki, hansı sahələrin gəldiyini görək."""
    try:
        path = os.path.join(os.path.dirname(LOG_PATH), "telefon_detektoru_at_log.txt")
        with _log_open(path) as f:
            f.write(f"[{datetime.now()}] {port}\n{mask_private(text)}\n\n")
    except Exception:
        pass


# Başqa proqramın (ZXW, SamFW, Smart Switch...) tutduğu COM portlar:
# port -> (vaxt, xəta mətni). Köhnə qeyd _PORT_BUSY_TTL saniyədən sonra
# KEÇƏRSİZ sayılır — port artıq azad ola bilər, işarə qalıb saxta
# "başqa proqramdadır" xəbərdarlığı verməsin.
_PORT_BUSY = {}
_PORT_BUSY_TTL = 5.0
_PORT_LOCK = threading.Lock()

# Bu PROSESİN hazırda açıq saxladığı portlar (port -> açıq handle sayı).
# Windows eyni prosesin ikinci handle-nı da "Access denied" ilə rədd edir —
# bu halda port BAŞQA proqramda deyil, bizim özümüzdədir.
_PORT_OWN = {}


# --- CSC / AT: portun TƏK sahibi ------------------------------------------
# PermissionError(13) iki sahib olduqda baş verirdi: fon AT oxuyucusu portu
# açıq saxlayır, CSC funksiyası eyni portu açmağa çalışırdı. İndi hər handle
# açılanda bu qapını tutur, bağlananda buraxır: oxuyucu portu bağlayır → qapı
# boşalır → CSC yazır → bitəndə oxuyucu yenidən açır.
_AT_GATE = threading.Lock()
_AT_GATE_HOLDER = {"name": ""}


class _PortGateBusy(RuntimeError):
    """Port hazırda bu prosesin başqa port əməliyyatındadır."""


class _GatedSerial(serial.Serial if serial is not None else object):
    """serial.Serial — açılanda qapını tutur, bağlananda buraxır."""

    def __init__(self, *a, gate_wait=1.5, gate_name="AT", **kw):
        super().__init__(*a, **kw)
        self._gate_wait = gate_wait
        self._gate_name = gate_name
        self._gate_held = False

    def open(self):
        if not _AT_GATE.acquire(timeout=self._gate_wait):
            raise _PortGateBusy(
                "port hazırda «"
                + (_AT_GATE_HOLDER.get("name") or "başqa əməliyyat") + "» tərəfindən tutulub")
        try:
            super().open()
        except Exception:
            _AT_GATE.release()
            raise
        self._gate_held = True
        _AT_GATE_HOLDER["name"] = self._gate_name

    def close(self):
        try:
            super().close()
        except Exception:
            pass
        finally:
            if self._gate_held:
                self._gate_held = False
                _AT_GATE_HOLDER["name"] = ""
                try:
                    _AT_GATE.release()
                except RuntimeError:
                    pass


def _access_denied(exc) -> bool:
    """Port açılmadı, çünki başqa proqram onu tutub (Windows: Access denied)."""
    s = f"{exc!r} {exc}".lower()
    return "permissionerror" in s or "denied" in s or "отказано" in s


def _port_mark_busy(port, exc=None):
    with _PORT_LOCK:
        _PORT_BUSY[port] = (time.time(), str(exc or ""))


def _port_mark_free(port):
    with _PORT_LOCK:
        _PORT_BUSY.pop(port, None)


def _port_acquire(port):
    """Portu bu proses açdı — qeyd et (başqa thread "başqa proqramdadır"
    deməsin)."""
    with _PORT_LOCK:
        _PORT_OWN[port] = _PORT_OWN.get(port, 0) + 1


def _port_release(port):
    with _PORT_LOCK:
        n = _PORT_OWN.get(port, 0) - 1
        if n > 0:
            _PORT_OWN[port] = n
        else:
            _PORT_OWN.pop(port, None)


def _port_owned_by_us(port) -> bool:
    """Port hazırda BU prosesin hansısa thread-i tərəfindən açıqdırmı?"""
    with _PORT_LOCK:
        return _PORT_OWN.get(port, 0) > 0


def port_is_busy(port) -> bool:
    """Port HƏQİQƏTƏN başqa proqramda sayılırmı? Öz handle-ımız və köhnə
    (5 s-dən artıq) işarə sayılmır."""
    with _PORT_LOCK:
        rec = _PORT_BUSY.get(port)
    if not rec:
        return False
    if _port_owned_by_us(port):
        return False          # portu özümüz tuturuq — günah bizim deyil
    return (time.time() - rec[0]) < _PORT_BUSY_TTL


def release_all_ports():
    """'Yenilə'-dən əvvəl: bu prosesin port qeydlərini təmizləyir. Açıq
    handle-lar öz thread-lərində bağlanır (hər oxuma try/finally ilə portu
    bağlayır); burada köhnə "məşğul" işarələri silinir ki, təkrar cəhd
    özümüzü başqa proqram kimi göstərməsin."""
    with _PORT_LOCK:
        _PORT_BUSY.clear()


def port_holder_name(port):
    """Portu tutan proqramın adı (tasklist ilə best-effort). Port bizim öz
    prosesimizdədirsə None qaytarır — o zaman "başqa proqramdadır" demək
    düzgün deyil."""
    if _port_owned_by_us(port):
        return None
    holders = likely_com_holders()
    return ", ".join(holders) if holders else "naməlum proqram"


def open_samsung_port(port, timeout=0.2, write_timeout=2, attempts=3, delay=0.4):
    """Samsung modem portunu açır. 2-3 cəhd (~1 s): portu bu prosesin başqa
    thread-i tutursa qısa gözləyib yenidən cəhd edir; yalnız HƏQİQƏTƏN başqa
    proqram tutubsa Access denied qaldırır və port işarələnir."""
    last = None
    for attempt in range(attempts):
        ser = _GatedSerial(gate_wait=0.4, gate_name="AT")
        try:
            ser.port = port
            ser.baudrate = 115200
            ser.timeout = timeout
            ser.write_timeout = write_timeout
            ser.dtr = True
            ser.rts = True
            ser.open()
            _port_acquire(port)
            _port_mark_free(port)      # açıldı — artıq başqa proqramda deyil
            return ser
        except Exception as e:
            last = e
            try:
                ser.close()
            except Exception:
                pass
            if isinstance(e, _PortGateBusy):
                raise            # port hazırda CSC əməliyyatındadır — cəhd etmə
            if not _access_denied(e):
                raise
            if _port_owned_by_us(port):
                # portu bizim başqa thread-imiz tutur — "başqa proqram" deyil
                _port_mark_free(port)
            elif attempt == attempts - 1:
                _port_mark_busy(port, e)
            if attempt < attempts - 1:
                time.sleep(delay)
    raise last


# ---------------------------------------------------------------------
# SamFW üslubunda TAM AT oxuması (modem portu, ADB lazım deyil)
# ---------------------------------------------------------------------

# SamFW-nin modem portuna verdiyi əmrlər — sıra ilə, hər biri AYRICA.
# Cavab verməyən əmr sadəcə keçilir (xəta sayılmır).
SAMSUNG_AT_PROBE = ("AT", "AT+DEVCONINFO", "AT+SWVER", "AT+VERSNAME=3,0",
                    "AT+CGSN", "AT+CGSN=1", "AT+CGSN=2", "AT+SERIALNO",
                    "AT+CGMI", "AT+CGMM", "AT+CGMR", "AT+VERSNAME=3,2,3")

# Əmr → (gözləmə pəncərəsi, cəhd sayı). DEVCONINFO cavabı GEC gəlir (ekran
# bağlı/kilidli olanda 3–8 s) — ona görə ona AYRICA uzun pəncərə verilir.
# Bu əmr əvvəl 1.5 s gözlənilənə qədər IMEI/CSC/SN ümumiyyətlə alınmırdı.
SAMSUNG_AT_OPTS = {
    "AT+DEVCONINFO": (2.5, 2),
    "AT+SWVER": (2.0, 1),
    "AT+VERSNAME=3,0": (1.6, 1),
    "AT+CGSN": (1.4, 1),
    "AT+CGSN=1": (1.4, 1),
    "AT+CGSN=2": (1.6, 1),
    "AT+SERIALNO": (1.4, 1),
}
# Bütün AT oxuması üçün ÜMUMİ büdcə. DEVCONINFO 8s gözləyir, büdcə ≥10s olmalıdır.
SAMSUNG_AT_BUDGET = 12.0


def samsung_parse_at(raw: dict) -> dict:
    """Xam AT cavablarını (əmr → mətn) sahələrə çevirir. Təmiz funksiya —
    şəbəkəsiz/cihazsız test oluna bilir. Cavab olmayan sahə None qalır."""
    out = {"model": None, "csc": None, "ap": None, "bl": None, "cp": None,
           "csc_ver": None, "imei": None, "imei2": None, "sn": None,
           "android": None, "patch": None, "frp": None, "lock": None, "knox": None}
    text = "\n".join(v for v in (raw or {}).values() if v)
    if not text.strip():
        return out

    def resp(*cmds):
        return "\n".join(raw.get(c, "") for c in cmds)

    def imei15(txt, luhn=False):
        """15 rəqəmli IMEI. Cavabda rəqəm silsiləsi 14-17 həddində gəlirsə,
        içindəki Luhn-uyğun 15-lik pəncərə götürülür. Luhn keçməyən dəyər
        QƏBUL OLUNMUR (uydurulmuş/pozulmuş IMEI bloka düşməsin)."""
        t = txt or ""
        for c in re.findall(r"(?<!\d)(\d{15})(?!\d)", t):
            if not luhn or _luhn_ok(c):
                return c
        for run in re.findall(r"\d{14,17}", t):
            for i in range(len(run) - 14):
                cand = run[i:i + 15]
                if _luhn_ok(cand):
                    return cand
        return None

    # DEVCONINFO: KEY(value) cütləri (MN, VER, PRD, IMEI, SN...)
    pairs = {}
    for k, v in re.findall(r"([A-Za-z_][A-Za-z_0-9]*)\(([^)]*)\)", text):
        pairs.setdefault(k.upper(), v.strip())

    # --- model: "SM-G980F" hər hansı cavabdan, yoxsa MN(G980F)
    m = re.search(r"SM-[A-Z0-9]{3,}", text.upper())
    if m:
        out["model"] = m.group(0)
    else:
        mn = (pairs.get("MN") or "").upper()
        if re.fullmatch(r"[A-Z0-9]{4,10}", mn):
            out["model"] = "SM-" + mn

    # --- AP/BL/CP/CSC versiyaları: VER(a/b/c/d) → +SWVER:a/b/c/d
    segs = []
    v = re.search(r"\bVER\(([^)]*)\)", text)
    if v:
        segs = [s.strip().upper() for s in v.group(1).split("/") if s.strip()]
    if len(segs) < 2:
        sw = re.search(r"\+SWVER:\s*([A-Z0-9/]+)", text)
        if sw:
            segs = [s.strip().upper() for s in sw.group(1).split("/") if s.strip()]
    if segs:
        out["ap"] = segs[0]
        if len(segs) >= 4:                 # AP/BL/CP/CSC
            out["bl"], out["cp"], out["csc_ver"] = segs[1], segs[2], segs[3]
        elif len(segs) == 3:               # AP/BL/CP
            out["bl"], out["cp"] = segs[1], segs[2]
        elif len(segs) == 2:               # AP/CSC
            out["csc_ver"] = segs[1]

    # --- CSC (satış kodu)
    for key in ("PRD", "SALES_CODE", "SALESCODE", "OMCCODE", "CSC", "SALES", "CC"):
        val = (pairs.get(key) or "").upper()
        if re.fullmatch(r"[A-Z]{3}", val):
            out["csc"] = val
            break

    # --- IMEI / IMEI 2 (hər ikisi 15 rəqəm + Luhn)
    out["imei"] = (imei15(resp("AT+CGSN", "AT+CGSN=1")) or imei15(pairs.get("IMEI") or "")
                   or imei15(pairs.get("IMEI1") or ""))
    out["imei2"] = (imei15(resp("AT+CGSN=2"), luhn=True)
                    or imei15(pairs.get("IMEI2") or "", luhn=True))

    # --- SN: +SERIALNO: 0,RF8T20RCHRW / SN(...)
    ms = re.search(r"\+SERIALNO:\s*\d*,([A-Z0-9]{6,20})", text)
    sn_pair = (pairs.get("SN") or "").upper()
    out["sn"] = ms.group(1) if ms else (
        sn_pair if re.fullmatch(r"[A-Z0-9]{6,20}", sn_pair) else None)

    # --- Android: +VERSNAME: 3,13  (index 0 = Android versiyası) / patch
    ma = re.search(r"\+VERSNAME:\s*3,(\d+)", text)
    out["android"] = ma.group(1) if ma else None
    mp = pairs.get("SPL") or pairs.get("SECURITY") or pairs.get("PATCH") or ""
    mp = re.search(r"\d{4}-\d{2}-\d{2}", mp or "")
    out["patch"] = mp.group(0) if mp else None

    # --- FRP / Lock / Knox (DEVCONINFO-dan)
    # FRP: FRP(ON/OFF/0/1) or FRP_STATUS(ON/OFF), LOCK(ON/OFF/0/1), KNOX(0x0/0x1/VOID/VALID)
    for key, out_key in (("FRP", "frp"), ("FRP_STATUS", "frp"), ("LOCK", "lock"), ("KNOX", "knox")):
        val = (pairs.get(key) or "").upper()
        if val:
            out[out_key] = val
    return out


_AT_BAUDS = (115200, 460800, 921600)
_PORT_MAP_AT = {"at": 0.0, "winner": None}     # son xəritə vaxtı (təkrar qurulmasın)


def _strip_echo(cmd: str, resp: str) -> str:
    """Cavabdan təkrar olunan əmr sətirlərini çıxarır, QALANINI saxlayır:
      'AT\r\nOK\r\n'                       → 'OK'
      'AT\r\nAT+CGMM\r\nSM-G980F\r\nOK'   → 'SM-G980F\r\nOK'
    Yəni əks-səda + OK birlikdə gələndə cavab ATILMIR."""
    c = (cmd or "").strip().upper()
    keep = []
    for line in (resp or "").replace("\r", "\n").split("\n"):
        t = line.strip(" \t\x00")
        if not t:
            continue
        if t.upper() == c or t.upper() == "AT":
            continue                      # əks-səda sətri
        keep.append(t)
    return "\r\n".join(keep)


def _probe_at_port(port, baud=115200, gate_wait=0.6):
    """Portu açıb `AT` ilə yoxlayır (heç nə dəyişmir).
    Nəticə: ok / echo / silent / busy / error."""
    r = {"port": port, "baud": baud, "verdict": "error", "answer": "", "holder": None,
         "name": ""}
    if serial is None:
        return r
    s = _GatedSerial(gate_wait=gate_wait, gate_name="PORT-YOXLAMA")
    try:
        s.port = port
        s.baudrate = baud
        s.timeout = 0.2
        s.write_timeout = 1
        s.dtr = True
        s.rts = True
        s.open()
    except _PortGateBusy:
        r["verdict"], r["holder"] = "busy", "proqramın öz oxuması"
        return r
    except Exception as e:
        try:
            s.close()
        except Exception:
            pass
        if _access_denied(e):
            r["verdict"], r["holder"] = "busy", port_holder_name(port)
        else:
            r["verdict"], r["answer"] = "error", str(e)[:80]
        return r
    try:
        for _ in range(2):                    # AT iki dəfə, ~600 ms
            raw = _at_exchange(s, b"AT\r\n", wait=0.6, first_byte=0.6) or ""
            if "OK" in raw.upper():
                r["verdict"], r["answer"] = "ok", raw.strip()[:80]
                return r
            if raw.strip():
                r["answer"] = raw.strip()[:80]
        r["verdict"] = "echo" if r["answer"] else "silent"
        return r
    except Exception as e:
        r["verdict"], r["answer"] = "error", str(e)[:80]
        return r
    finally:
        try:
            s.close()          # qapını buraxır
        except Exception:
            pass


def _ask_port(port, baud, cmd, wait=0.8):
    """Porta BİR əmr göndərib cavabı qaytarır (əks-səda çıxarılır)."""
    if serial is None:
        return ""
    s = _GatedSerial(gate_wait=0.6, gate_name="PORT-YOXLAMA")
    try:
        s.port = port
        s.baudrate = baud
        s.timeout = 0.2
        s.write_timeout = 1
        s.dtr = True
        s.rts = True
        s.open()
        raw = _at_exchange(s, (cmd + "\r\n").encode(), wait=wait,
                           first_byte=min(0.6, wait)) or ""
        return _strip_echo(cmd, raw)
    except Exception:
        return ""
    finally:
        try:
            s.close()
        except Exception:
            pass


def samsung_port_map(probe=True):
    """Bütün serial portların xəritəsi: COM, ad (#N ilə), VID/PID, Samsung
    kompozit cihazdırmı və AT yoxlamasının nəticəsi. Nəticə loga sətir kimi
    yazılır: `PORT XƏRİTƏSİ: COM6 … — əks-səda; COM13 … — OK`."""
    rows, seen = [], set()
    try:
        import serial.tools.list_ports as lp
        for p in lp.comports():
            hw = (getattr(p, "hwid", "") or "")
            rows.append({"port": p.device, "name": p.description or "",
                         "vid": f"{(p.vid or 0):04X}" if p.vid else "",
                         "pid": f"{(p.pid or 0):04X}" if p.pid else "",
                         "hwid": hw, "serial": p.serial_number or "",
                         "samsung": ("04E8" in hw.upper()
                                     or (p.vid or 0) == SAMSUNG_VID)})
            seen.add(p.device)
    except Exception as e:
        log_error("port_map_serial", e)
    if not rows:
        try:
            import wmi as _wmi
            c = _wmi.WMI()
            for sp in c.Win32_SerialPort():
                dev = (sp.DeviceID or "").upper()
                if not dev.startswith("COM"):
                    continue
                pd = (sp.PNPDeviceID or "").upper()
                rows.append({"port": dev, "name": sp.Name or "",
                             "vid": "04E8" if "VID_04E8" in pd else "", "pid": "",
                             "hwid": sp.PNPDeviceID or "", "serial": "",
                             "samsung": "VID_04E8" in pd})
                seen.add(dev)
        except Exception as e:
            log_error("port_map_wmi", e)
    for row in rows:
        row["verdict"], row["answer"], row["holder"] = "samsung deyil", "", None
        if not row.get("samsung") or not probe:
            continue
        for baud in _AT_BAUDS:            # 115200 → 460800 → 921600
            v = _probe_at_port(row["port"], baud)
            if v["verdict"] in ("ok", "echo", "busy"):
                row.update(verdict=v["verdict"], baud=baud, answer=v["answer"],
                           holder=v.get("holder"))
                break
            row.update(verdict=v["verdict"], baud=baud, answer=v["answer"])
    if not probe:
        return rows
    # Birdən çox port cavab verirsə: AT+CGMM-ə REAL cavab verəni üstün tut
    oks = [r for r in rows if r["verdict"] == "ok"]
    for r in oks:
        txt = _ask_port(r["port"], r.get("baud") or 115200, "AT+CGMM")
        r["model"] = txt
        if "SM-" in txt.upper() or "+CGMM" in txt.upper():
            r["verdict"] = "ok+model"
    def _v(r):
        v = r["verdict"]
        if v == "ok":
            return "OK"
        if v == "ok+model":
            return f"OK ({r.get('model', '').splitlines()[0][:20]})"
        if v == "echo":
            return "əks-səda"
        if v == "silent":
            return "səssiz"
        if v == "busy":
            return f"məşğul ({r.get('holder') or 'naməlum'})"
        if v == "error":
            return f"xəta: {r.get('answer', '')[:40]}"
        return v
    log_at("PORT", "PORT XƏRİTƏSİ: " + "; ".join(
        f"{r['port']} {r['name']} — {_v(r)}" for r in rows))
    return rows


def _settings_remember_port(row):
    try:
        settings()["at_port"] = {"port": row.get("port"),
                                 "baud": row.get("baud") or 115200,
                                 "name": row.get("name") or "",
                                 "at": time.time()}
        save_settings()
    except Exception as e:
        log_error("port_cache", e)


def samsung_active_port(port=None):
    """Cavab verən (əks-səda YOX) Samsung modem portunu seçir.
    Əvvəl verilmiş/keşdəki port ≤0.6 s `AT` ilə yoxlanır; cavab vermirsə tam
    xəritə qurulur. Heç biri cavab vermirsə None (blok keşdən qalır)."""
    st = settings().get("at_port") or {}
    cands = []
    for p in (port, st.get("port")):
        if p and p not in cands:
            cands.append(p)
    for p in cands:
        v = _probe_at_port(p, st.get("baud") or 115200, gate_wait=0.4)
        if v["verdict"] == "ok":
            v["name"] = st.get("name") or ""
            _settings_remember_port(v)
            return p
    # təkrar-təkrar xəritə qurmasın (csc_worker cəld dövr edir)
    if time.time() - _PORT_MAP_AT["at"] < 6 and _PORT_MAP_AT["winner"] is None:
        return None
    rows = samsung_port_map(probe=True)
    _PORT_MAP_AT["at"] = time.time()
    best = next((r for r in rows if r["verdict"] == "ok+model"), None) \
        or next((r for r in rows if r["verdict"] == "ok"), None)
    _PORT_MAP_AT["winner"] = best["port"] if best else None
    if not best:
        log_at("PORT", "MODEM CAVAB VERMİR: heç bir port AT cavabı qaytarmadı "
                       "— blok keşdən göstərilir")
        return None
    _settings_remember_port(best)
    return best["port"]


def samsung_at_full(port: str, model_hint=None) -> dict:
    """Samsung modem portundan TAM oxuma (SamFW ardıcıllığı): hər əmr TƏK-TƏK
    göndərilir. Ümumi BÜDCƏ var (SAMSUNG_AT_BUDGET) — əvvəl səssiz portda
    təkrar cəhdlərlə 20-60 s gözləyirdi, indi büdcə bitəndə dayanır.
    Bu modeldə əvvəl səssiz qalmış əmrlər konfiqdan oxunur və TƏKRARLANMIR.
    Səssiz əmr sadəcə keçilir — heç biri ölümcül deyil. Yalnız oxuyur."""
    t0 = time.perf_counter()
    raw = {}
    if not serial:
        return samsung_parse_at(raw)
    # Port seçimi: yalnız HƏQİQİ cavab verən port (≤0.6 s `AT` yoxlaması).
    # Əks-səda verən port tam oxuma üçün heç bir vaxt xərcləmir.
    resolved = samsung_active_port(port)
    if not resolved:
        res = samsung_parse_at({})
        res["answered"] = []
        return res
    port = resolved
    silent = set((settings().get("at_silent") or {}).get((model_hint or "").upper()) or [])
    ser = None
    try:
        # Portu başqa proqram (Smart Switch, SamFW, ZXW) tuta bilər: cavab verən
        # proqramın ADI loga yazılır və bir dəfə təkrar cəhd edilir.
        for _try in range(2):
            try:
                ser = open_samsung_port(port)
                break
            except Exception as e:
                if not _access_denied(e):
                    raise
                who = port_holder_name(port)
                log_at(port, f"PORT BASQA PROQRAMDA: {who or 'ad bilinmir'} — təkrar cəhd")
                if _try == 1:
                    raise
                time.sleep(0.4)
        for cmd in SAMSUNG_AT_PROBE:
            if time.perf_counter() - t0 > SAMSUNG_AT_BUDGET:
                log_at(port, f"AT: büdcə ({SAMSUNG_AT_BUDGET:.1f} s) bitdi — "
                             f"qalan əmrlər buraxıldı")
                break
            wait, tries = SAMSUNG_AT_OPTS.get(cmd, (1.2, 1))
            if cmd in silent and cmd != "AT+DEVCONINFO":
                tries = 1        # bu modeldə səssizdir — təkrar cəhd yoxdur
            resp = ""
            for _attempt in range(tries):
                try:
                    resp = _at_exchange(ser, (cmd + "\r\n").encode(),
                                        wait=wait, first_byte=min(2.0, wait / 2))
                except Exception:
                    resp = ""
                if resp.strip():
                    break
            if resp.strip():
                before = resp
                resp = _strip_echo(cmd, resp)   # əks-sədanı çıxar, QALANI saxla
                if before.strip() and not resp.strip():
                    log_at(port, f"AT: {cmd} yalnız əks-səda qaytardı — cavab sayılmadı")
            if resp.strip() and not _is_echo(cmd, resp):
                raw[cmd] = resp.strip()
        # Telefon cavab verir, amma DEVCONINFO hələ səssizdirsə (ekran bağlı) —
        # portu oyadıb BİR dəfə, qısa pəncərə ilə soruş. Telefon HEÇ NƏYƏ cavab
        # vermirsə, uzun gözləmə sadəcə «Yenilə»-ni gecikdirir.
        if "AT+DEVCONINFO" not in raw and raw \
                and time.perf_counter() - t0 < SAMSUNG_AT_BUDGET + 2.0:
            try:
                ser.reset_input_buffer()
            except Exception:
                pass
            dev = _at_exchange(ser, b"AT+DEVCONINFO\r\n", wait=8.0, first_byte=3.0)
            dev = _strip_echo("AT+DEVCONINFO", dev)
            if dev.strip() and not _is_echo("AT+DEVCONINFO", dev):
                raw["AT+DEVCONINFO"] = dev.strip()
    except _PortGateBusy as e:
        log_at(port, f"AT: {e} — bu dövrə buraxıldı")
    except Exception as e:
        if _access_denied(e) and not _port_owned_by_us(port):
            _port_mark_busy(port, e)
        log_error(f"samsung_at_full({port})", e)
    finally:
        try:
            if ser is not None:
                ser.close()
        except Exception:
            pass
        _port_release(port)
    res = samsung_parse_at(raw)
    res["answered"] = list(raw.keys())
    elapsed = time.perf_counter() - t0
    # Model üzrə səssiz əmrləri yadda saxla (növbəti oxumada təkrar yoxdur).
    mkey = (res.get("model") or model_hint or "").upper()
    if mkey and raw:
        table = dict(settings().get("at_silent") or {})
        prev = set(table.get(mkey) or [])
        miss = set(c for c in SAMSUNG_AT_PROBE if c not in raw)
        if miss - prev:
            table[mkey] = sorted(prev | miss)
            settings()["at_silent"] = table
            save_settings()
    log_at(port, f"AT-TAM {elapsed:.2f} s — cavab veren: "
           + (", ".join(res["answered"]) or "HEÇ BİRİ")
           + "\n" + "\n".join(f"{k}: {' '.join(v.split())[:200]}" for k, v in raw.items()))
    return res


# En çox istifadə olunan CSC kodları (kod → ölkə/region adı)
CSC_NAMES = {
    "XAA": "ABŞ (kilidsiz)", "XAC": "Kanada (kilidsiz)", "XAR": "Argentina (kilidsiz)",
    "XAS": "ABŞ (Sprint)", "XAU": "ABŞ (kilidsiz)", "XAZ": "ABŞ (kilidsiz)",
    "DBT": "Almaniya (kilidsiz)", "BTU": "Böyük Britaniya (kilidsiz)",
    "XEF": "Fransa (kilidsiz)", "ITV": "İtaliya (kilidsiz)", "XEO": "Polşa",
    "PHN": "Hollandiya", "XEZ": "Çexiya", "XSK": "Slovakiya", "SEK": "Ukrayna (kilidsiz)",
    "SER": "Rusiya (kilidsiz)", "CAU": "Qafqaz (kilidsiz)", "CAC": "Mərkəzi Asiya",
    "ILO": "İsrail (kilidsiz)", "XSG": "BƏƏ", "EGY": "Misir", "KSA": "Səudiyyə Ərəbistanı",
    "TUR": "Türkiyə", "MID": "İraq", "AFG": "Əfqanıstan", "PAK": "Pakistan",
    "INS": "Hindistan", "XME": "Malayziya", "XID": "İndoneziya", "THL": "Tailand",
    "XXV": "Vyetnam", "TGY": "Honq Konq", "BRI": "Tayvan", "CHC": "Çin",
    "KOO": "Cənubi Koreya", "XSA": "Avstraliya", "NZC": "Yeni Zelandiya",
    "ZTO": "Braziliya", "UPO": "Meksika", "COO": "Kolumbiya", "CHO": "Çili",
    "ARO": "Argentina", "AMO": "İspaniya (Orange)", "PHE": "İspaniya (kilidsiz)",
    "AMN": "İspaniya (Movistar)", "NEE": "Şimali Avropa", "TEN": "Norveç",
}
CSC_NAMES.update({
    "THL": "Tailand", "CAM": "Tailand (bəzi seriyalar)", "MYM": "Tailand (bəzi seriyalar)",
    "BNG": "Banqladeş", "BKD": "Banqladeş (alternativ)", "NPL": "Nepal",
    "SLK": "Şri-Lanka", "TUN": "Tunis", "LYS": "Liviya", "BTC": "Liviya (alternativ)",
    "LAO": "Laos",
})
# CSC dəyişmə siyahısında ƏN ƏVVƏL gələn kodlar (bu sırada)
CSC_PRIORITY = ["INS", "THL", "CAM", "MYM", "XXV", "EGY", "ILO", "BNG", "BKD", "NPL", "SLK",
                "TUN", "LYS", "BTC", "LAO", "SEK"]

CSC_SEQUENCE = (
    ("AT+KSTRINGB=0,3", 3.0), ("AT+DUMPCTRL=1,0", 3.0), ("AT+DEBUGLVC=0,5", 3.0),
    ("AT+SWATD=0", 3.0), ("AT+ACTIVATE=0,0,0", 3.0), ("AT+SWATD=1", 3.0),
    ("AT+DEBUGLVC=0,5", 3.0), ("AT+PRECONFG=2,{csc}", 10.0), ("AT+PRECONFG=1,0", 10.0),
)


def samsung_csc_ports():
    """CSC üçün port namizədləri: pyserial `list_ports` + WMI `Win32_SerialPort`.
    Yalnız adında SAMSUNG / VID_04E8 olanlar (COM6 kimi sabit rəqəm YOXDUR)."""
    found = []
    try:
        import serial.tools.list_ports as lp
        for p in lp.comports():
            desc = f"{p.description or ''} {p.manufacturer or ''}".lower()
            hw = (getattr(p, "hwid", "") or "").lower()
            if ("samsung" in desc or "samsung" in hw
                    or getattr(p, "vid", None) == SAMSUNG_VID):
                found.append(p.device)
    except Exception as e:
        log_error("csc_ports_serial", e)
    if not found:
        try:
            import wmi as _wmi
            for sp in _wmi.WMI().Win32_SerialPort():
                txt = f"{sp.Name or ''} {sp.Description or ''}".lower()
                mt = re.search(r"COM\d+", (sp.DeviceID or "").upper())
                if "samsung" in txt and mt:
                    found.append(mt.group(0))
        except Exception as e:
            log_error("csc_ports_wmi", e)
    return list(dict.fromkeys(found))


def _csc_holder_text():
    """Portu tutan ehtimallı proqram (tasklist) — mesaj üçün."""
    names = likely_com_holders()
    return ", ".join(names) if names else None


def samsung_write_csc(new_csc: str, on_status=None) -> str:
    """Samsung modem portuna AT+PRECONFG göndərib CSC-ni dəyişir.
    DİQQƏT: YAZMA əməliyyatıdır, telefon yenidən başlayır (AT+CFUN=1,1).
    Port SABİT DEYİL: Samsung modem portu tapılır və yalnız AT cavabı verərsə
    istifadə olunur. Portun tək sahibi var (AT oxuyucusu ilə eyni qapı)."""
    note = on_status or (lambda _t: None)
    new_csc = (new_csc or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", new_csc):
        return "CSC 3 hərfdən (A–Z) ibarət olmalıdır — məs: XAA"
    if serial is None:
        return "pyserial quraşdırılmayıb"
    chosen = samsung_active_port()          # əvvəl cavab verən port
    ports = [chosen] if chosen else samsung_csc_ports()
    log_at("CSC", f"port namizədləri: {ports or 'YOXDUR'}"
                  f" (seçilmiş: {chosen or 'yoxdur'})")
    if not ports:
        return ("Samsung modem portu tapılmadı (SAMSUNG Mobile USB Modem görünmür) "
                "— USB rejimini yoxlayın")
    ser, port, last_err, attempts_done = None, None, None, 0
    gate_busy = 0
    rejected = {}                  # port -> cavab (AT yoxdur → təkrar yoxlanmır)
    end = time.time() + 8.0
    while time.time() < end and ser is None:
        attempts_done += 1
        for cand in ports:
            if cand in rejected:
                continue
            s = _GatedSerial(gate_wait=1.5, gate_name="CSC")
            try:
                s.port = cand
                s.baudrate = 115200
                s.timeout = 1
                s.write_timeout = 3
                s.dtr = True
                s.rts = True
                s.open()
            except _PortGateBusy:
                gate_busy += 1               # AT oxuyucusu bu anda işləyir
                continue
            except Exception as e:
                last_err = e
                try:
                    s.close()
                except Exception:
                    pass
                continue
            # Yalnız AT/ATI-yə OK cavabı verən port qəbul olunur — yanlış
            # porta (və ya yalnız əks-səda verən porta) CSC YAZILMIR.
            answer = ""
            try:
                for probe_cmd in (b"AT\r\n", b"ATI\r\n"):
                    answer = _at_exchange(s, probe_cmd, wait=1.0, first_byte=0.5) or ""
                    if "OK" in answer.upper():
                        break
            except Exception as e:
                answer, last_err = "", e
            log_at(cand, "CSC port yoxlaması AT/ATI -> "
                         + (answer.strip()[:120] or "[CAVAB YOXDUR]"))
            # SamFw kimi: bəzi firmware-lərdə (S22/Android 16) port ilk sorğuya yalnız
            # əks-səda verir, amma sonrakı AT+ komandalarına cavab verir — cavabsız
            # (tam boş) port rədd edilir, əks-səda verən qəbul olunur.
            if "OK" in answer.upper() or answer.strip():
                ser, port = s, cand
                break
            rejected[cand] = " ".join(answer.split())[:60]
            last_err = last_err or RuntimeError("AT cavab vermədi")
            try:
                s.close()
            except Exception:
                pass
        if ser is None and len(rejected) >= len(ports):
            break                  # heç bir port AT cavabı vermir — gözləməyin mənası yox
        if ser is None:
            time.sleep(0.35)
    if ser is None:
        holder = _csc_holder_text()
        raw = f"{last_err!r}"
        log_at("CSC", f"port açılmadı ({attempts_done} cəhd): {raw}")
        if gate_busy and not rejected:
            return (f"{', '.join(ports)} hazırda proqramın öz AT oxumasındadır "
                    f"({gate_busy} cəhd) — bir neçə saniyə sonra Yenilə basıb təkrar yoxlayın")
        if _access_denied(last_err) and not rejected:
            return (f"{', '.join(ports)} {holder or 'başqa proqram'} tərəfindən tutulub "
                    f"— həmin proqramı bağlayıb Yenilə basın")
        if rejected:
            detail = "; ".join(f"{p}: {a or 'cavab yoxdur'}" for p, a in rejected.items())
        else:
            detail = raw[:80]
        return (f"Samsung modem portu AT cavabı vermir ({detail}) — CSC göndərilmədi.\n"
                f"Auto Blocker aktivdirsə: Ayarlar > Təhlükəsizlik > Auto Blocker → SÖNDÜR. "
                f"Diagnostik rejim (*#0*#) → Modem / USB Settings → RNDIS + DM + DIAG.\n"
                f"Portu tutan proqram varsa (Smart Switch, SamFW): bağlayıb Yenilə basın."
                + (f"; portu tutan: {holder}" if holder else ""))
    note(f"{port} — CSC {new_csc} göndərilir")
    old_csc, fails, last_answer = None, [], ""
    reboot_refused = False
    preconfig_reply = ""
    try:
        # Diagnostic mode yoxla (Auto Blocker AT-ni bloklayıbsa)
        diag = _at_exchange(ser, b"AT+SWATD?\r\n", wait=3.0, first_byte=1.5) or ""
        if "ERROR" in diag.upper() or "SWATD" not in diag.upper():
            log_at(port, f"CSC: Diagnostic mode yoxlanışı -> {diag.strip()[:120]}")
        # DEVCONINFO cavabı gecikə bilər (ekran kilidliyində 5-10s) — uzun gözlə
        dev = _at_exchange(ser, b"AT+DEVCONINFO\r\n", wait=8.0, first_byte=3.0)
        log_at(port, f"CSC: AT+DEVCONINFO -> {(dev or '').strip()[:200]}")
        # Auto Blocker yoxla
        if dev and "AUTOBLOCKER" in dev.upper():
            return ("CSC dəyişdirilmədi — Auto Blocker aktivdir! "
                    "Ayarlar > Təhlükəsizlik > Auto Blocker → SÖNDÜR. "
                    "Sonra diagnostik rejim (*#0*#) daxil edib 'Modem' / 'USB Settings' → 'RNDIS + DM + DIAG' seçin.")
        old_csc = samsung_parse_at({"AT+DEVCONINFO": dev or ""}).get("csc")
        # preconfig_reply: AT+PRECONFG=1,0 → "+PRECONFG:1,<CSC>"
        for cmd_tpl, wait_s in CSC_SEQUENCE:
            cmd = cmd_tpl.format(csc=new_csc)
            answer = (_at_exchange(ser, (cmd + "\r\n").encode(), wait=wait_s,
                                   first_byte=1.5) or "").strip()
            last_answer = answer
            ok = "OK" in answer.upper()
            if cmd.startswith("AT+SWATD") and "CHANGE TO" in answer.upper():
                ok = True            # "[DR]: CHANGE TO DDEXE" - rejim deyisme bildirisi, xeta deyil
            log_at(port, f"CSC: {cmd} -> {answer or '[CAVAB YOXDUR]'}")
            note(f"{cmd.replace('AT+', '')} {'✓' if ok else '✗'}")
            if cmd.startswith("AT+PRECONFG=1"):
                preconfig_reply = answer
            if not ok and not cmd.startswith(("AT+DUMPCTRL", "AT+SWATD", "AT+DEBUGLVC")):
                fails.append((cmd, answer))
            # SWATD/ACTIVATE səhv verərsə — Auto Blocker və ya diagnostic mode yoxdur
            if cmd.startswith("AT+SWATD") or cmd.startswith("AT+ACTIVATE"):
                if not ok:
                    log_at(port, f"CSC: {cmd} səhv verdi — Auto Blocker aktiv ola bilər")
        # Reboot: AT+CFUN=1,1 — uzun gözlə, modem cavab vermirsə də reboot olur
        reboot = (_at_exchange(ser, b"AT+CFUN=1,1\r\n", wait=10.0,
                              first_byte=3.0) or "").strip()
        log_at(port, f"CSC: AT+CFUN=1,1 -> {reboot or '[CAVAB YOXDUR]'}")
        reboot_refused = "ERROR" in reboot.upper() and "OK" not in reboot.upper()
        if reboot_refused:
            # Modem reboot-u rədd etdi (PACM) — SamFw kimi ADB ilə yenidən başlat
            if adb_reboot():
                log_at(port, "CSC: modem reboot rədd etdi → adb reboot göndərildi")
                reboot_refused = False
                note("Telefon yenidən başlayır (ADB)…")
            else:
                note("Reboot rədd edildi (PACM) — telefonu əllə yenidən başladın")
        else:
            note("Telefon yenidən başlayır…")
    except Exception as e:
        if _access_denied(e):
            _port_mark_busy(port, e)
        log_error("samsung_write_csc", e)
        return f"CSC göndərilmədi — port xətası: {e}"
    finally:
        try:
            ser.close()          # qapını buraxır → AT oxuyucusu davam edir
        except Exception:
            pass
        _port_release(port)

    # Modem qayıdana qədər gözlə, sonra CSC-ni YENİDƏN oxu (nəticə təsdiqi).
    confirmed = None
    end = time.time() + (10 if reboot_refused else 75)
    while time.time() < end:
        time.sleep(2.0)
        r = samsung_at_full(port)
        if r.get("csc"):
            confirmed = r
            break
    got = (confirmed or {}).get("csc")
    log_at("CSC", f"nəticə: {old_csc or '?'} -> {got or '?'} (gözlənilən {new_csc}); "
                  f"uğursuz əmrlər: {[c for c, _ in fails] or 'yoxdur'}")
    if got == new_csc:
        return f"CSC : {old_csc or '?'} → {got}"
    if re.search(r"\+PRECONFG:\s*1\s*,\s*" + re.escape(new_csc), preconfig_reply or "",
                 re.I):
        # modem AT+PRECONFG=1,0 cavabında yeni CSC-ni təsdiqlədi
        log_at("CSC", f"təsdiq: modem cavabı {preconfig_reply.strip()[:80]!r} — "
                      f"CSC {new_csc} qəbul edildi (yenidən oxuma mümkün olmadı)")
        if reboot_refused:
            return (f"CSC {new_csc} modemə yazıldı (+PRECONFG:1,{new_csc}), amma telefon "
                    f"reboot əmrini rədd etdi (PACM bloku) — qüvvəyə minməyib. "
                    f"Telefonu əllə söndürüb yandırın, sonra CSC-ni yoxlayın.")
        return (f"CSC : {old_csc or '?'} → {new_csc} (modem təsdiqi: "
                f"{preconfig_reply.strip().splitlines()[1] if len(preconfig_reply.strip().splitlines()) > 1 else preconfig_reply.strip()[:30]})")
    if got:
        return f"CSC : {old_csc or '?'} → {got} (gözlənilən {new_csc})"
    # SWATD/ACTIVATE səhv veribsə — Auto Blocker xanalarına xəbərdar et
    swatd_failed = any(c.startswith("AT+SWATD") or c.startswith("AT+ACTIVATE") for c, _ in fails)
    if swatd_failed:
        return ("CSC dəyişdirilmədi — SWATD/ACTIVATE səhv verdi. "
                "Auto Blocker aktivdirsə: Ayarlar > Təhlükəsizlik > Auto Blocker → SÖNDÜR. "
                "Diagnostik rejim (*#0*#) daxil edib 'Modem' / 'USB Settings' → 'RNDIS + DM + DIAG' seçin.")
    if fails:
        cmd, ans = fails[0]
        return (f"CSC dəyişdirilmədi — {cmd} cavab vermədi "
                f"({(ans or '[sükut]')[:60]})")
    return "Telefon ardıcıllığa cavab vermədi — CSC təsdiqlənmədi (modem qayıtmadı)"


def read_samsung_download(port: str):
    """Samsung Download (Odin) rejimində 'DVIF' informasiya sorğusu göndərib
    Model, region (SALES) və AP versiyasını (VER — bitin mənbəyi) oxuyur.
    DVIF yalnız OXUMA sorğusudur (flaş/yazma deyil — təhlükəsizdir). Cavab:
      @#MODEL=SM-A105F;UN=...;VENDOR=SAMSUNG;FWVER=a;SALES=CAU;
      VER=A105FDDS9CWB2;DID=...;TMU_TEMP=41;@#
    SALES = region kodu (CSC kimi işlənir), VER = AP → samsung_bit() bit verir.
    Tapılmasa None."""
    if not serial:
        return None
    raw = ""
    try:
        with _GatedSerial(port, baudrate=115200, timeout=1, write_timeout=3,
                          gate_wait=1.5, gate_name="AT") as ser:
            _port_acquire(port)      # bu proses tutur — "başqa proqram" sayılmasın
            time.sleep(0.1)
            ser.reset_input_buffer()
            ser.write(b"DVIF")
            time.sleep(0.35)
            raw = ser.read(4096).decode("ascii", errors="ignore")
            if "MODEL=" not in raw:
                # bəzi firmware-lər əvvəl ODIN→LOKE handshake istəyir
                ser.reset_input_buffer()
                ser.write(b"ODIN")
                time.sleep(0.25)
                ser.read(64)
                ser.write(b"DVIF")
                time.sleep(0.35)
                raw = ser.read(4096).decode("ascii", errors="ignore")
    except Exception as e:
        log_error(f"read_samsung_download({port})", e)
        log_at(port, f"[DVIF XETASI] {e}")
        return None
    finally:
        _port_release(port)

    log_at(port, f"DVIF: {raw.strip()}" if raw.strip() else "[DVIF BOS CAVAB]")
    pairs = {k.upper(): v for k, v in re.findall(r"([A-Za-z_]+)=([^;@#]*)", raw)}
    model = (pairs.get("MODEL") or "").strip().upper()
    if not model:
        return None
    sales = (pairs.get("SALES") or "").strip().upper()
    capa = (pairs.get("CAPA") or "").strip()
    info = {
        "model": model,
        "csc": sales if re.fullmatch(r"[A-Z]{3}", sales) else None,
        "ap": (pairs.get("VER") or "").strip().upper() or None,
        "android": None,
        "patch": None,
        "download": True,
        # DVIF-in digər sahələri (yalnız download rejimində):
        "storage": f"{capa} GB" if capa.isdigit() else None,
        "un": (pairs.get("UN") or "").strip() or None,
        "did": (pairs.get("DID") or "").strip() or None,
        "chip": (pairs.get("PRODUCT") or "").strip() or None,
        "prov": (pairs.get("PROV") or "").strip() or None,
    }
    return info


def read_samsung_android_version(port: str):
    """Auto Blocker DEVCONINFO-nu bloklayır, amma AT+VERSNAME-ə icazə verir:
    'AT+VERSNAME=3,2,3' → '+VERSNAME:3,16' (Android versiyası)."""
    if not serial:
        return None
    ser = None
    try:
        ser = open_samsung_port(port, timeout=1)
        time.sleep(0.2)
        # Cavab bəzi telefonlarda 3 san-dən GEC gəlir (devcon_timeout kimi) —
        # qısa gözləmədə boş qayıdır, Android versiyası heç vaxt görünmür.
        resp = _at_exchange(ser, b"AT+VERSNAME=3,2,3\r\n", wait=3.0, first_byte=2.5)
    except Exception as e:
        log_error(f"read_samsung_android_version({port})", e)
        return None
    finally:
        try:
            if ser is not None:
                ser.close()
        except Exception:
            pass
        _port_release(port)
    log_at(port, resp if resp.strip() else "[VERSNAME: BOS CAVAB]")
    m = re.search(r"\+VERSNAME:\s*3,(\d+)", resp)
    return m.group(1) if m else None


def read_samsung_extra(port: str) -> dict:
    """AT+DEVCONINFO bağlı olan (One UI 7 / Auto Blocker) telefonlarda belə,
    bir sıra AT əmrləri icazəlidir. Onlardan oxuyur:
      AT+VERSNAME=3,2,3 → Android versiyası
      AT+SERIALNO       → seriya nömrəsi (məs. R5GYA0N902P)
      AT+CGSN / AT+GSN  → IMEI (telefon icazə verərsə; bəzi modellər bloklayır)
      AT+SWVER           → firmware (AP) versiyası — buradan MODEL və BIT çıxır
    Bunlar telefon KİLİDLİ olanda belə işləyir (DEVCONINFO kilidli bağlanır).
    Qaytarır: {'model','ap','android','sn','imei','imei_locked'} — tapılmayan None."""
    out = {"model": None, "ap": None, "android": None, "sn": None,
           "imei": None, "imei_locked": False, "csc_region": None}
    if not serial:
        return out
    ser = None
    raw = {}
    try:
        # öz portumuzu qeyd edir: başqa thread "başqa proqramdadır" deməsin
        ser = open_samsung_port(port, timeout=0.2)
        # SÜRƏTLİ: bütün əmrləri bir anda göndərib cavabları BİRLİKDƏ oxuyuruq
        # (hər birini ayrıca gözləmək əvəzinə). Cavablar tag-lıdır (+VERSNAME,
        # +SERIALNO, +SWVER), ona görə sıra/gecikmə fərq etmir — hamısı parse olunur.
        try:
            ser.reset_input_buffer()
            for c in (b"AT\r\n", b"AT+VERSNAME=3,2,3\r\n", b"AT+SERIALNO\r\n",
                      b"AT+SWVER\r\n", b"AT+CGSN\r\n"):
                ser.write(c)
                ser.flush()
                time.sleep(0.12)
        except Exception:
            pass
        allresp = ""
        _start = time.time()
        _last = _start
        # 2.5 s kifayətdir: əmrlər artıq göndərilib, cavab gələndə tag-lar dərhal
        # görünür. (Əvvəl 6 s gözləyirdi — Auto Blocker-də ilk məlumat 6 s gecikirdi.)
        while time.time() - _start < 2.5:
            chunk = ser.read(512)
            if chunk:
                allresp += chunk.decode(errors="ignore")
                _last = time.time()
                # hər üç əsas tag gəldisə — bitir
                if all(t in allresp for t in ("+SWVER", "+SERIALNO", "+VERSNAME")):
                    break
            elif allresp and (time.time() - _last) > 0.8:
                break
        raw = {"all": allresp.strip()[:500]}
        mv = re.search(r"\+VERSNAME:\s*3,(\d+)", allresp)
        out["android"] = mv.group(1) if mv else None
        ms = re.search(r"\+SERIALNO:\s*\d+,([A-Z0-9]+)", allresp)
        out["sn"] = ms.group(1) if ms else None
        # SWVER: +SWVER: A346EXXU9DYF4/A346EOXE9DYF4/... → AP (1-ci seqment) və
        # CSC firmware regionu (2-ci seqment). Bu, DEVCONINFO-dan SÜRƏTLİDİR.
        msw = re.search(r"\+SWVER:\s*([A-Z0-9/]+)", allresp)
        if msw:
            segs = msw.group(1).strip().upper().split("/")
            ap = segs[0]
            out["ap"] = ap
            mm = re.match(r"([A-Z]{1,2}\d{3,4}[A-Z]?)", ap)   # S931B, A346E, A266B...
            if mm:
                out["model"] = "SM-" + mm.group(1)
            # 2-ci seqment (CSC firmware): A346E[OXE]9DYF4 → region paketi "OXE"
            if len(segs) >= 2:
                mc = re.match(r"[A-Z]{1,2}\d{3,4}[A-Z]?([A-Z]{2,3})", segs[1])
                if mc:
                    out["csc_region"] = mc.group(1)
        # IMEI yalnız CGSN icazəlidirsə (çox vaxt kilidli → PACM). Model kodundan
        # sonra gələn 15 rəqəmli ədəd (model kodu da rəqəm olduğu üçün AP-ni çıxırıq)
        up = allresp.upper()
        imei_zone = re.sub(r"\+SWVER:[^\r\n]*", "", allresp)   # SWVER-dəki rəqəmlər IMEI deyil
        mi = re.search(r"(?<!\d)(\d{15})(?!\d)", imei_zone)
        if mi and "CME" not in up and "NONE" not in up:
            out["imei"] = mi.group(1)
        if not out["imei"] and ("PACM" in up or "NOT_ALLOWED" in up or "CME ERROR" in up):
            out["imei_locked"] = True
    except Exception as e:
        log_error(f"read_samsung_extra({port})", e)
    finally:
        try:
            if ser is not None:
                ser.close()
        except Exception:
            pass
        _port_release(port)
    log_at(port, f"EXTRA: {out}  (xam: {raw})")
    return out


def samsung_bit(model: str, ap: str):
    """AP versiyasından bit simvolu: S931BXXS[C]CZH1 → 'C'.
    (Model kodundan sonra: 2 hərf region + 1 hərf tip + 1 simvol bit.)
    Yeni firmware-lərdə bit hərf (C/E/U/P...), köhnələrində binary rəqəmdir (9).
    AP çoxseqmentli ola bilər (A266BXXSCCZH3/A266BOXMCCZH3) — ilk seqment götürülür.
    Tapılmasa None (səhv dəyər yazmamaq üçün)."""
    if not model or not ap:
        return None
    code = model.upper().replace("SM-", "").strip()
    ap = ap.upper().strip().split("/")[0]
    if ap.startswith(code):
        rest = ap[len(code):]
    else:
        # Model adı AP ilə üst-üstə düşmür (SM-A266B / A266B...) — AP-nin
        # öz model prefiksini (1-2 hərf + 3-4 rəqəm + hərf) atırıq.
        m = re.match(r"^[A-Z]{1,2}\d{3,4}[A-Z]?", ap)
        rest = ap[m.end():] if m else ""
    if len(rest) < 4 or not rest[3].isalnum():
        return None
    return rest[3]


_ADB_PROPS_CACHE = {"time": 0.0, "data": {}}
_ADB_PROPS_TTL = 20.0   # saniyə — bu müddətdə təkrar çağırışlar keşdən gəlir


def oneui_display(raw):
    """Samsung One UI versiyasını oxunaqlı göstər. Samsung-un kodlaması:
    dəyər = major*10000 + minor*100 + patch → 80000 → '8.0', 60100 → '6.1',
    50101 → '5.1.1'. 6 rəqəmli dəyər (məs. 800000) → '8.0.0'. Artıq oxunaqlı
    dəyər ('8.0') olduğu kimi qaytarılır; boş → None."""
    v = str(raw or "").strip()
    if not v:
        return None
    if not v.isdigit():
        return v                    # artıq oxunaqlıdır — toxunmuruq
    n = int(v)
    if len(v) >= 6:                 # 800000 → 8.0.0
        return f"{v[0]}.{v[1]}.{v[2]}"
    if n < 10000:
        return v                    # kodlamaya uyğun deyil — xam göstər
    major, rem = n // 10000, n % 10000
    minor, patch = rem // 100, rem % 100
    return f"{major}.{minor}" + (f".{patch}" if patch else "")


def adb_samsung_props():
    """USB debugging açıq Samsung varsa, Android versiyasını və təhlükəsizlik
    yeniləməsi tarixini ADB-dən oxuyur. Nəticə qısa müddət (TTL) keşlənir —
    blok təkrar formatlananda ADB prosesi hər dəfə yenidən işə düşməsin."""
    if not ADB_EXE:
        return {}
    now = time.time()
    if now - _ADB_PROPS_CACHE["time"] < _ADB_PROPS_TTL:
        return _ADB_PROPS_CACHE["data"]
    no_window = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    result = {}
    samsung_found = False
    with _ADB_LOCK:
        try:
            out = subprocess.run([ADB_EXE, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=5, creationflags=no_window).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    # BÜTÜN prop-lar BİR çağırışda oxunur: əvvəl manufacturer,
                    # release, patch üçün 3 AYRI `adb shell getprop` ardıcıl
                    # gedirdi (hər biri ~0.3-1 s). Eyni məlumat, tək proses.
                    pr = subprocess.run([ADB_EXE, "-s", parts[0], "shell", "getprop"],
                                        capture_output=True, timeout=6,
                                        encoding="utf-8", errors="replace",
                                        creationflags=no_window).stdout
                    pmap = {k: v.strip() for k, v in
                            re.findall(r"^\[([^\]]+)\]:\s*\[(.*)\]\s*$", pr, re.M) if v.strip()}
                    if (pmap.get("ro.product.manufacturer") or "").lower() == "samsung":
                        samsung_found = True
                        result = {"android": pmap.get("ro.build.version.release"),
                                  "patch": pmap.get("ro.build.version.security_patch")}
                        try:
                            result["extras"] = adb_extras(parts[0], pmap)
                            result["abi"] = pmap.get("ro.product.cpu.abi")
                            # One UI / CPU / seriya — HƏMİN toplu getprop-dan gəlir
                            # (əlavə ADB sorğusu yoxdur, TTL keşi ilə birlikdə).
                            result["oneui"] = oneui_display(
                                pmap.get("ro.build.version.oneui")
                                or pmap.get("ro.build.version.sem")
                                or pmap.get("ro.build.version.semversion")
                                or pmap.get("ro.build.version.oneui_ext"))
                            # Yeni Samsung-larda çip adı ro.product.board-dadır
                            # (ro.hardware generic ola bilər) — kiçik hərfle, olduğu kimi.
                            result["cpu"] = chip_from_props(pmap)
                            sn_adb = (pmap.get("ro.serialno") or "").strip()
                            result["serial"] = (sn_adb if sn_adb
                                                and sn_adb.lower() != "unknown" else None)
                        except Exception as e:
                            log_error("adb_samsung_extras", e)
                        break
        except Exception:
            pass
        # Serveri yalnız Samsung ADB ilə oxunanda buraxırıq; Xiaomi kimi digər
        # telefonların ADB oxuması bu serverə görə gecikməsin
        if samsung_found:
            adb_release()
    _ADB_PROPS_CACHE["time"] = now
    _ADB_PROPS_CACHE["data"] = result
    return result


def samsung_codename(model: str):
    """Samsung model kodundan codename (SM-S901B → dm3q). Google cihaz
    bazasından; tapılmasa None — o zaman sətir göstərilmir (uydurulmur)."""
    if not model:
        return None
    try:
        hit = model_lookup(model)
    except Exception:
        return None
    return (hit[2] or None) if hit else None


# --- Cihaz üzrə SON YAXŞI OXUMA keşi (DB/samsung_last.json) ---------------
# Mənbə (AT/ADB) bir dəfə səssiz qalanda blok boş qalmasın; həm də ilk boya
# keşdən DƏRHAL çəkilir (ADB/AT gözlənilmir).
_SAMSUNG_LAST = None
_SAMSUNG_LAST_LOCK = threading.Lock()


def _samsung_last_path():
    return os.path.join(_db_dir(), "samsung_last.json")


def _samsung_last_load():
    global _SAMSUNG_LAST
    with _SAMSUNG_LAST_LOCK:
        if _SAMSUNG_LAST is None:
            try:
                import json
                with open(_samsung_last_path(), encoding="utf-8") as f:
                    d = json.load(f)
                _SAMSUNG_LAST = d if isinstance(d, dict) else {}
            except Exception:
                _SAMSUNG_LAST = {}
        return _SAMSUNG_LAST


def samsung_cached_fields(model):
    """Bu model üçün son yaxşı oxunan sahələr (boş dict — keş yoxdur)."""
    if not model:
        return {}
    return dict(_samsung_last_load().get((model or "").upper()) or {})


def _samsung_cache_save(model, fields):
    """Keşi yenilə — YALNIZ boş olmayan dəyərlər yazılır, fayl dəyişməyibsə
    yazılmır (hər render-də disk yazısı olmasın)."""
    if not model:
        return
    data = _samsung_last_load()
    key = (model or "").upper()
    rec = dict(data.get(key) or {})
    changed = False
    for k, v in (fields or {}).items():
        if v and str(v) != "—" and rec.get(k) != v:
            rec[k] = v
            changed = True
    if not changed:
        return
    data[key] = rec
    try:
        import json
        tmp = _samsung_last_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _samsung_last_path())
    except Exception:
        pass


def format_samsung_block(info: dict, with_adb: bool = True) -> str:
    """Cihaz bloku — YALNIZ real sahələr, sabit sıra, BOŞ SƏTİR YOXDUR:
        Model
        Codename
        Android version
        OneUI version
        IMEI
        IMEI 2
        Bit
        CSC
        Bootloader
    Dəyəri olmayan sətir heç vaxt yazılmır (əvvəl "Lock status : —",
    "Country : —", "FRP : —" kimi sətirlər görünüb 20-30 s sonra dolurdu).
    Birləşmə qaydası: BOŞ/mənfi dəyər real dəyəri ƏVƏZ ETMİR —
    AT/DEVCONINFO → ADB → bu cihazın son yaxşı oxuması (keş).
    IMEI yalnız 15 rəqəm + Luhn keçərsə qəbul olunur.
    """
    model = (info.get("model") or "").upper()
    cache = samsung_cached_fields(model)

    def pick(*vals, luhn=False):
        for v in vals:
            if not v:
                continue
            v = str(v).strip()
            if not v or v == "—" or v.lower() in ("none", "unknown", "null"):
                continue
            if luhn and not (re.fullmatch(r"\d{15}", v) and _luhn_ok(v)):
                continue          # yoxlama rəqəmi səhvdir → dəyər sayılmır
            return v
        return None

    adb = adb_samsung_props() if with_adb else {}
    extras = adb.get("extras") or {}

    ap = pick(info.get("ap"), cache.get("ap"))
    bl = pick(info.get("bl"), cache.get("bl"))
    cp = pick(info.get("cp"), cache.get("cp"))
    csc_ver = pick(info.get("csc_ver"), cache.get("csc_ver"))
    csc = pick(info.get("csc"), cache.get("csc"))
    android = pick(info.get("android"), adb.get("android"), cache.get("android"))
    oneui = pick(info.get("oneui"), adb.get("oneui"), cache.get("oneui"))
    sn = pick(info.get("sn"), adb.get("serial"), cache.get("sn"))
    patch = pick(info.get("patch"), adb.get("patch"), cache.get("patch"))
    # IMEI: yalnız Luhn-dan keçən 15 rəqəm. AT dəyəri üstündür, boş ADB dəyəri
    # onu ƏVƏZ ETMİR (ADB bağlı olanda IMEI itməsinin qarşısı buradadır).
    imei = pick(info.get("imei"), extras.get("imei"), cache.get("imei"), luhn=True)
    imei2 = pick(info.get("imei2"), extras.get("imei2"), cache.get("imei2"), luhn=True)
    bootloader = pick(extras.get("bootloader"), cache.get("bootloader"))
    frp = pick(info.get("frp"), extras.get("frp"))
    cpu = pick(info.get("cpu"), adb.get("cpu"), cache.get("cpu"))
    storage = pick(info.get("storage"), extras.get("storage"), cache.get("storage"))
    cn = samsung_codename(model) or cache.get("codename")
    # Bit: firmware-in (AP versiyasının) binary/bit hərfi — ADB-dən DEYİL.
    bit = samsung_bit(model, ap) if ap else None

    market = samsung_marketing_name(model)
    short = market.replace("Galaxy ", "") if market else ""
    model_line = (f"Model : {model} (Samsung {short})" if short
                  else (f"Model : {model}" if model else None))

    # ✔ yalnız 15 rəqəm + Luhn keçəndə (pick(..., luhn=True) başqa dəyəri buraxmır).
    imei_line = None
    if imei:
        imei_line = (f"IMEI 1 : {imei} ✔" if imei2 else f"IMEI : {imei} ✔")
    # Əsas sahələr (Ətraflı bağlı görünənlər) + Ətraflı (açılanda).
    lines = [
        model_line,
        f"Codename : {cn}" if cn else None,
        f"Android version : {android}" if android else None,
        f"OneUI version : {oneui}" if oneui else None,
        imei_line,
        f"IMEI 2 : {imei2} ✔" if imei2 else None,
        f"Bit : {bit}" if bit else None,
        f"CSC : {csc}" if csc else None,
        f"Bootloader : {bootloader}" if bootloader else None,
        f"FRP : {frp}" if frp else None,
        f"Root : {extras.get('root')}" if extras.get("root") else None,
        # --- Ətraflı ▾ ---
        f"SN : {sn}" if sn else None,
        f"AP version : {ap}" if ap else None,
        f"BL version : {bl}" if bl else None,
        f"CP version : {cp}" if cp else None,
        f"CSC version : {csc_ver}" if csc_ver else None,
        f"Batareya : {extras.get('battery')}" if extras.get("battery") else None,
        f"Patch : {patch}" if patch else None,
        f"CPU : {cpu}" if cpu else None,
        f"RAM : {extras.get('ram')}" if extras.get("ram") else None,
        f"Yaddaş : {storage}" if storage else None,
        f"SIM : {extras.get('sim')}" if extras.get("sim") else None,
        f"Wi-Fi MAC : {extras.get('wifi_mac')}" if extras.get("wifi_mac") else None,
        f"BT MAC : {extras.get('bt_mac')}" if extras.get("bt_mac") else None,
        f"USB sürəti : {extras.get('usb_speed')}" if extras.get("usb_speed") else None,
        f"Touch Panel : {extras.get('touch')}" if extras.get("touch") else None,
        f"Wi-Fi/BT : {extras.get('radios')}" if extras.get("radios") else None,
        f"Verified boot : {extras.get('vboot')}" if extras.get("vboot") else None,
        f"Sensor : {extras.get('sensors')}" if extras.get("sensors") else None,
        f"Casus proqram : {extras.get('spy')}" if extras.get("spy") else None,
    ]
    # Blokda göstərilməyən qeydlər loga yazılır (sətir kimi çıxmır).
    for _lbl, _val in (("Root", extras.get("root")), ("Şarj", extras.get("charge")),
                       ("IMEI yoxlaması", extras.get("imei_warn")),
                       ("Yaddaş çipi", info.get("chip")), ("Device ID", info.get("did")),
                       ("Qeyd", info.get("note"))):
        if _val:
            log_note(sn or model or "Samsung", f"{_lbl}: {_val}")
    _samsung_cache_save(model, {"codename": cn, "ap": ap, "bl": bl, "cp": cp,
                                "csc_ver": csc_ver, "csc": csc, "android": android,
                                "oneui": oneui, "sn": sn, "patch": patch,
                                "imei": imei, "imei2": imei2,
                                "bootloader": bootloader})
    return "\n".join(line for line in lines if line)


# ---------------------------------------------------------------------
# ARXA PLAN: WMI İZLƏMƏ
# ---------------------------------------------------------------------

class DeviceWatcher(threading.Thread):
    def __init__(self, on_detect, on_status, on_remove):
        super().__init__(daemon=True)
        self.on_detect = on_detect
        self.on_status = on_status
        self.on_remove = on_remove
        self.running = True
        self._current = {}
        self._samsung_ids = set()
        self._samsung_fallback = None
        self._samsung_busy = False
        # Hər yeni Samsung cihazı nəsli artırır; oxuma bitəndə nəsil dəyişibsə
        # (oxuyarkən başqa telefon qoşulub) yenidən oxunur
        self._samsung_gen = 0
        self._samsung_done_gen = 0
        # Gözətçi: oxuma yarımçıq qaldısa (port başqa proqramda, cavab gecikdi,
        # CSC/Android gəlmədi) 10 s sonra özü yenidən oxuyur — ən çox 6 dəfə
        self._samsung_workers = 0
        self._samsung_incomplete = False
        self._samsung_done_at = 0.0
        self._samsung_autoretry = 0
        self._samsung_wlock = threading.Lock()
        self._groups = {}   # 'chip:...' açarı → cihaz id-ləri
        self._phone_ids = {}       # marka qrupu → USB cihaz id-ləri
        self._phone_coded = set()  # model kodu tapılmış qruplar
        self._phone_mtp_ids = {}   # marka qrupu → MTP (adı ilə görünən) cihaz id-ləri
        self._phone_models = {}    # marka qrupu → son göstərilən model adı
        self._last_status = None

    def _set_status(self, msg):
        if msg != self._last_status:
            self._last_status = msg
            self.on_status(msg)

    def run(self):
        # WMI/COM hər thread-də ayrıca inisializasiya olunmalıdır,
        # yoxsa exe halında (PyInstaller) tez-tez sükutla dayanır.
        import pythoncom
        try:
            pythoncom.CoInitialize()
            c = wmi.WMI()
            # Proqram açılanda artıq qoşulu olan telefonlar da göstərilsin
            # (EXE Windows-la birlikdə açılır, telefon artıq taxılı ola bilər)
            known = {}
            initial = True

            last_snapshot, last_full = None, 0.0
            while self.running:
                try:
                    # WMI sorğusu bahalıdır (WMI Provider Host CPU-su). Yalnız ilk
                    # dövrədə, cihaz siyahısı dəyişəndə (sonrakı 15 s sıx) və hər
                    # 30 s ehtiyat üçün sorğu et; qalan vaxt əvvəlki nəticə işlənir.
                    # (Əvvəl tanış VID siyahısına baxırdı — siyahıda olmayan markalar
                    # görünmürdü, ilk dövrə boş keçdiyi üçün kompüterin öz COM
                    # portları da "Naməlum cihaz" kimi çıxa bilərdi.)
                    if (last_snapshot is None
                            or (devices_changed_within(15)
                                and time.time() - last_full > 0.5)
                            or time.time() - last_full > 30):
                        current = self._snapshot(c)
                        last_snapshot, last_full = current, time.time()
                    else:
                        current = last_snapshot
                except Exception:
                    time.sleep(0.6)
                    continue

                # Hər dövr ayrıca try: bir cihazda gözlənilməz xəta bütün
                # izləyicini (və bütün telefon tanımanı) dayandırmasın
                try:
                    new_ids = set(current.keys()) - set(known.keys())
                    removed_ids = set(known.keys()) - set(current.keys())

                    self._current = current

                    for dev_id in removed_ids:
                        self.on_remove(dev_id)
                        for gkey, gids in list(self._groups.items()):
                            if dev_id in gids:
                                gids.discard(dev_id)
                                if not gids:
                                    del self._groups[gkey]
                                    self.on_remove(gkey)
                        if dev_id in self._samsung_ids:
                            self._samsung_ids.discard(dev_id)
                            if not self._samsung_ids:
                                # Samsung tam çıxarıldı → birləşdirilmiş sətri sil
                                self._samsung_fallback = None
                                self.on_remove(SAMSUNG_KEY)
                        for group, ids in list(self._phone_ids.items()):
                            if dev_id in ids:
                                ids.discard(dev_id)
                                mtp_ids = self._phone_mtp_ids.get(group, set())
                                was_mtp = bool(mtp_ids)
                                mtp_ids.discard(dev_id)
                                if not ids:
                                    # bu markanın USB cihazı qalmadı
                                    del self._phone_ids[group]
                                    self._phone_coded.discard(group)
                                    self._phone_mtp_ids.pop(group, None)
                                    self._phone_models.pop(group, None)
                                    phone_drop(self.on_detect, self.on_remove, group, usb=True)
                                elif was_mtp and not mtp_ids:
                                    # MTP söndürüldü, telefon başqa USB rejimində qalır
                                    phone_publish(self.on_detect, group,
                                                  usb_model=self._phone_models.get(group), usb_mode="USB")

                    for dev_id in new_ids:
                        name, extra = current[dev_id]

                        result = classify(name, extra, dev_id)
                        if initial and result and result.startswith("Naməlum"):
                            # Başlanğıcda kompüterin öz COM portlarını göstərmə
                            continue
                        if not result and not ADB_EXE \
                                and "sideload" in f"{name} {extra}".lower():
                            # adb.exe yoxdursa, heç olmasa rejimi göstərək
                            who = "Xiaomi" if "VID_2717" in dev_id.upper() else "Android"
                            result = f"{who} — Mi Assistant / sideload rejimi"

                        # iPhone Recovery / DFU rejimi (Apple xidməti bu rejimdə
                        # məlumat vermir). Windows iBoot-un USB seriya sətrini
                        # identifikatora yazır: ..._CPID:8000_..._ECID:..._SRNM:[FK2V...]
                        did = dev_id.upper()
                        if "VID_05AC" in did and ("PID_1281" in did or "PID_1227" in did):
                            if "&MI_" not in did:   # interfeyslər yox, yalnız əsas cihaz
                                self.on_detect(dev_id, format_phone_block("Apple", None, iphone_recovery_info(did)), name)
                            continue

                        # Samsung Exynos BootROM / Secure Download rejimi:
                        # VID_04E8 & PID_1234. COM port deyil, xam USB cihazdır; handshake
                        # gəlməsə çip bir neçə saniyədə sıfırlanır (port "gəlib-gedir").
                        # Çip adı cihazın adındadır (məs. "Exynos7885").
                        if "VID_04E8" in did and "PID_1234" in did:
                            chip = name.strip() if name and "exynos" in name.lower() else "Exynos"
                            self.on_detect(dev_id,
                                           f"Samsung Exynos — {chip}\n(BootROM / yükləmə rejimi)",
                                           name)
                            continue

                        # Qualcomm / MediaTek / Spreadtrum: eyni rejim bir dəfə, yalnız adla
                        if result in CHIP_LABELS:
                            gkey = f"chip:{result}"
                            self._groups.setdefault(gkey, set()).add(dev_id)
                            self.on_detect(gkey, result, name)
                            continue

                        # Samsung: bütün Samsung sətirləri (composite, modem, MTP)
                        # tək bir səliqəli blokda birləşdirilir
                        if result and result.startswith("Samsung —"):
                            if dev_id not in self._samsung_ids:
                                self._samsung_ids.add(dev_id)
                                self._samsung_gen += 1   # yeni cihaz → yenidən oxu
                                self._samsung_autoretry = 0
                            if "SM-" in result or not self._samsung_fallback:
                                self._samsung_fallback = result
                            continue

                        # Digər markalar (Xiaomi, Huawei/Honor, Oppo, Realme, Vivo...):
                        # markaya görə tək səliqəli blok; ADB/Fastboot eyni bloku
                        # dəqiq məlumatla yeniləyir
                        ident = phone_identity(name, extra) if result else None
                        # "HUAWEI USB COM 1.0 (COM5)" — diaqnostik seriya port, MTP deyil
                        is_com = bool(re.search(r"\(COM\d+\)", name or ""))
                        usb_mode = "COM" if is_com else "MTP"
                        usb_extra = None
                        if not ident:
                            # Ad "USB Composite Device" kimi ümumidirsə (telefon MIDI,
                            # yalnız şarj və ya PTP rejimində) — cihazın öz adından
                            ident = phone_by_vid(dev_id)
                            usb_mode = "USB"
                        if not ident:
                            # Model heç yerdə yoxdur ("SM6375-QRD", VID 18D1) —
                            # marka, çip və SN birbaşa cihazdan
                            plat = phone_by_platform(dev_id)
                            if plat:
                                ident = plat[:2]
                                usb_extra, usb_mode = plat[2], plat[3]
                        if ident and ident[0] != "Samsung":
                            group, usb_model = ident
                            self._phone_ids.setdefault(group, set()).add(dev_id)
                            if usb_mode == "MTP":
                                self._phone_mtp_ids.setdefault(group, set()).add(dev_id)
                            # Telefonun hər hansı hissəsi MTP-dədirsə — rejim MTP
                            # (Windows telefonu bir neçə cihaz kimi göstərir; ad yerinə
                            # kod yazılmış hissə rejimi "USB"-yə dəyişməməlidir)
                            usb_mode = "MTP" if self._phone_mtp_ids.get(group) else (
                                "COM" if is_com else
                                usb_mode if usb_mode in ("MIDI", "PTP") else "USB")
                            # Daha dolğun ad qalsın: "HONOR X6c (NIC-LX1)" sonradan gələn
                            # "HONOR X6c" ilə əvəz olunmasın (Windows sırası fərqli olur)
                            prev = self._phone_models.get(group)
                            # Marketinq adı ("HUAWEI nova 9") + çılpaq kod ("NAM-LX9") →
                            # "HUAWEI nova 9 (NAM-LX9)". Huawei/Honor kodları Google
                            # bazasında olmur, ona görə ad itirdi — indi ikisi birləşir.
                            if prev and prev != usb_model \
                                    and usb_model.upper() not in prev.upper() \
                                    and prev.upper() not in usb_model.upper():
                                p_named = bool(brand_group(prev))
                                n_named = bool(brand_group(usb_model))
                                if p_named and not n_named:
                                    # Kod deyil ("Note 9 Pro") → mötərizəyə salma, daha
                                    # uzun adı saxla ki, uydurma "Kod" sətri yaranmasın
                                    usb_model = (f"{prev} ({usb_model})"
                                                 if _looks_like_code(usb_model)
                                                 else (prev if len(prev) >= len(usb_model) else usb_model))
                                elif n_named and not p_named:
                                    usb_model = (f"{usb_model} ({prev})"
                                                 if _looks_like_code(prev)
                                                 else (usb_model if len(usb_model) >= len(prev) else prev))
                            if prev and usb_model.lower() in prev.lower():
                                usb_model = prev
                            # Model kodu (CPH2179) adi addan dəqiqdir — ona üstünlük
                            coded = any(b == group and p.search(usb_model) for b, p in MODEL_PATTERNS)
                            if coded or group not in self._phone_coded:
                                if coded:
                                    self._phone_coded.add(group)
                                self._phone_models[group] = usb_model
                                phone_publish(self.on_detect, group, usb_model=usb_model,
                                              usb_mode=usb_mode, usb_extra=usb_extra)
                            else:
                                # model dəyişmir, amma rejim dəyişə bilər (MTP açıldı)
                                phone_publish(self.on_detect, group,
                                              usb_model=self._phone_models.get(group),
                                              usb_mode=usb_mode, usb_extra=usb_extra)
                            continue

                        if result:
                            self.on_detect(dev_id, result, name)

                    # Oxunmamış Samsung varsa və oxuma getmirsə — başlat. Bu yoxlama
                    # hər dövrdə olur ki, oxuma vaxtı qoşulan telefon da itməsin.
                    if self._samsung_ids and not self._samsung_busy \
                            and self._samsung_done_gen != self._samsung_gen:
                        self._samsung_busy = True
                        threading.Thread(target=self._read_samsung,
                                         args=(self._samsung_gen,), daemon=True).start()
                    elif (self._samsung_ids and not self._samsung_busy
                          and self._samsung_workers == 0 and self._samsung_incomplete
                          and self._samsung_autoretry < 6
                          and time.time() - self._samsung_done_at > 10):
                        self._samsung_autoretry += 1
                        self._samsung_gen += 1
                        log_at("GOZETCI", f"Samsung yarimciq oxundu - avtomatik tekrar #{self._samsung_autoretry}")

                    known = current
                    initial = False
                except Exception as e:
                    log_error("DeviceWatcher.loop", e)
                    known = current   # problemli dəyişikliyi təkrar-təkrar işləmə
                    initial = False
                self._set_status("")   # telefon sayını App özü hesablayır (ekrandakı bloklardan)
                time.sleep(0.15 if usb_hot(12) else 0.6)   # telefon teze taxilibsa suretli dovru
        except Exception as e:
            log_error("DeviceWatcher", e)
            self._set_status("USB: xəta")
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def _find_samsung_ports(self):
        ports = list_samsung_ports()
        if ports:
            return ports
        # ehtiyat: adda "(COMxx)" yazılıbsa
        for name, _extra in list(self._current.values()):
            low = name.lower()
            m = COM_PATTERN.search(name)
            if m and any(k in low for k in SAMSUNG_AT_PORT_KEYWORDS):
                return [(f"COM{m.group(1)}", None)]
        return []

    def _fallback_model_block(self):
        """WMI adından SM-... kodu tapılıbsa blok qaytarır. Cihaz əvvəl oxunubsa
        KEŞDƏN doldurulur — ilk boya dərhal olur, AT/ADB sonra tamamlayır."""
        mm = re.search(r"SM-[A-Z0-9]+", self._samsung_fallback or "")
        if not mm:
            return None
        model = mm.group(0).upper()
        info = {"model": model}
        info.update(samsung_cached_fields(model))
        return format_samsung_block(info, with_adb=False)

    def force_recheck(self):
        """'Yenilə' düyməsi: Samsung AT oxuması (CSC/Android/Patch) 30 saniyəlik
        pəncərədən sonra dayanıb qalmışdısa, nəsli artırıb yenidən başladır."""
        if self._samsung_ids:
            self._samsung_autoretry = 0
            self._samsung_gen += 1

    def _read_samsung(self, gen):
        """Samsung modem portlarını oxuyur. BİR NEÇƏ Samsung telefon eyni anda
        qoşula bilər — hər modem portu ayrı telefondur; HAMISINI oxuyub tək
        blokda (boş sətirlə ayrılmış) göstəririk. Hər port üçün DEVCONINFO tam
        məlumatı (Model/CSC/IMEI/SN/Bit) verir; MTP yalnız tək telefon üçün
        ehtiyatdır."""
        self._samsung_incomplete = True     # tam oxunduğu təsdiqlənənə qədər
        try:
            # Download (Odin) rejimi — MTP yoxdur, DVIF ilə oxunur
            ports = self._find_samsung_ports()
            log_at("PORT-SIYAHISI", f"tapilan samsung portlari: {ports}")
            dl_ports = [p for p, pid in ports if pid == SAMSUNG_DOWNLOAD_PID]
            if dl_ports:
                d = read_samsung_download(dl_ports[0])
                self._samsung_incomplete = not d
                self.on_detect(SAMSUNG_KEY,
                               format_samsung_block(d, with_adb=False) if d else "Samsung Download rejimi",
                               "samsung")
                return

            # NORMAL rejim: əsas məlumat MTP-dən (Model/AP→Bit/Patch/marketinq) —
            # dərhal, kilidsiz. REGION (CSC) isə AT+DEVCONINFO-dan əlavə olunur
            # (yalnız o verir). MTP-ni DƏRHAL göstəririk (ADB gözləmədən), CSC
            # gələndə yeniləyirik.
            _ADB_PROPS_CACHE["time"] = 0.0   # yeni telefon — köhnə ADB keşi işlənməsin
            t0 = time.perf_counter()
            # İLK BOYA DƏRHAL: WMI-dən model kodu məlumdursa keşdən (0 ms) çəkilir,
            # MTP/AT/ADB sonra tamamlayır. Əvvəl ekran 3 s boş qalırdı.
            fb = self._fallback_model_block()
            if fb:
                self.on_detect(SAMSUNG_KEY, fb, "samsung")
                log_at("SURET", f"ilk boya (kes) {time.perf_counter() - t0:.2f} s")
            wpd_dump_async()      # WPD xassə sənədi (DB/wpd_dump_*.txt) — fon
            phones = []
            deadline = time.time() + 1.2     # MTP adətən 0.2-0.8 s-də hazır olur
            while time.time() < deadline and self.running and self._samsung_ids:
                phones = read_samsung_mtp_all()
                if phones:
                    log_at("MTP", f"mtp telefonlar: {phones}")
                    # SÜRƏTLİ ilk blok: Model + Bit + Patch AP-dən — adb.exe
                    # axtarışı (1-5 s) gözlənilmir. ADB əlavələri fon thread-ində.
                    self.on_detect(SAMSUNG_KEY,
                                   "\n\n".join(format_samsung_block(m, with_adb=False)
                                               for m in phones),
                                   "samsung")
                    log_at("SURET", f"MTP + ilk tam blok {time.perf_counter() - t0:.2f} s")
                    break
                time.sleep(0.1)

            if not phones:
                # MTP yoxdur (yalnız şarj / ekran bağlı) — AT ilə dərhal oxu.
                # Əvvəl burada heç nə oxunmurdu, yalnız "Samsung telefon tapıldı"
                # görünürdü; indi DEVCONINFO gələn kimi Model/CSC/Bit görünür.
                at_ports = [p for p, _pid in self._find_samsung_ports()
                            if _pid != SAMSUNG_DOWNLOAD_PID]
                if at_ports:
                    def at_only():
                        got = []
                        try:
                            for p in at_ports:
                                # REGRESSION: burada `and r.get("model")` qapısı vardı —
                                # DEVCONINFO MN(...) verməyəndə (və ya yalnız CSC/IMEI/AP
                                # gələndə) heç nə göstərilmir, blok "Model"də dayanırdı.
                                # Qapı silindi: hər hansı HƏQİQİ sahə gəlsə qəbul olunur.
                                r = samsung_at_full(p)
                                if isinstance(r, dict) and any(
                                        r.get(k) for k in ("model", "csc", "ap",
                                                           "imei", "sn", "bl")):
                                    got.append(r)      # hər telefon → öz Bit-i
                                    if r.get("csc"):
                                        self._samsung_incomplete = False
                                    self.on_detect(SAMSUNG_KEY,
                                                   "\n\n".join(format_samsung_block(x)
                                                               for x in got),
                                                   "samsung")
                        except Exception as ex:
                            log_error("samsung_at_only", ex)
                    threading.Thread(target=at_only, daemon=True).start()
                elif self._samsung_ids:
                    self.on_detect(SAMSUNG_KEY,
                                   self._fallback_model_block() or "Samsung telefon tapıldı",
                                   "samsung")
                return

            # REGION: hər modem portunu paralel oxu. ƏVVƏL AT+SWVER (sürətli,
            # kilidlidə də işləyir) → region paketi (OXE/OXM). SONRA DEVCONINFO
            # (ekran açıq) → dəqiq CSC (SEK). Nəticə model-ə görə uyğunlaşdırılır.
            modem_ports = [p for p, _pid in self._find_samsung_ports()
                           if _pid != SAMSUNG_DOWNLOAD_PID]
            # Cavab verən port (əks-səda verən portun yerinə) birinci oxunur
            chosen = samsung_active_port()
            if chosen and chosen not in modem_ports:
                modem_ports = [chosen] + modem_ports
            devcon_by_model = {}    # model -> tam DEVCONINFO dict (csc, imei, lock)
            extra_by_model = {}     # model -> {region, android, sn} (SWVER/VERSNAME/SERIALNO)
            lock = threading.Lock()

            # ADB əlavələri (SIM, batareya, IMEI 2...) fon thread-ində — ilk blok
            # artıq ekrandadır, bu yalnız onu tamamlayır (UI bloklanmır).
            def adb_enrich():
                try:
                    self.on_detect(SAMSUNG_KEY,
                                   "\n\n".join(format_samsung_block(m) for m in phones),
                                   "samsung")
                except Exception as ex:
                    log_error("samsung_adb_enrich", ex)
            threading.Thread(target=adb_enrich, daemon=True).start()

            def republish():
                with lock:
                    for m in phones:
                        mk = (m.get("model") or "").upper()
                        ex = extra_by_model.get(mk) or {}
                        if ex.get("ap") and not m.get("ap"):
                            m["ap"] = ex["ap"]      # AP → Bit (Auto Blocker-da belə)
                        if ex.get("android") and not m.get("android"):
                            m["android"] = ex["android"]
                        if ex.get("sn") and not m.get("sn"):
                            m["sn"] = ex["sn"]
                        dc = devcon_by_model.get(mk) or {}
                        if dc.get("csc"):
                            m["csc"] = dc["csc"]
                        elif ex.get("csc_region"):
                            m["csc_region"] = ex["csc_region"]
                        # AT-dən gələn bütün yeni sahələr (yalnız boş olanlar doldurulur)
                        for k in ("imei", "imei2", "bl", "cp", "csc_ver"):
                            if dc.get(k) and not m.get(k):
                                m[k] = dc[k]
                        # AT-nin AP-si MTP-ninkindən tamdır (G980FXXSNHYB1 > G980F...) —
                        # daha uzun olanı saxla ki, Bit düzgün hesablansın.
                        if dc.get("ap") and len(dc["ap"]) > len(m.get("ap") or ""):
                            m["ap"] = dc["ap"]
                        # DEVCONINFO + VERSNAME-dən gələn Android/patch/SN əvvəl atılırdı
                        for k in ("android", "patch", "sn"):
                            if dc.get(k) and not m.get(k):
                                m[k] = dc[k]
                    self._samsung_incomplete = any(
                        not m.get("csc") or not m.get("android") for m in phones)
                self.on_detect(SAMSUNG_KEY,
                               "\n\n".join(format_samsung_block(m) for m in phones),
                               "samsung")

            def csc_worker(p):
                # SamFW kimi: ƏVVƏL AT+DEVCONINFO — ekran açıq olanda ~1 san-ə
                # HAMISINI birdən verir (Model/CSC/IMEI/SN/Bit/Lock). Android üçün
                # əlavə AT+VERSNAME. Ekran bağlı olub DEVCONINFO gəlməsə, SWVER/
                # VERSNAME-dən qismən (region/android) göstərib təkrar yoxlayırıq.
                did_extra = False
                busy_tries = 0
                end = time.time() + 8      # 30 s → 8 s (Yenilə gecikməsin)
                while time.time() < end and self.running \
                        and self._samsung_ids and self._samsung_gen == gen:
                    # MTP-yə müraciət telefonun ekranını OYADIR (~2 san) — həmin
                    # pəncərədə DEVCONINFO cavab verir (kilidli telefonda belə).
                    # MTP yenicə oxunubsa təkrar oyatma lazım deyil (2 s qənaət).
                    if time.time() - _samsung_mtp_cache.get("time", 0.0) > 2.0:
                        read_samsung_mtp()
                    # TAM oxuma (SamFW ardıcıllığı) — ADB-nin heç bir rolu yoxdur
                    r = samsung_at_full(p, model_hint=next(
                        (m.get("model") for m in phones if m.get("model")), None))
                    if port_is_busy(p):
                        # Bura yalnız portu HƏQİQƏTƏN başqa proqram tutanda
                        # düşürük — öz handle-ımız və köhnə işarələr sayılmır.
                        busy_tries += 1
                        if busy_tries >= 3:
                            with lock:
                                for m in phones:
                                    if not m.get("csc"):
                                        who = port_holder_name(p)
                                        if who is None:
                                            m["note"] = (f"{p} hazırda bu proqramın öz "
                                                         "oxumasındadır — bir az sonra Yenilə basın")
                                        else:
                                            m["note"] = (f"{p} başqa proqramdadır ({who}) "
                                                         f"— {p}-i tutan proqramı bağlayıb Yenilə basın")
                            republish()
                            return
                        time.sleep(0.35)
                        continue
                    # ƏVVƏL burada yalnız `r.get("csc")` olan cavab qəbul edilirdi →
                    # CSC gəlmədikdə model/AP/IMEI/SN də atılırdı (blok "Model"də
                    # qalırdı). İndi qismən cavab da qəbul olunur.
                    if isinstance(r, dict) and any(
                            r.get(k) for k in ("csc", "ap", "bl", "imei", "model")):
                        with lock:
                            devcon_by_model[(r.get("model") or "").upper()] = r
                        log_at(p, "AT-TAM cevab veren emrler: "
                               + ", ".join(r.get("answered") or []))
                        republish()      # CSC/Bit/IMEI DƏRHAL görünsün
                        if not r.get("android"):
                            # +VERSNAME cavabı 1-3 s gələ bilər — onu gözləmək
                            # CSC-ni gecikdirdiyi üçün ayrıca thread-də oxunur
                            def android_fill(port=p, rec=r):
                                a = read_samsung_android_version(port)
                                if a:
                                    rec["android"] = a
                                    republish()
                            threading.Thread(target=android_fill, daemon=True).start()
                        return
                    # DEVCONINFO gəlmədi (ekran bağlı) — qismən (bir dəfə) + təkrar
                    if not did_extra:
                        did_extra = True
                        ex = read_samsung_extra(p)
                        mk = (ex.get("model") or "").upper()
                        if mk and (ex.get("csc_region") or ex.get("android") or ex.get("sn")):
                            with lock:
                                extra_by_model[mk] = ex
                            republish()
                    time.sleep(0.35)

            def run_worker(p):
                try:
                    csc_worker(p)
                except Exception as e:
                    log_error("csc_worker", e)
                finally:
                    with self._samsung_wlock:
                        self._samsung_workers -= 1
                        self._samsung_done_at = time.time()

            with self._samsung_wlock:
                self._samsung_workers += len(modem_ports)
            for p in modem_ports:
                threading.Thread(target=run_worker, args=(p,), daemon=True).start()
        except Exception as e:
            log_error("_read_samsung", e)
        finally:
            self._samsung_done_at = time.time()
            self._samsung_done_gen = gen
            self._samsung_busy = False

    # Telefonla əlaqəli cihazlar demək olar həmişə bu siniflərdən birinə
    # düşür. Bütün PnP cihazlarını (yüzlərlə — printer, şəbəkə kartı və s.)
    # hər dəfə skan etmək yerinə, yalnız bunları soruşuruq — sorğu çox
    # sürətlənir və Qualcomm/MTK/SPD portları kimi tez dəyişən cihazlar
    # demək olar dərhal görünür.
    # Əvvəlki versiyada yalnız bir neçə PNPClass-ı soruşurdum — Xiaomi kimi
    # bəzi telefonlar başqa sinifdə (məs. "Android Phone", "USBDevice")
    # göründüyündən tanınmırdı. İndi cihazın DeviceID-sinə baxırıq: bütün
    # USB cihazları ("USB\\...") və MTP/WPD cihazları ("SWD\\WPDBUSENUM...")
    # həmişə tutulur, üstəlik COM port və modem sinifləri də. Daxili avadanlıq
    # (PCI, ACPI, HID və s.) yenə də skan edilmir, ona görə sorğu sürətli qalır.
    WQL = (
        "SELECT Name, DeviceID, Description, Caption FROM Win32_PnPEntity "
        "WHERE DeviceID LIKE 'USB\\%' "
        "OR DeviceID LIKE 'SWD\\WPDBUSENUM%' "
        "OR PNPClass = 'Ports' OR PNPClass = 'Modem' OR PNPClass = 'WPD' "
        "OR PNPClass = 'AndroidUsbDeviceClass'"
    )

    def _query_items(self, c):
        try:
            return c.query(self.WQL)
        except Exception as e:
            # Sorğu alınmasa, ehtiyat kimi hamısını skan et (yavaş, amma tapır)
            log_error("DeviceWatcher.WQL", e)
            return c.Win32_PnPEntity()

    def _snapshot(self, c):
        devices = {}
        for item in self._query_items(c):
            if not item.Name:
                continue
            extra_bits = []
            try:
                if item.Description and item.Description != item.Name:
                    extra_bits.append(item.Description)
            except Exception:
                pass
            try:
                if item.Caption and item.Caption != item.Name:
                    extra_bits.append(item.Caption)
            except Exception:
                pass
            devices[item.DeviceID] = (item.Name, " ".join(extra_bits))
        return devices

    def stop(self):
        self.running = False


class FastbootWatcher(threading.Thread):
    """Fastboot rejimindəki telefonları tapıb yalnız fastboot-un verdiyini
    göstərir: codename, bootloader kilidi, Xiaomi-də anti, Huawei/Honor-da
    model və build nömrəsi (OEM əmrləri ilə)."""

    def __init__(self, on_detect, on_status, on_remove):
        super().__init__(daemon=True)
        self.on_detect = on_detect
        self.on_status = on_status
        self.on_remove = on_remove
        self.running = True
        self._known_serials = set()
        self._serial_group = {}   # serial → blokun marka qrupu

    def run(self):
        if not FASTBOOT_EXE:
            self.on_status("fastboot.exe tapılmadı")
            return

        self.on_status("Fastboot: 0 cihaz")
        while self.running:
            time.sleep(0.8 if usb_hot(12) else 2.0)   # isti pencerede suretli
            # fastboot.exe yalnız lazım olanda işə salınır (poll_due) — telefon
            # çıxarılanda da cihaz siyahısı dəyişdiyi üçün dərhal yoxlanır
            if not poll_due(getattr(self, "_last_poll", 0.0)):
                continue
            self._last_poll = time.time()
            # Hər dövr ayrıca try: bir xəta thread-i həmişəlik dayandırmasın
            try:
                self._tick()
            except Exception as e:
                log_error("FastbootWatcher", e)
                self.on_status("Fastboot: xəta")
                time.sleep(3)

    def _tick(self):
        serials = self._list_devices()
        new_serials = serials - self._known_serials
        gone_serials = self._known_serials - serials

        for serial in gone_serials:
            group = self._serial_group.pop(serial, None)
            if group:
                phone_drop(self.on_detect, self.on_remove, group, info=True)

        for serial in new_serials:
            try:
                group, info = self._read_info(serial)
            except Exception as e:
                # Oxuma alınmadısa heç olmasa rejimi göstər (hər 2 s təkrar cəhd olmasın)
                log_error(f"Fastboot._read_info({serial})", e)
                group, info = "Android", {"sn": serial, "mode": "Fastboot"}
            self._serial_group[serial] = group
            phone_publish(self.on_detect, group, info=info)

        self._known_serials = serials
        self.on_status(f"Fastboot: {len(serials)} cihaz")

    def _list_devices(self):
        try:
            out = subprocess.run(
                [FASTBOOT_EXE, "devices"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except Exception:
            return set()

        serials = set()
        for line in out.stdout.splitlines():
            line = line.strip()
            if line and "\t" in line:
                serials.add(line.split("\t")[0])
        return serials

    def _read_info(self, serial):
        """(marka qrupu, məlumat) — yalnız fastboot-da həqiqətən oxunanlar."""
        product = self._getvar(serial, "product")
        unlocked = self._getvar(serial, "unlocked", attempts=1)
        frp_fb = self._getvar(serial, "frp", attempts=1)
        info = {
            "codename": product,
            "sn": serial,   # fastboot seriya nömrəsi ('fastboot devices' siyahısından)
            "bootloader": {"no": "Kilidli", "yes": "Açıq"}.get((unlocked or "").lower()),
            "mode": "Fastboot",
        }
        if frp_fb:
            val = frp_fb.strip().lower()
            if val in ("yes", "1", "true", "on", "enabled"):
                info["frp"] = "ON (🔒)"
            elif val in ("no", "0", "false", "off", "disabled"):
                info["frp"] = "OFF (🔓)"
            else:
                info["frp"] = val
        # IMEI: bəzi markaların fastboot-u verir (ADB lazım deyil). Yalnız 15 rəqəmli
        # və Luhn-dan keçən dəyər qəbul olunur - əks halda heç nə göstərilmir.
        imei_fb = self._getvar(serial, "imei", attempts=1)
        if imei_fb:
            m_imei = re.search(r"(?<!\d)(\d{15})(?!\d)", imei_fb)
            if m_imei and imei_luhn_ok(m_imei.group(1)):
                info["imei"] = m_imei.group(1)
        # Xiaomi: 'anti' (anti-rollback) yalnız Xiaomi fastboot-unda olur
        anti = self._getvar(serial, "anti", attempts=1)
        if anti is not None and anti.isdigit():   # Xiaomi anti həmişə rəqəmdir (məs. "3")
            info["anti"] = anti
            info["model"] = xiaomi_name_from_codename(product)
            return "Xiaomi/Redmi/POCO", info
        # Huawei/Honor: getvar bağlıdır, model/build/kilid yalnız OEM əmrləri ilə
        hw_model = self._oem(serial, "get-product-model")
        if hw_model:
            info["model"] = with_market_name(hw_model)   # "HONOR X6c (NIC-LX1)"
            info["build"] = self._oem(serial, "get-build-number")
            # IMEI Fastboot-dan (Huawei/Honor OEM əmrləri)
            fb_imei = self._oem(serial, "get-imei")
            if fb_imei and re.fullmatch(r"\d{15}", fb_imei):
                info["imei"] = fb_imei
            fb_imei2 = self._oem(serial, "get-imei2")
            if fb_imei2 and re.fullmatch(r"\d{15}", fb_imei2) and fb_imei2 != fb_imei:
                info["imei2"] = fb_imei2
            if not info["bootloader"]:
                state = (self._oem(serial, "get-bootinfo") or "").lower()   # "INFO locked"
                if "unlocked" in state:
                    info["bootloader"] = "Açıq"
                elif "locked" in state:
                    info["bootloader"] = "Kilidli"
            hit = model_lookup(hw_model)
            return (brand_group(hit[0]) if hit else None) or "Huawei/Honor", info
        # Digər markalar: codename-dən ümumi bazada marka və ad
        hit = device_lookup(product)
        if hit:
            info["model"] = hit[1]
            # Transsion: product özü model kodudur ("X6858") — Kod sətrində göstər
            if product and re.fullmatch(r"[A-Za-z]{1,3}\d{3,5}[A-Za-z]?", product):
                info["model_code"] = product.upper()
            return brand_group(hit[0]) or "Android", info
        return brand_group(product or "") or "Android", info

    def _oem(self, serial, cmd):
        """'fastboot oem <cmd>' cavabındakı (bootloader) sətrini qaytarır."""
        try:
            out = subprocess.run(
                [FASTBOOT_EXE, "-s", serial, "oem", cmd],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except Exception:
            return None
        for line in (out.stdout + out.stderr).splitlines():
            line = line.strip()
            if line.lower().startswith("(bootloader)"):
                value = line[len("(bootloader)"):].strip()
                if value and "unknown" not in value.lower() and "fail" not in value.lower():
                    return value
        return None

    def _getvar(self, serial, var, attempts=3):
        # Fastboot cihazı yeni taxılanda bəzi telefonlar (xüsusən Xiaomi)
        # ilk sorğuya boş/gec cavab verir — bir neçə dəfə yenidən cəhd edək.
        for i in range(attempts):
            try:
                out = subprocess.run(
                    [FASTBOOT_EXE, "-s", serial, "getvar", var],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                )
            except Exception:
                out = None

            if out is not None:
                # fastboot cavabı stderr-ə yazır: "product: fleur"
                combined = out.stdout + out.stderr
                # Dəyər EYNİ sətirdə olmalıdır: '\s*' yeni sətri də tuturdu və boş
                # cavabda növbəti "Finished. Total time" sətrindən "Finished." götürürdü
                # (Infinix fastboot-u "anti" tapılıb Xiaomi sayılırdı).
                m = re.search(rf"^\s*(?:\(bootloader\)\s*)?{re.escape(var)}:[ \t]*(\S+)",
                              combined, re.I | re.M)
                if m and m.group(1).lower() not in (
                        "", "unknown", "finished.", "okay", "failed", "fail"):
                    return m.group(1)

            if i < attempts - 1:
                time.sleep(1)
        return None

    def stop(self):
        self.running = False


class ADBWatcher(threading.Thread):
    """USB debugging aktiv olan telefonlardan (Xiaomi, Huawei/Honor, Oppo,
    Realme, Vivo, hər hansı marka) ADB ilə model, codename, OS (MIUI/EMUI/
    ColorOS...), Android və təhlükəsizlik yeniləməsini oxuyur. Telefonda
    "USB debugging" açıq və kompüter icazəli (authorized) olmalıdır.
    Samsung burada göstərilmir — onun öz AT/MTP bloku var."""

    def __init__(self, on_detect, on_remove):
        super().__init__(daemon=True)
        self.on_detect = on_detect
        self.on_remove = on_remove
        self.running = True
        self._known = set()
        self._serial_group = {}   # serial → blokun marka qrupu
        self._retry = {}          # serial → (cəhd sayı, növbəti cəhd vaxtı)
        self._usb_sig = None      # son adb yoxlamasındakı USB cihaz siyahısı
        self._waiting = False     # icazə gözlənilir / oxuma alınmayıb — yenə yoxla
        self._grace_until = 0.0   # USB dəyişəndən sonra bir neçə s yoxlamağa davam
        self._pending_since = None

    def run(self):
        if not ADB_EXE:
            return
        # İzole ADB serverimizi (port 5038) başlat — başqa alətlərin serverinə toxunmuruz
        _adb_server_ensure()
        while self.running:
            time.sleep(0.5 if usb_hot(12) else 1.5)   # isti pencerede suretli
            # "Oxu və burax": telefon oxunandan sonra server söndürülür və USB-də
            # dəyişiklik (taxılma/çıxarılma) olmayınca adb işə salınmır — əks
            # halda server telefonu yenidən tutur, başqa proqramlar onu görmür.
            # İcazə ("Allow") gözlənəndə və ya oxuma alınmayanda yoxlama davam edir.
            sig = _usb_ids_present()
            if sig != self._usb_sig:
                # yeni qoşulan telefonu server dərhal görmür (~1-3 s) — bir neçə
                # dövr yoxla, sonra burax
                self._grace_until = time.time() + 8
                self._pending_since = None
            elif not self._waiting:
                continue
            # Hər dövr ayrıca try: bir xəta thread-i həmişəlik dayandırmasın
            try:
                if not _any_phone_usb():
                    # telefon yoxdur — adb.exe-ni boş yerə işə salma
                    self._usb_sig = sig
                    self._waiting = False
                    self._forget(set(self._known))
                    continue
                with _ADB_LOCK:
                    self._tick(sig)
                    _ADB_WAITING["on"] = self._waiting
                    if not self._waiting:
                        adb_release()
                self._usb_sig = sig
            except Exception as e:
                log_error("ADBWatcher", e)
                time.sleep(3)

    def force_recheck(self):
        """'Yenilə' düyməsi: bütün cəhd/bilinən vəziyyəti sıfırlayır — növbəti
        dövrdə (≤2s) hər telefon yenidən tapılmamış kimi oxunur."""
        self._known = set()
        self._retry = {}
        self._usb_sig = None
        self._waiting = True

    def _forget(self, serials):
        for serial in serials:
            self._known.discard(serial)
            self.on_remove(f"adb:{serial}")
            group = self._serial_group.pop(serial, None)
            if group:
                # USB debugging bağlandı / telefon çıxarıldı
                phone_drop(self.on_detect, self.on_remove, group, info=True)

    def _tick(self, usb_sig=""):
        states, pending = self._list_authorized()
        serials = set(states)
        new_serials = serials - self._known
        # adb-də görünməyən, amma USB-də hələ qoşulu telefon — başqa proqram
        # (XRY, UnlockTool...) onu tutub; blok qalsın, telefon çıxarılmayıb
        gone_serials = {s for s in self._known - serials
                        if s.lower() not in (usb_sig or "")}
        serials |= (self._known - serials) - gone_serials

        self._forget(gone_serials)

        for serial in list(self._retry):
            if serial not in serials:
                self._retry.pop(serial, None)
        now = time.time()
        failed = set()
        for serial in new_serials:
            cnt, nxt = self._retry.get(serial, (0, 0.0))
            if now < nxt:
                failed.add(serial)   # cavab verməyən telefon — fasilə hələ bitməyib
                continue
            state = states[serial]
            if state == "sideload":
                # Xiaomi Mi Assistant / sideload rejimi
                group, info = "Xiaomi/Redmi/POCO", self._read_sideload(serial)
            else:
                group, info = self._read_device(serial, state)
            if group == "Samsung":
                continue   # Samsung-un öz AT/MTP bloku var
            if not info:
                # hələ hazır deyil — 10 saniyədən bir sonsuza qədər yenə cəhd et
                self._retry[serial] = (cnt + 1, now + min(10, 2 * (cnt + 1)))
                failed.add(serial)
                continue
            self._retry.pop(serial, None)
            self._serial_group[serial] = group
            phone_publish(self.on_detect, group, info=info)

        self._known = serials - failed
        # icazə sorğusu gözlənir və ya oxuma təkrarlanacaq — server açıq qalsın.
        # "Allow" 2 dəqiqəyə basılmasa — burax (başqa proqramlar telefonu görsün)
        if pending:
            self._pending_since = self._pending_since or now
            if now - self._pending_since > 120:
                pending = False
        else:
            self._pending_since = None
        self._waiting = bool(failed or pending or now < self._grace_until)

    def _read_sideload(self, serial):
        """Mi Assistant rejimində model/codename/MIUI/Android oxuyur:
        getdevice: → 'begonia_global', getversion: → 'V12.5.8.0.RGGMIXM',
        getcodebase: → '11' (Android). Tapılmasa None."""
        codename = None
        for attempt in range(3):
            codename = adb_service(serial, "getdevice:")
            if codename:
                break
            time.sleep(1)
        if not codename:
            return None

        code = codename.split()[0]
        version = adb_service(serial, "getversion:")
        android = adb_service(serial, "getcodebase:")
        version = version.split()[0] if version else None
        return {
            "model": xiaomi_name_from_codename(code),
            "codename": code,
            "os_label": "HyperOS" if version and version.upper().startswith("OS") else "MIUI",
            "os": version,
            "android": android.split()[0] if android else None,
            "mode": "Mi Assistant",
        }

    def _read_device(self, serial, state):
        """Adi (və recovery) rejimdə bütün getprop-u bir dəfəyə oxuyur."""
        props = self._props(serial)
        if not props:
            return None, None   # shell hələ cavab vermir
        manuf = props.get("ro.product.manufacturer", "")
        brand = props.get("ro.product.brand", "")
        if "samsung" in f"{manuf} {brand}".lower():
            return "Samsung", None
        group = brand_group(f"{manuf} {brand}") or "Android"
        code = props.get("ro.product.model")
        # Bazar adı: Xiaomi → marketname, Huawei/Honor → marketing_name,
        # Oppo/Realme/OnePlus → oplus.market.name (cədvəldə olmayan modellər üçün)
        market = (props.get("ro.product.marketname") or props.get("ro.config.marketing_name")
                  or props.get("ro.vendor.oplus.market.name") or props.get("ro.oppo.market.name")
                  or props.get("ro.vendor.oplus.market.enname"))
        if market and code and market.lower() != code.lower():
            model = f"{market} ({code})"
        elif code and with_market_name(code) != code:
            model = with_market_name(code)   # "OPPO Reno8 T (CPH2481)" — cədvəl/baza
        else:
            model = market or code
        if manuf and not brand_group(model or ""):
            # "CPH2179" → "Oppo CPH2179", "REA-NX9" → "Honor REA-NX9"
            model = f"{manuf.capitalize()} {model or ''}".strip()
        os_label, os_ver = os_from_props(group, props)
        info = {
            "model": model,
            "codename": props.get("ro.product.device"),
            "os_label": os_label,
            "os": os_ver,
            "android": props.get("ro.build.version.release"),
            "patch": props.get("ro.build.version.security_patch"),
            "mode": "ADB" if state == "device" else state.capitalize(),
            "cpu": chip_from_props(props),
        }
        if group.startswith("Huawei"):
            # Huawei/Honor build: "ANE-LX1 9.1.0.252(C432E5R1P7)"
            info["build"] = props.get("ro.build.display.id")
        # Region/satış kodu (Samsung-un CSC-sinə bənzər) — markaya görə fərqli
        # property: MIUI/HyperOS "region", generic AOSP build-lərdə "region".
        info["region"] = (props.get("ro.miui.region") or props.get("ro.build.region")
                           or props.get("persist.sys.country"))
        if state == "device":
            try:   # batareya, yaddaş, root, MAC/SIM, sensor, casus proqram (yalnız oxuma)
                info.update({k: v for k, v in adb_extras(serial, props).items() if v})
            except Exception as e:
                log_error("adb_extras", e)
        info["patch"] = patch_with_age(info.get("patch"))
        return group, info

    def _list_authorized(self):
        """Öz serverimiz (5038) telefonu görmürsə, səbəb adətən başqa proqramın
        5037 serveridir — telefonu o tutur. Onda həmin serverdən oxuyuruq
        (söndürmədən); orada da yoxdursa öz serverimizə qayıdırıq."""
        found, pending = self._adb_devices()
        if found or pending:
            return found, pending
        own = str(ADB_PORT)
        other = "5037" if os.environ.get("ANDROID_ADB_SERVER_PORT") == own else own
        if other == "5037" and not _port_listening(5037):
            return found, pending
        os.environ["ANDROID_ADB_SERVER_PORT"] = other
        found, pending = self._adb_devices()
        if not (found or pending):
            os.environ["ANDROID_ADB_SERVER_PORT"] = own
        return found, pending

    def _adb_devices(self):
        """({serial: vəziyyət}, gözləmə var?). 'device', 'sideload' (Mi Assistant)
        və 'recovery' qəbul edilir; 'unauthorized'/'authorizing'/'offline' isə
        hələ gözlənilir (telefonda "Allow" basılmayıb)."""
        try:
            out = subprocess.run(
                [ADB_EXE, "devices"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except Exception:
            return {}, False

        found, pending = {}, False
        for line in out.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] in ("device", "sideload", "recovery"):
                found[parts[0]] = parts[1]
            elif len(parts) >= 2 and parts[1] in ("unauthorized", "authorizing", "offline"):
                pending = True
        return found, pending

    def _props(self, serial):
        """'adb shell getprop' → {açar: dəyər} (bir çağırışla hamısı)."""
        try:
            out = subprocess.run(
                [ADB_EXE, "-s", serial, "shell", "getprop"],
                capture_output=True, timeout=8, encoding="utf-8", errors="ignore",
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
        except Exception:
            return {}
        return {k: v.strip() for k, v in re.findall(r"^\[([^\]]+)\]:\s*\[(.*)\]\s*$", out.stdout, re.M) if v.strip()}

    def stop(self):
        self.running = False


class HotkeyThread(threading.Thread):
    """Qlobal Ctrl+Alt+A qısayolu (pəncərəni aç/bağla). Qeydiyyat alınmasa səssiz keçir."""

    def __init__(self, callback):
        super().__init__(daemon=True)
        self.callback = callback

    def run(self):
        try:
            from ctypes import wintypes
            u = ctypes.windll.user32
            # MOD_ALT=1, MOD_CONTROL=2, MOD_NOREPEAT=0x4000, 'A'=0x41
            if not u.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x4000, 0x41):
                return
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == 0x0312:   # WM_HOTKEY
                    self.callback()
        except Exception as e:
            log_error("HotkeyThread", e)


class ModelDbUpdater(threading.Thread):
    """Fonda: açılışda və sonra hər 6 saatdan bir bazanın yaşını yoxlayır,
    7 gündən köhnədirsə Google-dan yeniləyir. İnternet yoxdursa — səssizcə
    köhnə baza ilə davam edir və növbəti dəfə yenə cəhd edir."""

    CHECK_EVERY = 6 * 3600

    def __init__(self, on_status):
        super().__init__(daemon=True)
        self.on_status = on_status
        self.running = True

    def run(self):
        time.sleep(20)   # açılışda telefon tanıma işini ləngitməsin
        while self.running:
            if settings().get("autoupdate", True):   # ayarlardan söndürülə bilər
                try:
                    update_model_db()
                except Exception as e:
                    log_error("ModelDbUpdater", e)
                try:
                    update_apple_db()          # Apple (iPhone/iPad) bazası da həftədə bir
                except Exception as e:
                    log_error("ModelDbUpdater.apple", e)
            self.on_status(self._status())
            waited = 0
            while self.running and waited < self.CHECK_EVERY:
                time.sleep(30)
                waited += 30

    @staticmethod
    def _status():
        # Tarix yerinə bazadakı cihaz sayını göstər (məs. "Baza: 44269")
        # Android (Google) + Apple (AppleDB) — ikisinin cəmi
        try:
            n_apple = len(_apple_db())
        except Exception:
            n_apple = 0
        n = len(_model_db()) + n_apple
        return f"Baza: {n}" if n else "Baza: daxili"

    def stop(self):
        self.running = False


class IPhoneWatcher(threading.Thread):
    """Apple Mobile Device Service (iTunes / Apple Devices) işləyirsə, USB-dəki
    iPhone-ların modelini, iOS versiyasını, build, baseband və ECID-ni oxuyur.
    Xidmət yoxdursa, sakitcə heç nə etmir (MTP bloku yenə görünür)."""

    def __init__(self, on_detect, on_remove):
        super().__init__(daemon=True)
        self.on_detect = on_detect
        self.on_remove = on_remove
        self.running = True
        self._known = set()
        self._group = {}      # DeviceID → blok qrupu ("Apple", "Apple 2", ...)
        self._retry = {}      # DeviceID → (cəhd sayı, növbəti cəhd vaxtı)
        self._info = {}       # DeviceID → son göstərilən məlumat
        self._trusted = set() # Trust məlumatı alınmış cihazlar
        self._tnext = {}      # DeviceID → növbəti Trust cəhdi

    def _group_for(self, dev):
        """Birinci cihaz "Apple" (USB bloku ilə birləşir), qalanları "Apple 2"..."""
        if dev not in self._group:
            used = set(self._group.values())
            n = 1
            while (f"Apple {n}" if n > 1 else "Apple") in used:
                n += 1
            self._group[dev] = f"Apple {n}" if n > 1 else "Apple"
        return self._group[dev]

    def run(self):
        while self.running:
            time.sleep(1)
            # Hər dövr ayrıca try: bir xəta thread-i öldürməsin (əvvəl bir
            # istisnadan sonra iPhone bir daha oxunmurdu)
            try:
                self._tick()
            except Exception as e:
                log_error("IPhoneWatcher", e)
                time.sleep(3)

    def _tick(self):
        dev_map = usbmux_devices()      # {DeviceID: UDID}
        current = set(dev_map)
        for dev in self._known - current:
            group = self._group.pop(dev, "Apple")
            self._info.pop(dev, None)
            self._trusted.discard(dev)
            self._tnext.pop(dev, None)
            phone_drop(self.on_detect, self.on_remove, group, info=True)
            # Birinci iPhone ("Apple" — USB bloku ilə birləşən) çıxdı, amma başqası
            # qalır: qalanı "Apple"-a köçür, yoxsa "Apple" blokunda boş
            # "Model : iPhone" + ayrıca "Apple 2" bloku — ikiləşmə olurdu
            if group == "Apple":
                rest = [d for d in self._group if d in current and d in self._info]
                if rest:
                    d = rest[0]
                    phone_drop(self.on_detect, self.on_remove, self._group[d], info=True)
                    self._group[d] = "Apple"
                    phone_publish(self.on_detect, "Apple", info=self._info[d])
        for dev in list(self._retry):
            if dev not in current:
                self._retry.pop(dev, None)
                self._group.pop(dev, None)
        now = time.time()
        failed = set()
        for dev in current - self._known:
            cnt, nxt = self._retry.get(dev, (0, 0.0))
            if now < nxt:
                failed.add(dev)
                continue
            values = read_iphone(dev)
            if not values:
                # Telefon hələ hazır deyil (Trust/kilid) — artan fasilə ilə
                # yenə cəhd: 1, 2, 4, 8 ... 30 s (timeout fırtınası olmasın)
                self._retry[dev] = (cnt + 1, now + (1.5 if cnt < 40 else min(30, 2 ** (cnt - 38))))
                failed.add(dev)
                continue
            self._retry.pop(dev, None)
            group = self._group_for(dev)
            info = iphone_block_info(values)
            self._info[dev] = info
            phone_publish(self.on_detect, group, info=dict(info))   # model/iOS dərhal
            self._try_trusted(dev, dev_map)
        # Trust/kod ekranı: telefon açılana qədər hər 3 s yenə cəhd, tapılanda əlavə et
        for dev in current & self._known:
            if dev not in self._trusted and now >= self._tnext.get(dev, 0):
                self._try_trusted(dev, dev_map)
        self._known = current - failed

    def _try_trusted(self, dev, dev_map):
        """Find My, SN, IMEI, batareya (Trust-suz gəlmir) — 3uTools kimi."""
        self._tnext[dev] = time.time() + 3
        tr = iphone_trusted_info(dev, dev_map.get(dev, ""))
        if not tr:
            return
        info = self._info.get(dev) or {}
        if tr.get("sn"):
            info["sn"] = tr["sn"]
        if tr.get("imei"):
            info["imei"] = tr["imei"]
        ex = tr.get("extra") or {}
        for k_src, k_dst in (("imei2", "imei2"), ("wifi_mac", "wifi_mac"), ("bt_mac", "bt_mac")):
            if isinstance(ex.get(k_src), str) and ex[k_src]:
                info[k_dst] = ex[k_src]
        if isinstance(ex.get("battery_level"), int):
            bits = [f"{ex['battery_level']}%"]
            if ex.get("health"):
                bits.append(f"sağlamlıq {ex['health']}%{_health_glyph(ex['health'])}")
            if ex.get("cycles"):
                bits.append(f"{ex['cycles']} dövr")
            if ex.get("mah"):
                bits.append(ex["mah"])
            if ex.get("battery_charging"):
                bits.append("şarj olunur")
            info["battery"] = " · ".join(bits)
        dt, df = ex.get("disk_total"), ex.get("disk_free")
        if isinstance(dt, int) and dt > 0:
            gb = lambda n: f"{n / 1e9:.1f} GB"
            info["storage"] = f"{gb(dt)} (boş {gb(df)})" if isinstance(df, int) else gb(dt)
        if isinstance(ex.get("activation"), str) and ex["activation"]:
            info["activation"] = ex["activation"]
        if tr.get("find_my") is not None:
            if tr["find_my"]:
                info["fmip"] = "AÇIQ ⚠ (iCloud kilidi VAR)"
            elif (ex.get("activation") or "") == "Unactivated":
                # Aktivləşməmiş telefonda IsAssociated=False etibarlı deyil (3uTools
                # kimi alətlər də bunu tam dəqiq vermir) — "təmiz" YAZILMASIN, uydurma olar.
                info["fmip"] = "NAMƏLUM ⚠ (telefon aktivləşməyib — statusu dəqiq yoxla)"
            else:
                info["fmip"] = "SÖNÜLÜ ✓ (təmiz, kilid yoxdur)"
        if ex.get("jailbreak") is not None:
            info["jailbreak"] = "VAR ⚠ (Cydia/Sileo/TrollStore tapıldı)" if ex["jailbreak"] \
                else "Yoxdur ✓"
        latest = latest_signed_ios(info.get("ptype"))
        cur = (info.get("os") or "").split()[0] if info.get("os") else None
        if latest and cur:
            info["os_latest"] = f"{latest} ✔ (ən son)" if cur == latest else f"{latest} ⚠ (yenilənməyib)"
        self._trusted.add(dev)
        self._info[dev] = info
        phone_publish(self.on_detect, self._group_for(dev), info=info)

    def stop(self):
        self.running = False


# ---------------------------------------------------------------------
# İNTERFEYS (kiçik, sağ yuxarı küncdə pəncərə)
# ---------------------------------------------------------------------

# ======================================================================
#  Rəsmi saytlarda İMEI yoxlaması (Chrome, arxa fonda)
#  - Gömrük bəyanı: girişsiz. - my.gov.az: istifadəçi bir dəfə giriş edir.
#  Chrome Chrome DevTools Protokolu ilə idarə olunur (əlavə paket yoxdur).
#  Captcha avtomatik keçilmir: çıxsa görünən pəncərə açılır, istifadəçi həll edir.
# ======================================================================
GOV_LOGIN_URL = "https://mygovid.gov.az/auth/with-pin"
GOV_SERVICE_URL = "https://my.gov.az/services/verification-of-imei-code-of-mobile-devices?serviceLabel=VOICOMD"
GOV_CUSTOMS_URL = "https://e.customs.gov.az/cabinet/check-imei"


def gov_service_url() -> str:
    """İMEI yoxlama səhifəsi: Ayarlarda dəyişdirilibsə o, yoxsa standart link."""
    u = str(settings().get("imei_url") or "").strip()
    return u if u.startswith("https://") else GOV_SERVICE_URL
_GOV_BAD_RE = re.compile(r"yoxdur|mövcud deyil|tapılmad|bloklan|qadağan|qeydiyyatsız|olunmayıb|kreditdən", re.I)


def _modal_text(text):
    """Cavab pəncərəsinin mətni: 'Məlumat' ... 'Bağla' arası."""
    m = re.search(r"Məlumat\s*\n(.*?)\n\s*Bağla", text or "", re.S)
    return " ".join(m.group(1).split()) if m else None


def _modal_date(text):
    """Cavab mətnindəki tarix (dd.mm.yyyy / dd.mm.yy) — varsa."""
    m = re.search(r"\b(\d{2}\.\d{2}\.(?:\d{4}|\d{2}))\b", text or "")
    return m.group(1) if m else None


def imei_luhn_ok(imei: str) -> bool:
    """15 rəqəmli IMEI-nin yoxlama rəqəmi (Luhn) doğrudurmu?"""
    if not re.fullmatch(r"\d{15}", imei or ""):
        return False
    s = 0
    for i, ch in enumerate(imei[:14]):
        d = int(ch)
        if i % 2 == 1:          # soldan 2-ci, 4-cü... rəqəm ikiqat olunur
            d *= 2
            if d > 9:
                d -= 9
        s += d
    return (10 - s % 10) % 10 == int(imei[14])


def _reg_parse(modal):
    """Rəsmi cavab -> (status, etiket). status: ok | unreg | credit | None (tanınmadı)."""
    t = " ".join((modal or "").split())
    low = t.lower()
    if not low:
        return None, None
    m = re.search(r"cihaz\s+(.+?)\s+(?:tərəfindən müvəqqəti istifadəyə verilib|şirkətinin mülkiyyətindədir)", t, re.I)
    if m or "kredit" in low or "müvəqqəti istifadəyə" in low:
        firm = m.group(1).strip() if m else None
        return "credit", firm or ""
    if re.search(r"keçirilməyib|keçməyib|qeydiyyatsız", low):
        r = re.search(r"rüsum\w*:?\s*([\d.,]+)\s*AZN", t, re.I)
        return "unreg", ""
    if "qeydiyyatdan keçib" in low:
        return "ok", ""
    return None, None


def _find_chrome():
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                 os.environ.get("LOCALAPPDATA")):
        if base:
            p = os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
            if os.path.isfile(p):
                return p
    return None


class _MiniWS:
    """Minimal WebSocket müştərisi (yalnız Chrome DevTools üçün)."""

    def __init__(self, url):
        import base64
        m = re.match(r"ws://([^:/]+):(\d+)(/.*)", url)
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.s = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                        f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise OSError("handshake")
            buf += chunk
        if b" 101 " not in buf.split(b"\r\n", 1)[0]:
            raise OSError("ws handshake rədd")
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self.s.settimeout(30)

    def _read(self, n):
        while len(self._buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise OSError("ws bağlandı")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send(self, text):
        data = text.encode("utf-8")
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        self.s.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        msg = b""
        while True:
            b1, b2 = self._read(2)
            op, ln = b1 & 0x0F, b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(ln)
            if op == 0x8:
                raise OSError("ws close")
            if op == 0x9:
                continue
            msg += payload
            if b1 & 0x80:
                return msg.decode("utf-8", "replace")

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def _gov_state_path():
    """Sessiya faylı: proqramın yanında (yazıla bilirsə), yoxsa DB qovluğunda.
    Fayl BURADA yaradılmır — yalnız yol seçilir."""
    for folder in (_base_dir, _db_dir()):
        try:
            if os.path.isdir(folder) and os.access(folder, os.W_OK):
                return os.path.join(folder, "mygov_state.json")
        except OSError:
            continue
    return os.path.join(_db_dir(), "mygov_state.json")


class GovImeiChecker:
    """Chrome-u gizli (headless) açıb rəsmi saytlarda İMEI yoxlayır.
    Brauzer bir dəfə açılır və proqram bağlanana qədər yaşayır — yeni telefon
    qoşulanda eyni sessiya/eyni səhifə istifadə olunur."""

    def __init__(self):
        self.chrome = _find_chrome()
        self.profile = os.path.join(_db_dir(), "gov_chrome")
        self.cookie_file = os.path.join(_db_dir(), "gov_cookies.json")
        # Cookie + localStorage (storage_state) — proqram bağlananda yazılır,
        # açılanda geri yüklənir ki, sessiya hələ serverdə keçərlidirsə
        # yenidən giriş tələb olunmasın.
        self.state_file = _gov_state_path()
        self.proc = None
        self.ws = None
        self.port = 0
        self._id = 0
        # Sessiya nəzarəti
        self._op_lock = threading.RLock()   # CDP-yə eyni anda bir iş müraciət edir
        self.busy = False                   # IMEI yoxlaması gedir → keep-alive pauza
        self.alive = False                  # Chrome bu sessiyada açıqdır
        self.visible = False                # görünən pəncərədirmi
        self.logged_in = False
        self.login_at = None
        self.logout_at = None
        self.timeout_s = None               # ölçülən sessiya müddəti (saniyə)
        self.last_ok = None                 # son uğurlu yoxlama vaxtı
        self.on_state = None                # UI yeniləmə callback-i

    # ---- Chrome idarəsi ----
    def _launch(self, url, visible):
        import urllib.request
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.port = port
        args = [self.chrome, f"--remote-debugging-port={port}", "--remote-allow-origins=*",
                f"--user-data-dir={self.profile}", "--no-first-run", "--no-default-browser-check",
                "--mute-audio", "--window-size=520,760"]
        if not visible:
            args += ["--headless=new", "--disable-gpu"]
        args.append(url)
        self.visible = visible
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=_no_window())
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
                    tabs = json.loads(r.read().decode())
                pages = [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                if pages:
                    self.ws = _MiniWS(pages[0]["webSocketDebuggerUrl"])
                    return
            except Exception:
                pass
            time.sleep(0.4)
        raise RuntimeError("Chrome açılmadı")

    def _kill_stale(self):
        """Əvvəlki sessiyadan qalmış, bu profili tutan Chrome-ları bağlayır."""
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                            "Where-Object { $_.CommandLine -like '*gov_chrome*' } | "
                            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                           capture_output=True, creationflags=_no_window(), timeout=20)
        except Exception:
            pass

    def _kill(self):
        # əvvəl nəzakətlə bağla ki, sessiya (localStorage/cookie) diskə yazılsın
        if self.proc and self.proc.poll() is None:
            try:
                import urllib.request
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=3) as r:
                    bws = _MiniWS(json.loads(r.read().decode())["webSocketDebuggerUrl"])
                bws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                bws.close()
            except Exception:
                pass
            for _ in range(25):
                if self.proc.poll() is not None:
                    break
                time.sleep(0.4)
        if self.ws:
            self.ws.close()
            self.ws = None
        if self.proc and self.proc.poll() is None:
            try:
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                               capture_output=True, creationflags=_no_window(), timeout=10)
            except Exception:
                pass
        self.proc = None
        time.sleep(0.6)

    def _reconnect_ws(self):
        """Chrome DevTools bağlantısı qopubsa (məs. giriş səhifəsindən my.gov.az-a
        keçəndə WinError 10054) eyni Chrome-un açıq səhifəsinə yenidən qoşulur."""
        import urllib.request
        if not hasattr(self, "proc") or self.proc is None or self.proc.poll() is not None:
            return False
        for _ in range(10):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json", timeout=2) as r:
                    tabs = json.loads(r.read().decode())
                pages = [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                if pages:
                    try:
                        if self.ws:
                            self.ws.close()
                    except Exception:
                        pass
                    self.ws = _MiniWS(pages[0]["webSocketDebuggerUrl"])
                    for m in ("Network.enable", "DOMStorage.enable"):
                        try:
                            self._cmd_once(m, None)
                        except Exception:
                            pass
                    log_at("GOV", "Chrome bağlantısı bərpa olundu")
                    return True
            except Exception:
                pass
            time.sleep(0.4)
        return False

    def _cmd(self, method, params=None):
        try:
            return self._cmd_once(method, params)
        except OSError:
            if not self._reconnect_ws():
                raise
            return self._cmd_once(method, params)

    def _cmd_once(self, method, params=None):
        self._id += 1
        my = self._id
        self.ws.send(json.dumps({"id": my, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == my:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "cdp"))
                return msg.get("result", {})

    def _js(self, code):
        r = self._cmd("Runtime.evaluate", {"expression": code, "returnByValue": True,
                                           "awaitPromise": False})
        return r.get("result", {}).get("value")

    def _new_page(self, url, name=""):
        """EYNİ brauzer sessiyasında (eyni profil → eyni cookie) YENİ pəncərə
        açır və hazır olana qədər gözləyir. İki səhifə paralel işləyə bilsin."""
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/json/new?{url}",
                                     method="PUT")
        with urllib.request.urlopen(req, timeout=10) as r:
            t = json.loads(r.read().decode())
        pg = _GovPage(self, _MiniWS(t["webSocketDebuggerUrl"]), name, t.get("id") or "")
        pg._cmd("Network.enable")
        end = time.time() + 20
        while time.time() < end:
            try:
                if pg._js("document.readyState") in ("interactive", "complete"):
                    break
            except Exception:
                pass
            time.sleep(0.15)
        log_at("GOV", f"səhifə açıldı: {name or url}")
        return pg

    def _wait_js(self, expr, timeout=3.0, step=0.1):
        """Element görünənə qədər qısa addımlarla gözlə (sabit sleep yox)."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self._js(expr):
                    return True
            except Exception:
                pass
            time.sleep(step)
        return False

    def _goto(self, url):
        self._cmd("Page.navigate", {"url": url})
        end = time.time() + 25
        while time.time() < end:
            time.sleep(0.8)
            try:
                if self._js("document.readyState") == "complete":
                    return
            except Exception:
                pass

    # ---- davamlı sessiya: brauzeri bir dəfə aç, saxla, toxundur ----
    def ensure_browser(self, visible=False, url=None):
        """Brauzer artıq açıqdırsa ONU istifadə edir (yeni pəncərə, yeni giriş
        yox — eyni cookie/sessiya). Bağlanıbsa açıb saxlanmış sessiyanı yükləyir."""
        with self._op_lock:
            alive = (self.proc is not None and self.proc.poll() is None
                     and self.ws is not None)
            if alive and visible and not self.visible:
                # gizli (headless) brauzerde istifadeci giris ede bilmez — yeniden aç
                self._kill()
                alive = False
            if alive:
                return True
            if self.ws:
                try:
                    self.ws.close()
                except Exception:
                    pass
                self.ws = None
            self._kill_stale()      # yalnız açıq brauzer yoxdursa
            self._launch(url or gov_service_url(), visible)
            try:
                self.load_state()
            except Exception as e:
                log_error("gov_load_state", e)
            self.alive = True
            return True

    def _state_data(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_meta(self):
        data = self._state_data()
        data["session"] = {"login_at": self.login_at, "logout_at": self.logout_at,
                           "timeout_s": self.timeout_s}
        try:
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception as e:
            log_error("gov_state_meta", e)

    def mark_login(self):
        """Sessiya canlıdır: ilk təsdiqdə login vaxtı, çıxışdan sonra yeni ölçmə."""
        now = time.time()
        if not self.logged_in:
            if self.logout_at:
                self.logout_at = None
                self.login_at = now      # yenidən giriş — yeni ölçmə
            elif not self.login_at:
                self.login_at = now
            self._save_meta()
        self.logged_in = True
        self.last_ok = now

    def mark_logout(self, reason=""):
        """Çıxış aşkarlandı: vaxtı yaz, sessiya müddətini ölç (ilk dəfə)."""
        now = time.time()
        self.logged_in = False
        if not self.logout_at:
            self.logout_at = now
            if self.login_at and now > self.login_at:
                self.timeout_s = int(now - self.login_at)
        self._save_meta()
        log_at("GOV", f"Sessiya bitdi ({reason or 'naməlum'}) — ölçülen: "
                      f"{self.timeout_s or '?'} san")

    def timeout_text(self):
        """UI üçün: '~18 dəq' / 'ölçülür…' (heç vaxt təxmin yazmır)."""
        if not self.timeout_s:
            return "ölçülür…"
        mins = self.timeout_s / 60.0
        if mins >= 1:
            return f"~{int(round(mins))} dəq"
        return f"~{self.timeout_s} san"

    def detect_state(self):
        """Səhifə vəziyyəti: 'ok' (giriş var) | 'logged_out' | 'unknown'."""
        try:
            href = self._js("location.href") or ""
        except Exception:
            return "unknown"
        if "mygovid.gov.az" in href and ("/auth" in href or "grant-permission" in href):
            return "logged_out"          # IDP giriş/icazə səhifəsinə atıldı
        try:
            if self._js(self._HAS_INPUT_JS):
                return "ok"
            text = (self._js(self._TEXT_JS) or "").lower()
            if "hesaba daxil olun" in text:
                return "logged_out"
            if self._js(self._APPLY_JS):  # «Müraciət et» var → xidmətə giriş açıqdır
                time.sleep(1.2)
                if self._js(self._HAS_INPUT_JS):
                    return "ok"
        except Exception:
            pass
        return "unknown"

    def keepalive_tick(self):
        """Sessiyanı eyni brauzer kontekstində «toxundurur» (xidmət səhifəsini
        yeniləyir) və çıxış olub-olmadığını yoxlayır."""
        if self.busy or getattr(self, "analyzing", False):
            return None                   # IMEI gönderilir / analiz gedir — pauza
        with self._op_lock:
            if self.busy:
                return None
            if not self.logged_in and not (self._state_data().get("cookies")):
                return None               # heç vaxt giriş olmayıb — Chrome açmırıq
            self.ensure_browser()
            self._goto(gov_service_url())
            st = self.detect_state()
            if st == "ok":
                self.mark_login()
            elif st == "logged_out":
                # saxlanmış sessiya qəbul edilmədi → təmizlə, giriş tələb olunur
                self.mark_logout("səhifə girişə yönləndirdi")
                self.clear_state()
            return st

    SESSION_GAPS = (60, 120, 300, 600, 900, 1200, 1800)   # boş qalma sınaqları (san)

    def analyze_session(self, status_cb, stop):
        """Sessiyanın boş qalmaya nə qədər dözdüyünü ölçür: artan fasilələrlə gözləyir,
        hər fasilədən sonra girişin qalıb-qalmadığına baxır. Nəticə (timeout_s, mətn)."""
        self.analyzing = True
        survived, result = 0, None
        try:
            if not self.logged_in:
                return None, "Əvvəl my.gov.az-a giriş edin"
            for gap in self.SESSION_GAPS:
                t0 = time.time()
                while time.time() - t0 < gap:
                    if stop.is_set():
                        return None, "Analiz dayandırıldı"
                    left = int(gap - (time.time() - t0))
                    status_cb(f"Analiz: {gap // 60 if gap >= 60 else gap} dəq boş qalma, {left} san qalıb")
                    time.sleep(1)
                with self._op_lock:
                    self.ensure_browser()
                    self._goto(gov_service_url())
                    st = self.detect_state()
                if st == "ok":
                    self.mark_login()
                    survived = gap
                    continue
                if st == "logged_out":
                    self.logged_in = False
                    self.logout_at = time.time()
                    self.timeout_s = max(30, survived) if survived else 30
                    self._save_meta()
                    self.clear_state()
                    lo = f"{survived // 60} dəq" if survived >= 60 else "<1 dəq"
                    result = (self.timeout_s,
                              f"Sessiya {lo} – {gap // 60} dəq boş qalanda bağlanır. "
                              f"Toxunma aralığı avtomatik {int(max(15, min(60, self.timeout_s / 3)))} san")
                    break
                return None, "Vəziyyət aydın deyil — sonra yenidən yoxlayın"
            if result is None:
                self.timeout_s = survived
                self._save_meta()
                result = (survived, f"Sessiya {survived // 60} dəq boş qalmağa dözdü. "
                                    f"Mütləq vaxt limiti bu üsulla görünmür")
            return result
        except Exception as e:
            log_error("analyze_session", e)
            return None, f"Analiz xətası: {e}"
        finally:
            self.analyzing = False

    def save_state(self):
        """storage_state (cookie + localStorage) → mygov_state.json.
        Parol, PIN ve SMS kodu HEÇ VAXT yazılmır — girişi istifadeçi özü edir."""
        try:
            self._cmd("DOMStorage.enable")
        except Exception:
            pass
        try:
            cs = self._cmd("Network.getAllCookies").get("cookies", [])
        except Exception:
            cs = []
        cookies = []
        for c in cs:
            if "gov.az" not in (c.get("domain") or ""):
                continue
            if c.get("session") or c.get("expires", -1) <= 0:
                c["expires"] = time.time() + 7 * 86400
            cookies.append({k: c[k] for k in ("name", "value", "domain", "path", "secure",
                                              "httpOnly", "sameSite", "expires") if k in c})
        origins = {}
        for org in ("https://my.gov.az", "https://mygovid.gov.az",
                    "https://asanlogin.my.gov.az", "https://e.customs.gov.az"):
            try:
                r = self._cmd("DOMStorage.getDOMStorageItems",
                              {"storageId": {"securityOrigin": org, "isLocalStorage": True}})
                items = dict(r.get("entries") or [])
                if items:
                    origins[org] = items
            except Exception:
                pass
        data = self._state_data()
        data.update({"saved": time.time(), "cookies": cookies, "origins": origins,
                     "session": {"login_at": self.login_at, "logout_at": self.logout_at,
                                 "timeout_s": self.timeout_s}})
        try:
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception as e:
            log_error("gov_save_state", e)
        try:
            with open(self.cookie_file, "w", encoding="utf-8") as f:
                json.dump(cookies, f)
        except Exception:
            pass

    def load_state(self):
        """Saxlanmış sessiyanı qaytarır. Uğurlu olsa True."""
        try:
            with open(self.state_file, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return False
        for c in data.get("cookies") or []:
            try:
                self._cmd("Network.setCookie", c)
            except Exception:
                pass
        for org, items in (data.get("origins") or {}).items():
            for k, v in (items or {}).items():
                try:
                    self._cmd("DOMStorage.setDOMStorageItem",
                              {"storageId": {"securityOrigin": org, "isLocalStorage": True},
                               "key": k, "value": v})
                except Exception:
                    pass
        s = data.get("session") or {}
        self.login_at = s.get("login_at") or None
        self.logout_at = s.get("logout_at") or None
        self.timeout_s = s.get("timeout_s") or None
        return True

    def clear_state(self):
        """Saxlanmış sessiya rədd edildi — faylları sil (parol/PIN heç vaxt
        saxlanmır). Ölçülmüş müddət yaddaşda qalır ki, UI onu göstərsin."""
        for p in (self.state_file, self.cookie_file):
            try:
                os.remove(p)
            except OSError:
                pass

    # ---- sessiya (cookie) ----
    def _save_cookies(self):
        """Köhnə ad (uyğunluq): artıq tam sessiya saxlanır (cookie + localStorage)."""
        try:
            self.save_state()
        except Exception:
            pass

    def _load_cookies(self):
        try:
            with open(self.cookie_file, encoding="utf-8") as f:
                cs = json.load(f)
            for c in cs:
                self._cmd("Network.setCookie", c)
        except Exception:
            pass

    # ---- səhifə əməliyyatları ----
    _FILL_JS = """(function(v){
      var i=document.querySelector('input[name="imei" i],input[placeholder*="imei" i],input[id*="imei" i],input[aria-label*="imei" i]')||[].slice.call(document.querySelectorAll('input[type=number],input[type=tel],input[type=text]')).filter(function(e){return e.name!=='az'&&!e.closest('header')&&!e.closest('footer')&&e.offsetParent!==null;})[0];
      if(!i)return 'noinput';
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(i,v);
      i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));
      return 'ok';})(%s)"""
    _CLICK_JS = """(function(){
      var bs=[].slice.call(document.querySelectorAll('button,input[type=submit],a.btn'));
      var re=/yoxla|davam|göndər|axtar|sorğu|təsdiq/i;
      for(var k=0;k<bs.length;k++){var b=bs[k];var t=(b.innerText||b.value||'');
        if(re.test(t)&&!b.disabled){b.click();return 'clicked';}}
      var f=document.querySelector('form');if(f){f.requestSubmit?f.requestSubmit():f.submit();return 'form';}
      return 'nobtn';})()"""
    _APPLY_JS = ("(function(){var b=[].slice.call(document.querySelectorAll('button,a')).filter(function(e){"
                 "return (e.innerText||'').toLocaleLowerCase('az').indexOf('müraciət et')>=0;})[0];"
                 "if(b){b.click();return 1;}return 0;})()")
    _SIGNIN_JS = ("(function(){var b=[].slice.call(document.querySelectorAll('button,a')).filter(function(e){"
                  "return (e.innerText||'').toLocaleLowerCase('az').trim()==='daxil olun';})[0];"
                  "if(b){b.click();return 1;}return 0;})()")
    _HAS_INPUT_JS = ("!![].slice.call(document.querySelectorAll('input[name=\"imei\" i],input[placeholder*=\"imei\" i],"
                     "input[type=number],input[type=tel]')).filter(function(e){return e.offsetParent!==null;})[0]")
    _TEXT_JS = "document.body?document.body.innerText:''"
    _CAPTCHA_JS = ("!!document.querySelector('iframe[src*=recaptcha],iframe[src*=hcaptcha],"
                   ".g-recaptcha,.h-captcha,[class*=captcha],[id*=captcha]')")
    # Nəticə pəncərəsini bağlayır ki, növbəti IMEI üçün sahə yenidən görünsün
    _CLOSE_JS = ("(function(){var b=[].slice.call(document.querySelectorAll('button,a')).filter("
                 "function(e){return (e.innerText||'').trim().toLocaleLowerCase('az')==='bağla';})[0];"
                 "if(b){b.click();return 1;}return 0;})()")

    _HAS_CLOSE_JS = ("!![].slice.call(document.querySelectorAll('button,a')).filter("
                     "function(e){return (e.innerText||'').trim().toLocaleLowerCase('az')==='bağla'"
                     "&&e.offsetParent!==null;})[0]")

    _CLEAR_JS = """(function(){
      var i=document.querySelector('input[name="imei" i],input[placeholder*="imei" i],input[id*="imei" i],input[aria-label*="imei" i]');
      if(!i)return 0;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(i,'');
      i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));
      return 1;})()"""

    def _close_modal_once(self):
        """Nəticə pəncərəsi açıqdırsa BİR kliklə bağla (səhifə yenidən AÇILMIR)."""
        try:
            # Sahə modalın arxasında da görünə bilir — «Bağla» varsa HƏMİŞƏ bas
            return bool(self._js(self._CLOSE_JS))
        except Exception:
            return False

    def _submit(self, imei, keywords, visible, loose=False):
        """İMEI-ni yazır, düyməni basır, cavab mətnini qaytarır. (mətn | None)
        Cavab elementi görünən KİMİ qayıdır — sabit gözləmə yoxdur."""
        t0 = time.perf_counter()
        # Sürətli: forma tapılmırsa dərhal qaytar, uzun gözləmə yox
        if not self._wait_js(self._HAS_INPUT_JS, 1.5):
            self._close_modal_once()
            if not self._wait_js(self._HAS_INPUT_JS, 1.0):
                return None
        if self._js(self._CLEAR_JS) != 1:
            return None
        if self._js(self._FILL_JS % json.dumps(imei)) != "ok":
            return None
        # Köhnə nəticə modalı tam bağlansın — yoxsa eyni nəticəli ardıcıl IMEI-lər
        # (məs. ikisi də «Olunub») mətn dəyişməsi kimi tanınmır
        for _ in range(12):
            if not self._js(self._HAS_CLOSE_JS):
                break
            self._js(self._CLOSE_JS)
            time.sleep(0.25)
        modal_before = bool(self._js(self._HAS_CLOSE_JS))
        before = self._js(self._TEXT_JS) or ""
        # Cavab sayğacı: yeni şəbəkə sorğusu = yeni cavab (nəticə mətni əvvəlkiylə eyni
        # ola bilər, məs. ardıcıl iki «Olunub»)
        self._js("performance.clearResourceTimings()")
        self._js(self._CLICK_JS)
        log_at("GOV", f"göndərildi {imei} (+{(time.perf_counter() - t0) * 1000:.0f} ms)")
        limit = 60 if visible else 8   # captcha pəncərəsində 60s, gizlində 8s (əvvəl 240/12)
        end = time.time() + limit
        while time.time() < end:
            time.sleep(0.1)
            text = self._js(self._TEXT_JS) or ""
            fresh = text != before or (not modal_before and self._js(self._HAS_CLOSE_JS))
            if not fresh and (self._js("performance.getEntriesByType('resource').length") or 0) > 0:
                time.sleep(0.5)          # sorğu gəldi — nəticənin yazılmasını gözlə
                text = self._js(self._TEXT_JS) or ""
                fresh = True
            if fresh and any(re.search(k, text, re.I) for k in keywords):
                log_at("GOV", f"cavab {imei}: {(time.perf_counter() - t0) * 1000:.0f} ms")
                return text
            if loose and text != before:
                time.sleep(0.4)
                if (self._js(self._TEXT_JS) or "") == text:
                    return text
            if not visible and self._js(self._CAPTCHA_JS):
                raise _GovCaptcha()
        return None


    def _dump_debug(self):
        """Cavab oxunmayanda səhifənin quruluşunu fayla yazır (səhvi düzəltmək üçün)."""
        try:
            info = self._js("[].map.call(document.querySelectorAll('input,button,select,textarea'),function(e){"
                            "return e.tagName+':'+e.type+':'+e.name+':'+(e.innerText||e.value||'').slice(0,30)"
                            "+':'+(e.offsetParent!==null)}).join('\\n')")
            with open(os.path.join(LOG_DIR, "gov_debug.txt"), "w", encoding="utf-8") as f:
                f.write(f"URL: {self._js('location.href')}\n\nELEMENTLƏR:\n{info}\n\nMƏTN:\n"
                        f"{(self._js(self._TEXT_JS) or '')[:3000]}\n")
        except Exception:
            pass

    @staticmethod
    def _decl_short(text):
        if not text:
            return None
        low = text.lower()
        if re.search(r"deyil|tapılmad|yoxdur|mövcud olmay", low):
            return "Olunmayıb"
        if "mövcuddur" in low:
            return "Olunub"
        return text[:60]

    @staticmethod
    def _pick(text, keywords, maxn=3):
        lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
        out = [l for l in lines if any(re.search(k, l, re.I) for k in keywords)]
        out = [l[:110] for l in out][:maxn]
        return " · ".join(out) if out else None

    # ---- ictimai API ----
    def login_and_check(self, imeis, on_status):
        """Görünən Chrome: giriş -> (parolu saxlamaq üçün fasilə) -> həmin pəncərədə qeydiyyat
        yoxlaması -> bağlanır. Pəncərə girişdən əvvəl bağlansa None qaytarır."""
        if not self.chrome:
            raise RuntimeError("Chrome tapılmadı")
        self._kill()
        self._kill_stale()
        on_status("Chrome açıldı — giriş edin (parolu saxlaya bilərsiniz)")
        self._launch(GOV_LOGIN_URL, True)
        log_at("GOV", "giriş Chrome-u açıldı")
        self._cmd("Network.enable")
        saw_auth = False
        logged = False
        try:
            end = time.time() + 120    # 600s -> 120s (2 dəq)
            last_href = None
            while time.time() < end and self.proc.poll() is None:
                time.sleep(1.0)        # 1.5s -> 1.0s
                try:
                    href = self._js("location.href") or ""
                except Exception as e:
                    log_at("GOV", f"giriş: href oxunmadı: {e}")
                    continue
                if href != last_href:
                    last_href = href
                    log_at("GOV", f"giriş: səhifə {href}")
                if "/auth" in href:
                    saw_auth = True
                elif "mygovid.gov.az" in href:
                    logged = True
                    break
            if not logged:
                log_at("GOV", "giriş: aşkarlanmadı (vaxt bitdi və ya Chrome bağlandı)")
                return None
            if saw_auth:      # giriş indicə edilib — parolu saxlamaq üçün vaxt ver
                for left in range(14, 0, -1):
                    on_status(f"Giriş olundu — parolu saxlayın ({left} san), sonra yoxlama davam edir")
                    time.sleep(1)
            self.mark_login()      # giriş uğurlu — sessiya ölçməsi başlayır
            log_at("GOV", "giriş: sessiya saxlanır")
            self.save_state()
            log_at("GOV", "giriş: my.gov.az xidmətinə keçilir")
            return self._reg_all(imeis, on_status, True)
        finally:
            # Chrome BAĞLANMIR: sessiya proqram bağlanana qədər açıq qalır
            self.alive = self.proc is not None and self.proc.poll() is None

    def check_decl(self, imei, on_status):
        """Gömrük bəyanı (girişsiz, gizli) — mövcud brauzer sessiyasında.
        Hər IMEI üçün yeni pəncərə açılmır. -> mətn | None"""
        if not self.chrome:
            raise RuntimeError("Chrome tapılmadı")
        with self._op_lock:
            self.busy = True
            try:
                on_status("Bəyan yoxlanır…")
                self.ensure_browser()
                kw = [r"bəyannamə", r"tapılmad", r"mövcud"]
                try:
                    self._cmd("Network.enable")
                    if not self._wait_js(self._HAS_INPUT_JS, 1.0):
                        self._goto(GOV_CUSTOMS_URL)   # yalnız saytda deyiliksə
                    text = self._submit(imei, kw, False)
                    return self._decl_short(self._pick(text, [r"bəyannamə", r"tapılmad"]))
                except _GovCaptcha:
                    return self._visible_retry(imei, GOV_CUSTOMS_URL, kw,
                                               [r"bəyannamə", r"tapılmad"], on_status)
            finally:
                self.busy = False
                try:
                    self.save_state()
                except Exception:
                    pass

    def check_reg(self, imeis, on_status):
        """my.gov.az qeydiyyat (gizli) — mövcud sessiyada, yeni pəncərə açmadan.
        -> {'regs': {imei: {...}|None}, 'need_login', 'note'}"""
        if not self.chrome:
            raise RuntimeError("Chrome tapılmadı")
        with self._op_lock:
            self.busy = True
            try:
                self.ensure_browser()
                self._cmd("Network.enable")
                out = self._reg_all(imeis, on_status, False)
                if out.get("need_login"):
                    self.mark_logout("giriş tələb olunur")
                    self.clear_state()
                    out["note"] = ((out.get("note") or "") +
                                   " — my.gov.az girişi tələb olunur (saxlanmış sessiya qəbul edilmədi)").strip(" —")
                else:
                    self.mark_login()
                return out
            finally:
                self.busy = False
                try:
                    self.save_state()
                except Exception:
                    pass

    def check_batch(self, imeis, on_status, should_stop=None, want_decl=True,
                    want_reg=True):
        """BİR brauzer sessiyası, İKİ SƏHİFƏ PARALEL: biri gömrük bəyanı, biri
        my.gov.az qeydiyyatı. Hər səhifə BİR DƏFƏ açılır, batch boyu yenidən
        naviqasiya YOXDUR; hər IMEI üçün sahə doldurulur → yoxlanılır → cavab
        oxunur (lazım olsa modal bir kliklə bağlanır) → növbəti IMEI.
        İki səhifə bir-birini gözləmir (ThreadPoolExecutor)."""
        t0 = time.perf_counter()
        res = {"items": {im: {"decl": None, "reg": None, "note": None, "date": None}
                         for im in imeis},
               "note": None, "stopped": False, "need_login": False}
        stop = should_stop or (lambda: False)
        if not self.chrome:
            raise RuntimeError("Chrome tapılmadı")
        if not imeis:
            return res
        pages = []
        self._op_lock.acquire()
        self.busy = True          # keep-alive pauza etsin (eyni CDP kanalı)
        try:
            self.ensure_browser()          # açıq sessiya varsa onu işlədirik
            jobs = []
            try:
                if want_decl:
                    pages.append(self._new_page(GOV_CUSTOMS_URL, "bəyan"))
                    jobs.append(("decl", pages[-1]))
                if want_reg:
                    pages.append(self._new_page(gov_service_url(), "qeydiyyat"))
                    jobs.append(("reg", pages[-1]))
            except Exception as e:
                log_error("gov_new_page", e)

            def run(kind, page):
                local = {"items": {im: {"decl": None, "reg": None, "note": None,
                                        "date": None} for im in imeis},
                         "note": None, "stopped": False, "need_login": False}
                try:
                    if kind == "decl":
                        page._decl_loop(imeis, local, on_status, stop, goto=False)
                    else:
                        page._reg_loop(imeis, local, on_status, stop, goto=False)
                except _GovCaptcha:
                    local["note"] = f"{kind}: captcha çıxdı — dayandırıldı"
                    local["stopped"] = True
                except Exception as e:
                    log_error(f"gov_{kind}_loop", e)
                    if isinstance(e, OSError):
                        # WinError 10053/10054 və ya "ws bağlandı": Chrome pəncərəsi bağlanıb
                        local["note"] = (f"{kind}: Chrome bağlantısı qopdu — "
                                         f"pəncərəni bağlamayın, təkrar yoxlayın")
                    else:
                        local["note"] = f"{kind}: xəta — {e}"
                log_at("GOV", f"{kind} səhifəsi bitdi: "
                              f"{(time.perf_counter() - t0):.2f} s")
                return kind, local

            if not jobs:
                # yeni pəncərə açılmadı (köhnə Chrome) — bir səhifədə ardıcıl
                if want_decl:
                    self._decl_loop(imeis, res, on_status, stop, goto=True)
                if want_reg and not res["stopped"] and not stop():
                    self._reg_loop(imeis, res, on_status, stop, goto=True)
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as ex:
                    for kind, local in (f.result() for f in
                                        concurrent.futures.as_completed(
                                            [ex.submit(run, k, p) for k, p in jobs])):
                        for im, it in local["items"].items():
                            for k, v in it.items():
                                if v is not None:
                                    res["items"][im][k] = v
                        if local.get("note"):
                            res["note"] = ((res["note"] + "; ") if res["note"]
                                           else "") + local["note"]
                        res["stopped"] = res["stopped"] or local.get("stopped")
                        res["need_login"] = res["need_login"] or local.get("need_login")
            if res["need_login"]:
                self.mark_logout("giriş tələb olunur")
                self.clear_state()
            else:
                self.mark_login()
            mode = ("bəyan+qeydiyyat" if want_decl and want_reg
                    else ("bəyan" if want_decl else "qeydiyyat"))
            log_at("GOV", f"batch {len(imeis)} IMEI, rejim={mode}: "
                          f"{(time.perf_counter() - t0):.2f} s")
        finally:
            for p in pages:
                p.close()
            self.busy = False
            try:
                self.save_state()
            except Exception:
                pass
            self._op_lock.release()
        return res

    def _decl_loop(self, imeis, res, on_status, stop, goto=True):
        """Gömrük bəyanı: səhifə BİR DƏFƏ (goto=True olanda burada açılır),
        sonra hər IMEI üçün yalnız sahə doldurulur və «Yoxla» basılır."""
        kw = [r"bəyannamə", r"tapılmad", r"mövcud"]
        if goto:
            try:
                self._goto(GOV_CUSTOMS_URL)
            except Exception:
                res["note"] = "gömrük saytı açılmadı"
                return
        for i, imei in enumerate(imeis, 1):
            if stop():
                res["stopped"] = True
                return
            on_status(f"Bəyan yoxlanır ({i}/{len(imeis)})…")
            t_im = time.perf_counter()
            item = res["items"][imei]
            try:
                self._close_modal_once()
                text = self._submit(imei, kw, False)
                if text is None:            # toplu rejimdə modal gec bağlanır — bir təkrar
                    time.sleep(1.0)
                    self._close_modal_once()
                    text = self._submit(imei, kw, False)
            except _GovCaptcha:
                res["note"] = "bəyan: captcha çıxdı — dayandırıldı"
                res["stopped"] = True
                return
            if text is None:
                item["note"] = "bəyan: cavab oxunmadı"
            else:
                item["decl"] = self._decl_short(self._pick(text, [r"bəyannamə", r"tapılmad"]))
                item["date"] = _modal_date(text)
                if item["decl"] is None:
                    item["note"] = "bəyan: cavab tanınmadı"
            log_at("GOV", f"bəyan {imei}: {(time.perf_counter() - t_im) * 1000:.0f} ms")

    def _reg_loop(self, imeis, res, on_status, stop, goto=True, visible=False):
        """my.gov.az qeydiyyat: səhifə BİR DƏFƏ açılır, «MÜRACİƏT ET» bir dəfə
        (lazım olsa ikinci dəfə) basılır, sonra hər IMEI yazılıb yoxlanılır.
        Cavab modalı bir kliklə bağlanır — səhifə YENİDƏN AÇILMIR."""
        if goto:
            self._goto(gov_service_url())
        end = time.time() + 15    # 25s -> 15s
        pressed = 0
        signed = False
        idp_until = None
        bounce = 0
        while time.time() < end:
            if stop():
                res["stopped"] = True
                return
            href = self._js("location.href") or ""
            if ("mygovid.gov.az" in href and ("/auth" in href or "grant-permission" in href)
                    and visible and (idp_until is None or time.time() < idp_until)):
                # Visible Chrome: wait until the user finishes login/consent
                # (it used to give up at once with "login required").
                if idp_until is None:
                    idp_until = time.time() + 150
                    on_status("Chrome-da giriş/icazəni tamamlayın — yoxlama avtomatik davam edir")
                end = max(end, time.time() + 15)
                time.sleep(0.5)
                continue
            if "mygovid.gov.az" in href and ("/auth" in href or "grant-permission" in href):
                res["need_login"] = True
                res["note"] = "my.gov.az girişi tələb olunur"
                self.mark_logout("IDP giriş səhifəsi")
                self.clear_state()     # sessiya qəbul edilmədi — yenidən giriş lazımdır
                return
            if (signed and bounce < 3 and "mygovid.gov.az" in href
                    and "/auth" not in href and "grant-permission" not in href):
                # mygov ID is already logged in and left us on its home page
                # instead of returning to my.gov.az: open the service again.
                bounce += 1
                log_at("GOV", f"mygov ID ana səhifəsi — xidmətə qayıdılır ({bounce})")
                self._goto(gov_service_url())
                signed = False
                pressed = 0
                end = max(end, time.time() + 15)
                continue
            if self._js(self._HAS_INPUT_JS):
                self.mark_login()          # sessiya canlıdır (forma açıldı)
                break
            if (not signed and "my.gov.az" in href
                    and "hesaba daxil olun" in (self._js(self._TEXT_JS) or "").lower()):
                signed = True
                self._js(self._SIGNIN_JS)
                continue
            if pressed < 2:
                if self._js(self._APPLY_JS):      # MÜRACİƏT ET — bir/iki dəfə
                    pressed += 1
                    log_at("GOV", "«Müraciət et» basıldı")
            time.sleep(0.15)    # 0.25s -> 0.15s
        else:
            res["note"] = "my.gov.az formu açılmadı"
            self._dump_debug()
            return
        kw = [r"Məlumat\s*\n[\s\S]*?Bağla"]
        for i, imei in enumerate(imeis, 1):
            if stop():
                res["stopped"] = True
                return
            on_status(f"Qeydiyyat yoxlanır ({i}/{len(imeis)})…")
            t_im = time.perf_counter()
            item = res["items"][imei]
            self._close_modal_once()        # əvvəlki nəticə açıqdırsa bir kliklə bağla
            try:
                text = self._submit(imei, kw, False)
                if text is None:            # bir təkrar cəhd
                    time.sleep(1.0)
                    self._close_modal_once()
                    text = self._submit(imei, kw, False)
            except _GovCaptcha:
                res["note"] = "qeydiyyat: captcha çıxdı — dayandırıldı"
                res["stopped"] = True
                return
            modal = _modal_text(text)
            if modal:
                st, label = _reg_parse(modal)
                item["reg"] = {"status": st, "label": label, "raw": modal}
                item["date"] = item.get("date") or _modal_date(modal)
                if not st:
                    item["note"] = "cavab tanınmadı: " + modal[:120]
            elif text is None:
                item["note"] = "qeydiyyat: cavab oxunmadı"
            self._close_modal_once()        # növbəti IMEI üçün sahə geri qayıtsın
            log_at("GOV", f"qeydiyyat {imei}: {(time.perf_counter() - t_im) * 1000:.0f} ms")

    def _reg_all(self, imeis, on_status, visible):
        """Qeydiyyat batch-i BİR səhifədə. Əvvəl hər IMEI üçün `_reg_flow`
        səhifəni YENİDƏN açırdı ("dala-qabağa gəzmə"); indi səhifə bir dəfə
        açılır, qalan IMEI-lər eyni formada yoxlanılır."""
        out = {"regs": {}, "need_login": False, "note": None}
        res = {"items": {im: {"decl": None, "reg": None, "note": None, "date": None}
                         for im in imeis},
               "note": None, "stopped": False, "need_login": False}
        try:
            self._reg_loop(imeis, res, on_status, lambda: False, goto=True, visible=visible)
        except _GovCaptcha:
            out["note"] = "qeydiyyat: captcha çıxdı"
        except Exception as e:
            log_error("reg_all", e)
            out["note"] = f"Xəta: {e}"
        out["need_login"] = res.get("need_login")
        out["note"] = out["note"] or res.get("note")
        for im in imeis:
            out["regs"][im] = (res["items"].get(im) or {}).get("reg")
        return out

    def _visible_retry(self, imei, url, kw, pick_kw, on_status):
        on_status("Captcha çıxdı — açılan Chrome pəncərəsində həll edin")
        try:
            self._save_cookies()
        except Exception:
            pass
        self._kill()
        self._launch(url, True)
        self._cmd("Network.enable")
        self._load_cookies()
        if url == gov_service_url():
            res = {"items": {imei: {"decl": None, "reg": None, "note": None, "date": None}},
                   "note": None, "stopped": False, "need_login": False}
            self._reg_loop([imei], res, on_status, lambda: False, goto=False, visible=True)
            return res["items"][imei].get("reg")
        self._goto(url)
        text = self._submit(imei, kw, True)
        return self._decl_short(self._pick(text, pick_kw))

    def close(self):
        """Proqram bağlanır: sessiyanı diskə yaz və brauzeri bağla."""
        try:
            if self.alive and not self.busy:
                self.save_state()
        except Exception:
            pass
        self._kill()
        self.alive = False


class _GovCaptcha(Exception):
    pass


class _GovPage(GovImeiChecker):
    """Brauzerin BİR pəncərəsi (tab) — öz CDP kanalı, AMMA eyni profil/sessiya.
    Saytla iş yalnız bu pəncərədə gedir: səhifə bir dəfə açılır, batch boyu
    yenidən naviqasiya edilmir. İki pəncərə (bəyan + qeydiyyat) paralel işləyir
    və bir-birini gözləmir."""

    def __init__(self, gov, ws, name="", target_id=""):
        self.gov = gov
        self.ws = ws
        self._id = 0
        self.name = name
        self.target_id = target_id

    def close(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws = None
        try:
            if self.target_id:
                import urllib.request
                urllib.request.urlopen(
                    f"http://127.0.0.1:{self.gov.port}/json/close/{self.target_id}",
                    timeout=3).read()
        except Exception:
            pass

    # sessiya qərarları ana obyektdə verilir (kilid iki pəncərəyə görə)
    def mark_login(self):
        self.gov.logged_in = True
        self.gov.last_ok = time.time()

    def mark_logout(self, reason=""):
        self.gov.logged_in = False
        log_at("GOV", f"Sessiya bitdi ({reason or 'naməlum'}) — "
                      f"ölçülen: {self.gov.timeout_s or '?'} san")

    def clear_state(self):
        pass            # paralel pəncərələr faylı silmir — check_batch qərar verir

    def save_state(self):
        pass

    def _save_cookies(self):
        pass

    def ensure_browser(self, *a, **k):
        return True




class SessionKeeper(threading.Thread):
    """my.gov.az / mygov ID sessiyasını proqram bağlanana qədər aktiv saxlayır.
    Yeni brauzer və ya pəncərə açmır — mövcud sessiyanı eyni kontekstde
    toxundurur (xidmət səhifəsini yenileyir). IMEI yoxlaması gederken pauza
    edir, bitende özü davam edir."""

    def __init__(self, gov, on_state):
        super().__init__(daemon=True)
        self.gov = gov
        self.on_state = on_state
        self._stop = threading.Event()
        self.last_iv = 0
        self.ticked = 0

    def stop(self):
        self._stop.set()

    def interval(self):
        """60 s standart; ölçülen timeout-un 1/3-ündən uzun olmaz, maks 5 deq."""
        try:
            base = int(settings().get("keepalive_s", 60) or 60)
        except Exception:
            base = 60
        t = self.gov.timeout_s or 0
        if t > 0:
            base = min(base, max(15, int(t / 3.0)))
        return max(15, min(base, 300))

    def run(self):
        while not self._stop.is_set():
            self.last_iv = self.interval()
            if self._stop.wait(self.last_iv):
                break
            if not settings().get("keepalive", True):
                continue
            try:
                st = self.gov.keepalive_tick()
            except Exception as e:
                log_error("SessionKeeper", e)
                st = None
            if st:
                self.ticked += 1
                try:
                    self.on_state(st)
                except Exception:
                    pass


def _round_rect_points(x1, y1, x2, y2, r):
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
            x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]


class RoundButton(tk.Canvas):
    """tk.Button əvəzinə oval küncli düymə. .config(text=, state=) dəstəklənir
    ki, mövcud kodun `btn.config(...)` çağırışları dəyişmədən işləsin."""

    def __init__(self, parent, text, command, bg, fg, active_bg, outline,
                 font, height=28, radius=12):
        super().__init__(parent, bg=parent["bg"], highlightthickness=0,
                          height=height, bd=0, cursor="hand2")
        self._cmd = command
        self._bg, self._active_bg, self._fg, self._outline, self._font = (
            bg, active_bg, fg, outline, font)
        self._radius = radius
        self._state = "normal"
        self._text = text
        self._hover = False
        self.bind("<Configure>", self._redraw)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))

    def _set_hover(self, v):
        self._hover = v
        self._redraw()

    def _on_click(self, e):
        if self._state != "disabled" and self._cmd:
            self._cmd()

    def config(self, **kw):
        if "text" in kw:
            self._text = kw.pop("text")
        if "state" in kw:
            self._state = kw.pop("state")
        if "bg" in kw:
            self._bg = kw.pop("bg")
        self._redraw()

    configure = config

    def _redraw(self, _e=None):
        self.delete("all")
        w = self.winfo_width() or 100
        h = self.winfo_height() or 28
        r = min(self._radius, h // 2)
        fill = self._active_bg if (self._hover and self._state != "disabled") else self._bg
        pts = _round_rect_points(1, 1, w - 1, h - 1, r)
        self.create_polygon(pts, smooth=True, fill=fill, outline=self._outline, width=1)
        fg = self._fg if self._state != "disabled" else "#777777"
        self.create_text(w // 2, h // 2, text=self._text, fill=fg, font=self._font)


class App:
    BG = "#16181d"          # dərin tünd fon
    FG = "#4fd1c0"          # firuzəyi vurğu
    INFO_FG = "#4fd1c0"     # telefon məlumatı — firuzəyi (reboot düyməsi rəngi)
    # Yazı rejimində fon bu rəngdədir və Windows onu tam şəffaf göstərir —
    # ekranda yalnız yazı qalır. Rəng heç yerdə başqa məqsədlə işlənmir.
    CLEAR_BG = "#010203"
    STATUS_FG = "#8b919c"
    BAR_BG = "#1b1e24"      # başlıq zolağı
    BTN_BG = "#20232a"      # düymə/plitə fonu
    BTN_ACTIVE_BG = "#2b2f39"
    ACCENT = "#4fd1c0"      # firuzəyi vurğu (yalnız oxu, ikonlar, qoşulu nişan)
    WARN = "#e0a84f"        # narıncı — yaz+oxu (diqqət rejimi)
    LINE = "#2c3039"        # nazik haşiyə/ayırıcı
    MUT = "#8b919c"         # tutqun yazı
    TOP_Y = 48              # yuxarıdan məsafə — digər pəncərələrin ✕ düymələrini örtməsin
    BAD = "#ff5c5c"         # xəbərdarlıq / köhnə yamaq — qırmızı
    EMPTY_MSG = "Telefon qoşulmasını gözləyirəm..."

    def __init__(self, root):
        self.root = root
        root.title("Telefon Detektoru")
        root.attributes("-topmost", True)
        root.overrideredirect(True)   # Windows-un ağ başlıq zolağını götürür
        # Pəncərənin ölçüsünü istifadəçi dəyişə bilməsin — qəzaya
        # səbəb olan "çəkib-böyütmə" buradan aradan qalxır.
        root.resizable(False, False)

        width, height = 286, 248
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        x = screen_w - width          # tam pəncərə sağ kənara söykənir
        y = self.TOP_Y
        # Açılışda TAM pəncərə görünmür: ekranın SAĞ kənarında nazik şaquli
        # zolaq (ortasında kiçik "‹" oxu) dayanır. Tam proqram yalnız ona
        # KLİKLƏ (ve ya qısayolla) sağ tərəfdən açılır — iş masasını örtmür.
        self.MINI_W, self.MINI_H = 16, 72
        self.MINI_X, self.MINI_Y = self._mini_pos()
        root.geometry(f"{self.MINI_W}x{self.MINI_H}+{self.MINI_X}+{self.MINI_Y}")
        root.configure(bg=self.BG)
        try:
            root.wm_attributes("-transparentcolor", self.CLEAR_BG)
        except tk.TclError:
            pass   # dəstəklənmirsə, fon sadəcə qara qalır

        # Üç görünüş:
        #   "mini" — telefon yoxdur: kiçik "● 0" nişanı
        #   "text" — telefon qoşulub: yalnız məlumat yazısı (düymələrsiz)
        #   "full" — siçan üstünə gələndə: tam proqram (düymələr və s.)
        self.FULL_W, self.FULL_H = width, height
        self._cur_w, self._cur_h = self.MINI_W, self.MINI_H
        # Pəncərənin sağ kənarı və yuxarısı yaddaşda saxlanır: winfo_x()
        # pəncərə hələ çəkilməmiş 0 qaytarır və pəncərə sol küncə qaçırdı
        self._right, self._top = x + width, y
        self.view = "full"
        self._busy = False
        self._leave_job = None
        self._hold_until = 0.0     # yeni telefon qoşulanda pəncərə bu vaxta qədər açıq qalır
        self._autohide_job = None
        self.AUTOHIDE_MS = 1500    # mausu pəncərədən çəkəndə 1.5 saniyə sonra nişana yığışır

        self.full = tk.Frame(root, bg=self.BG)
        self.full.pack(fill="both", expand=True)

        # Fon şəffaf (CLEAR_BG Windows tərəfindən görünməz edilir), yazı qızılı
        # + nazik qara kontur (açıq fonda da oxunsun). Label kontur verə bilmədiyi
        # üçün Canvas işlədirik.
        self._mini_font = tkfont.Font(root=root, family=UI_FONT, size=11, weight="bold")
        self.mini = tk.Canvas(root, bg=self.CLEAR_BG, highlightthickness=0, bd=0,
                              width=self.MINI_W, height=self.MINI_H, cursor="hand2")
        self._draw_mini()
        # Yazı rejimi: şəffaf fonda ağ yazı + nazik qara kontur — açıq rəngli
        # pəncərələrin üstündə də oxunsun
        self.text_font = tkfont.Font(root=root, family="Consolas", size=10, weight="bold")
        self.textview = tk.Canvas(root, bg=self.BG, highlightthickness=1, bd=0,
                                  highlightbackground=self.LINE)
        # Küncdəki nişana KLİK tam proqramı açır (istifadəçi özü açır).
        # Yalnız siçanın keçmesi ilə açılmır — təsadüfen açılıb qapanmasın.
        # Nişan SÜRÜKLƏNƏ BİLƏR (şaquli, sağ kənarda qalır). Klik → panel;
        # sürüşmə 4 px-dən çoxdursa klik sayılmır (təsadüfi açılma yoxdur).
        self._drag = None
        self._badge_save_job = None
        self.mini.bind("<ButtonPress-1>", self._mini_press)
        self.mini.bind("<B1-Motion>", self._mini_motion)
        self.mini.bind("<ButtonRelease-1>", self._mini_release)
        self.mini.bind("<Button-3>", self._mini_menu)
        self._setup_mini_bindings()
        self.textview.bind("<Button-1>", self._open_full)
        self.textview.bind("<Enter>", lambda e: self._open_full())

        # Başlıq zolağı: solda ● A-SERVICE loqosu, sağda versiya çipi + ✕.
        # Zolaqdan (və loqodan) tutub pəncərəni sürükləmək olur.
        bar = tk.Frame(self.full, bg=self.BAR_BG, height=22)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        dot = tk.Label(bar, text="●", bg=self.BAR_BG, fg=self.ACCENT,
                       font=(UI_FONT, 7))
        dot.pack(side="left", padx=(9, 5))
        brand = tk.Label(bar, text="A-SERVICE", bg=self.BAR_BG, fg=self.INFO_FG,
                         font=(UI_FONT, 8, "bold"))
        brand.pack(side="left")
        close_lbl = tk.Label(bar, text="✕", bg=self.BAR_BG, fg=self.MUT,
                             font=(UI_FONT, 8), cursor="hand2")
        close_lbl.pack(side="right", padx=7)
        close_lbl.bind("<Button-1>", lambda e: self.on_close())
        close_lbl.bind("<Enter>", lambda e: close_lbl.config(fg="#ff6b6b"))
        close_lbl.bind("<Leave>", lambda e: close_lbl.config(fg=self.MUT))
        gear = tk.Label(bar, text="⚙", bg=self.BAR_BG, fg=self.MUT,
                        font=("Segoe UI Symbol", 10), cursor="hand2")
        gear.pack(side="right", padx=(0, 2))
        gear.bind("<Button-1>", lambda e: self.open_settings())
        gear.bind("<Enter>", lambda e: gear.config(fg=self.ACCENT))
        gear.bind("<Leave>", lambda e: gear.config(fg=self.MUT))
        ver_chip = tk.Label(bar, text=APP_RELEASE, bg=self.BTN_BG, fg=self.MUT,
                            font=(UI_FONT, 7), padx=6, pady=1)
        ver_chip.pack(side="right", padx=(0, 7))
        self._drag = (0, 0)
        for w in (bar, dot, brand):
            w.bind("<Button-1>", self._start_drag)
            w.bind("<B1-Motion>", self._do_drag)

        # Yuxarıdakı plitələr: Qurğu meneceri və Tapşırıq meneceri
        btn_row = tk.Frame(self.full, bg=self.BG)
        btn_row.pack(fill="x", padx=6, pady=(6, 0))
        self._tile(btn_row, "Qurğu meneceri", self.open_device_manager).pack(
            side="left", expand=True, fill="x", padx=(0, 3))
        self._tile(btn_row, "Tapşırıq meneceri", self.open_task_manager).pack(
            side="left", expand=True, fill="x", padx=(3, 0))

        # Bir sətir, yarı-yarı: solda universal reboot (iPhone + ↻), sağda Baza yenilə.
        # Segoe MDL2 Assets ikon şrifti: E8EA=CellPhone, E72C=Refresh.
        rec_row = tk.Frame(self.full, bg=self.BG)
        rec_row.pack(fill="x", padx=6, pady=(6, 0))
        self.btn_exit_recovery = tk.Button(
            rec_row, text="  ", command=self.exit_recovery,
            font=("Segoe MDL2 Assets", 12), bg=self.BTN_BG, fg=self.ACCENT,
            activebackground=self.BTN_ACTIVE_BG, activeforeground=self.ACCENT,
            relief="flat", borderwidth=0, highlightthickness=1,
            highlightbackground=self.LINE, highlightcolor=self.LINE,
            cursor="hand2", padx=6, pady=3)
        self.btn_exit_recovery.pack(side="left", expand=True, fill="x", padx=(0, 3))
        self.btn_update_db = self._tile(rec_row, "Baza yenilə", self.update_db)
        self.btn_update_db.pack(side="left", expand=True, fill="x", padx=(3, 0))

        # TEST öz sətrində — pəncərə 286px sabit enli, 3-cü düymə əvvəlki
        # sətirdə "Baza yenilə"-ni kənara çıxarıb görünməz edirdi.
        test_row = tk.Frame(self.full, bg=self.BG)
        test_row.pack(fill="x", padx=6, pady=(6, 0))
        self.btn_test = RoundButton(test_row, "TEST", self.open_test_panel,
                                     bg=self.BTN_BG, fg=self.INFO_FG,
                                     active_bg=self.BTN_ACTIVE_BG, outline=self.LINE,
                                     font=(UI_FONT, 8))
        self.btn_test.pack(fill="x")

        # Qeydiyyat / CSC / Yenilə: bir sətirdə yan-yana.
        action_row = tk.Frame(self.full, bg=self.BG)
        action_row.pack(fill="x", padx=6, pady=(6, 0))
        self._tile(action_row, "Qeydiyyat", self.check_imei, font=(UI_FONT, 7)).pack(
            side="left", expand=True, fill="x", padx=(0, 2))
        self._tile(action_row, "CSC", self.change_csc_dialog, font=(UI_FONT, 7)).pack(
            side="left", expand=True, fill="x", padx=2)
        self._tile(action_row, "İMEI", self.open_imei_menu, font=(UI_FONT, 7)).pack(
            side="left", expand=True, fill="x", padx=2)
        self._tile(action_row, "Yenilə", self.refresh_devices, font=(UI_FONT, 7)).pack(
            side="left", expand=True, fill="x", padx=(2, 0))

        # Sessiya nəzarəti əsas ekranda GÖSTƏRİLMİR — yalnız Ayarlar pəncərəsində
        # («Sessiya aktiv» düyməsi + «Sessiya yoxlama aralığı»).

        # Status: kiçik "pill"-lər (MTP / Fastboot / Baza). Keçici mesajlar
        # (Reboot edilir..., Baza nəticəsi) tək tutqun sətir kimi görünür.
        self.status_var = tk.StringVar(value="Başladılır...")
        self.status_frame = tk.Frame(self.full, bg=self.BG)
        self.status_frame.pack(fill="x", padx=6, pady=(7, 2))
        self.status_var.trace_add("write",
                                  lambda *a: self._render_status(self.status_var.get()))
        self._render_status(self.status_var.get())

        # Aşağıda: D diski seqment keçidi — yalnız oxu (firuzəyi) / yaz+oxu (narıncı)
        d_row = tk.Frame(self.full, bg=self.BG)
        d_row.pack(side="bottom", fill="x", padx=6, pady=(0, 6))
        self.btn_d_ro = tk.Button(d_row, text="D: yalnız oxu", command=lambda: self.set_d_mode(True),
                                  font=(UI_FONT, 8), relief="flat", borderwidth=0,
                                  highlightthickness=1, highlightbackground=self.LINE,
                                  highlightcolor=self.LINE, cursor="hand2", padx=6, pady=5)
        self.btn_d_ro.pack(side="left", expand=True, fill="x", padx=(0, 3))
        self.btn_d_rw = tk.Button(d_row, text="D: yaz + oxu", command=lambda: self.set_d_mode(False),
                                  font=(UI_FONT, 8), relief="flat", borderwidth=0,
                                  highlightthickness=1, highlightbackground=self.LINE,
                                  highlightcolor=self.LINE, cursor="hand2", padx=6, pady=5)
        self.btn_d_rw.pack(side="left", expand=True, fill="x", padx=(3, 0))

        body = tk.Frame(self.full, bg=self.BG)
        body.pack(fill="both", expand=True, padx=6, pady=(2, 4))

        # Qəsdən scrollbar yoxdur (sağda ağ zolaq kimi görünüb pozurdu) —
        # Text üzərində siçanın təkəri ilə yenə də sürüşdürmək mümkündür.
        self.text = tk.Text(
            body, wrap="none", font=("Consolas", 10),
            bg=self.BG, fg=self.INFO_FG, insertbackground=self.INFO_FG,
            selectbackground="#3a6ea5", relief="flat", borderwidth=0,
        )
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("bad", foreground=self.BAD)
        self.text.tag_configure("sens", underline=True)
        self.text.tag_bind("sens", "<Button-1>", lambda e: self._toggle_sensors())
        self.text.tag_bind("sens", "<Enter>", lambda e: self.text.config(cursor="hand2"))
        self.text.tag_bind("sens", "<Leave>", lambda e: self.text.config(cursor=""))
        self.text.tag_configure("detl", underline=True)
        self.text.tag_bind("detl", "<Button-1>", lambda e: self._toggle_detail_open())
        self.text.tag_bind("detl", "<Enter>", lambda e: self.text.config(cursor="hand2"))
        self.text.tag_bind("detl", "<Leave>", lambda e: self.text.config(cursor=""))
        self._detail_open = False

        # Mətni siçanla kopyalamaq: sürüşdürüb seç → sağ klik "Kopyala"
        # (və ya Ctrl+C); "Hamısını kopyala" bütün bloku götürür
        self.text.bind("<Button-1>", lambda e: self.text.focus_set(), add="+")
        self.text.bind("<Control-c>", self._copy_selection)
        self.text.bind("<Control-C>", self._copy_selection)
        self._start_hotkey()
        self.copy_menu = tk.Menu(root, tearoff=0)
        self.copy_menu.add_command(label="Kopyala", command=self._copy_selection)
        self.copy_menu.add_command(label="Hamısını kopyala", command=self._copy_all)
        self.copy_menu.add_command(label="Yalnız IMEI-ləri kopyala", command=self._copy_imeis)
        self.copy_menu.add_command(label="Naməlum cihazı öyrət…", command=self._learn_unknown)
        self.text.bind("<Button-3>", self._show_copy_menu)

        # Hazırda qoşulu olan cihazlar: dev_id -> göstərilən sətir
        self._active = {}
        # Məlumat pəncərəsi (5 s): hansı cihaz üçün artıq gösterilib
        self._popup_seen = set()
        self._info_win = None
        self._info_lbl = None
        self._popup_job = None
        self._popup_text = ""
        self._gov = GovImeiChecker()
        # Sessiya nəzarəti: my.gov.az girişini proqram bağlanana qədər aktiv saxla
        self._gov.on_state = self._sess_cb
        self.keeper = SessionKeeper(self._gov, self._sess_cb)
        self.keeper.start()
        self._gov_res = {}      # imei -> {'decl','reg','note'}
        self._gov_busy = False
        self._gov_prompted = False
        self._sensors_open = False
        self._gov_tried = set()
        self._gov_queue = []      # növbədə gözləyən IMEI-lər (bir-bir yoxlanılır)
        self._render()

        self._wmi_status = ""
        self._fastboot_status = ""
        self._db_status = ModelDbUpdater._status()
        # Model bazası ilk telefon gələnə qədər gözləmədən arxa planda yüklənsin
        threading.Thread(target=_model_db, daemon=True).start()

        self.watcher = DeviceWatcher(self.on_detect, self.on_wmi_status, self.on_remove)
        self.watcher.start()

        self.fastboot_watcher = FastbootWatcher(self.on_detect, self.on_fastboot_status, self.on_remove)
        self.fastboot_watcher.start()

        self.adb_watcher = ADBWatcher(self.on_detect, self.on_remove)
        self.adb_watcher.start()

        self.iphone_watcher = IPhoneWatcher(self.on_detect, self.on_remove)
        self.iphone_watcher.start()

        # Samsung/Apple xaric generic MTP telefonların adını göstərir
        self.mtp_watcher = MtpWatcher(self.on_detect, self.on_remove)
        self.mtp_watcher.start()

        # Telefon modelləri bazası həftədə bir dəfə avtomatik yenilənir
        self.db_updater = ModelDbUpdater(self.on_db_status)
        self.db_updater.start()

        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.apply_theme()
        self._poll_d()
        if settings().get("hotkey", True):
            HotkeyThread(lambda: self.root.after(0, self.toggle_full)).start()
        self._mini_state = "idle"
        self._mini_job = None
        # Standart: küncdə kiçik nişan (ayarlardan "Kiçik pəncərə" söndürüle biler)
        if settings().get("start_mini", True):
            self._show(self._idle_view())
        else:
            self._show("full")
        self._sess_update()
        self.root.after(15000, self._sess_tick)   # sessiya sətrini yenilə
        self._hover_poll()
        self._mini_poll()
        csc_db_sync()
        self.root.after(60000, self._update_tick)
        self.root.after(300, self._i18n_tick)

    # ---- görünüşlər: mini / text / full ----
    def _place(self, w, h):
        # sağ kənar yerində qalır, pəncərə sola doğru böyüyür/kiçilir
        x = max(0, self._right - w)
        self.root.geometry(f"{w}x{h}+{x}+{self._top}")
        self._cur_w, self._cur_h = w, h

    DRAG_EPS = 4          # bundan az sürüşmə KLİK sayılır

    def _monitor_rect_tk(self):
        """Nişanın ÜZƏRİNDƏ olduğu monitorun sərhədləri, Tk ilə EYNİ vahiddə.
        Win32 fiziki piksel verir; Tk miqyası ilə vurulur ki, DPI qarışmasın.
        Monitor tapılmazsa (çıxarılıb) əsas ekrana düşür."""
        try:
            import ctypes
            u = ctypes.windll.user32

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                            ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

            class POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            u.MonitorFromPoint.restype = ctypes.c_void_p
            u.MonitorFromPoint.argtypes = [POINT, ctypes.c_ulong]
            u.GetMonitorInfoW.restype = ctypes.c_bool
            u.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
            pt = POINT()
            u.GetCursorPos(ctypes.byref(pt))
            hmon = u.MonitorFromPoint(pt, 2)          # MONITOR_DEFAULTTONEAREST
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if not hmon or not u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                raise OSError("monitor")
            phys_w = u.GetSystemMetrics(0) or 1       # fiziki əsas ekran eni
            scale = self.root.winfo_screenwidth() / float(phys_w)
            m = mi.rcMonitor
            return (int(m.left * scale), int(m.top * scale),
                    int(m.right * scale), int(m.bottom * scale))
        except Exception:
            return (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())

    def _clamp_badge_y(self, y, rect=None):
        """Nişanın TAMAMI görünən monitor daxilində qalsın: yuxarıdan 6 px,
        aşağıdan taskbar üçün 60 px boşluq (köhnə davranış)."""
        left, top, right, bottom = rect or self._monitor_rect_tk()
        lo = top + 6
        hi = max(lo, bottom - self.MINI_H - 60)
        return max(lo, min(int(y), hi))

    def _badge_fraction(self):
        """Saxlanılan pay: 0..1; yoxdursa/pozulubsa None (standart 0.40)."""
        try:
            f = settings().get("badge_pos")
            f = float(f)
            return f if 0.0 <= f <= 1.0 else None
        except Exception:
            return None

    def _mini_pos(self):
        """Sağ kənar zolağının (x, y) mövqeyi: sağ kənara sıfır boşluq;
        hündürlük saxlanmış paydan (badge_pos), yoxsa 0.40-dan götürülür."""
        left, top, right, bottom = self._monitor_rect_tk()
        x = max(0, right - self.MINI_W)               # sağ kənara söykənir
        frac = self._badge_fraction()
        if frac is None:
            frac = 0.40
        h = max(1, bottom - top)
        return x, self._clamp_badge_y(top + int(h * frac), (left, top, right, bottom))

    def _place_mini(self):
        """Kiçik zolaq sağ kənarda dayanır (iş masasını örtmür) — mövqeyi
        saxlanmış/çəkilmiş yerdən götürür, ekran xaricində qalmır."""
        left, top, right, bottom = self._monitor_rect_tk()
        self.MINI_Y = self._clamp_badge_y(getattr(self, "MINI_Y", top + 6),
                                          (left, top, right, bottom))
        self.MINI_X = max(0, right - self.MINI_W)
        # Panel açılanda nişanın hizasından başlasın (boşluq/üst-üstə düşmə olmasın)
        self._right, self._top = right, self.MINI_Y
        self.root.geometry(f"{self.MINI_W}x{self.MINI_H}+{self.MINI_X}+{self.MINI_Y}")
        self._cur_w, self._cur_h = self.MINI_W, self.MINI_H

    # ---- nişan yazıları: hover → "A-SERVICE"; çəkiləndə 3 san şaquli yazı ----
    def _mini_cancel_job(self):
        job = getattr(self, "_mini_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
            self._mini_job = None

    def _mini_reset(self):
        """Nişan adi hala (nazik zolaq + ox) qayıdır."""
        self._mini_cancel_job()
        self._mini_state = "idle"
        self.mini.config(width=self.MINI_W, height=self.MINI_H)
        self._draw_mini()
        self._place_mini()

    def _mini_end_vertical(self):
        self._mini_job = None
        if self.view == "mini" and getattr(self, "_mini_state", "idle") == "vert":
            self._mini_reset()

    def _mini_hover(self):
        """Siçan nişanın üstündə: normal (üfüqi) A-SERVICE yazısı. Klik → proqram açılır."""
        if self.view != "mini" or isinstance(getattr(self, "_drag", None), dict):
            return
        self._mini_cancel_job()
        self._mini_state = "hover"
        w, h = 116, 28
        c = self.mini
        c.delete("all")
        c.config(width=w, height=h)
        c.create_rectangle(0, 0, w - 1, h - 1, fill=self.BG, outline=self.ACCENT)
        c.create_text(w // 2, h // 2, text="A-SERVICE", fill=self.INFO_FG,
                      font=(UI_FONT, 10, "bold"))
        left, top, right, bottom = self._monitor_rect_tk()
        py = self.root.winfo_pointery()
        y = max(top, min(py - h // 2, bottom - h))      # siçan yazının ortasında qalsın
        self.root.geometry(f"{w}x{h}+{max(0, right - w)}+{y}")
        # yazı görünəndən az sonra siçan hələ üstündədirsə proqram özü açılır
        self.root.after(450, self._mini_open_if_inside)

    def _mini_open_if_inside(self):
        if (self.view == "mini" and getattr(self, "_mini_state", "") == "hover"
                and settings().get("badge_mode", "click") == "hover"
                and not isinstance(getattr(self, "_drag", None), dict) and self._mouse_inside()):
            self._open_full()

    def _mini_vertical(self):
        """Siçan çəkiləndə / yığışanda: şaquli A-SERVICE 3 saniyə, sonra balaca ox."""
        if self.view != "mini":
            return
        self._mini_cancel_job()
        self._mini_state = "vert"
        letters = "A-SERVICE"
        step = 15
        w, h = 22, len(letters) * step + 8
        c = self.mini
        c.delete("all")
        c.config(width=w, height=h)
        f = (UI_FONT, 9, "bold")
        for i, ch in enumerate(letters):
            x, y = w // 2, 4 + step // 2 + i * step
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                c.create_text(x + dx, y + dy, text=ch, font=f, fill="#000000")
            c.create_text(x, y, text=ch, font=f, fill="#ffffff")
        left, top, right, bottom = self._monitor_rect_tk()
        y0 = max(top, min(self.MINI_Y + (self.MINI_H - h) // 2, bottom - h))
        self.root.geometry(f"{w}x{h}+{max(0, right - w)}+{y0}")
        self._mini_job = self.root.after(3000, self._mini_end_vertical)

    def _mini_poll(self):
        """Şəffaf nişanda siçan hadisələri etibarsızdır — siçanın yerini özümüz yoxlayırıq."""
        try:
            if self.view == "mini" and not isinstance(getattr(self, "_drag", None), dict):
                st = getattr(self, "_mini_state", "idle")
                inside = self._mouse_inside()
                if inside and st != "hover":
                    self._mini_hover()
                elif not inside and st == "hover":
                    self._mini_vertical()
        except Exception as e:
            log_error("mini_poll", e)
        self.root.after(120, self._mini_poll)

    # ---- nişanı sürükləmə (şaquli, sağ kənara bağlı) ----
    def _mini_press(self, event):
        self._drag = {"y0": event.y_root, "win_y0": self.MINI_Y, "moved": False}
        return None

    def _mini_motion(self, event):
        d = getattr(self, "_drag", None)
        if not d or self.view != "mini":
            return None
        if settings().get("badge_pinned"):
            return "break"                 # sabitlənib — sürüklənmir
        dy = event.y_root - d["y0"]
        if not d["moved"] and abs(dy) <= self.DRAG_EPS:
            return None                    # hələ klik sayılır
        d["moved"] = True
        if getattr(self, "_mini_state", "idle") != "idle":
            self._mini_reset()
        left, top, right, bottom = self._monitor_rect_tk()
        self.MINI_Y = self._clamp_badge_y(d["win_y0"] + dy, (left, top, right, bottom))
        self.MINI_X = max(0, right - self.MINI_W)
        self._right, self._top = right, self.MINI_Y
        self.root.geometry(f"{self.MINI_W}x{self.MINI_H}+{self.MINI_X}+{self.MINI_Y}")
        return "break"

    def _mini_release(self, event):
        d = getattr(self, "_drag", None)
        self._drag = None
        if d and d["moved"]:
            # Yazı hər hərəkətdə deyil — sürüşmə bitəndən 400 ms sonra
            if getattr(self, "_badge_save_job", None):
                try:
                    self.root.after_cancel(self._badge_save_job)
                except Exception:
                    pass
            self._badge_save_job = self.root.after(400, self._save_badge_pos)
            return "break"
        self._open_full()                  # sürüşmə yoxdur → adi klik
        return "break"

    def _save_badge_pos(self):
        """Mövqeni pay (0..1) kimi saxla — başqa monitor/ölçü üçün də yerində."""
        self._badge_save_job = None
        try:
            left, top, right, bottom = self._monitor_rect_tk()
            h = max(1, bottom - top)
            settings()["badge_pos"] = round((self.MINI_Y - top) / float(h), 4)
            save_settings()
        except Exception as e:
            log_error("badge_pos_save", e)

    def _toggle_badge_pin(self):
        pinned = not bool(settings().get("badge_pinned"))
        try:
            settings()["badge_pinned"] = pinned
            save_settings()
        except Exception as e:
            log_error("badge_pin", e)
        self._save_badge_pos()
        self._draw_mini()
        log_note("Nişan", "sabitlənib" if pinned else "sabitlik götürüldü")

    def _mini_menu(self, event):
        """Sağ düymə: Sabit saxla / Sabitliyi götür, Yenilə, Ayarlar, Bağla."""
        pinned = bool(settings().get("badge_pinned"))
        m = tk.Menu(self.root, tearoff=0, bg=self.BTN_BG, fg=self.INFO_FG,
                    activebackground=self.BTN_ACTIVE_BG, activeforeground=self.INFO_FG,
                    bd=0)
        m.add_command(label=L("Sabitliyi götür" if pinned else "Sabit saxla"),
                      command=self._toggle_badge_pin)
        m.add_separator()
        m.add_command(label=L("Yenilə"), command=self.refresh_devices)
        m.add_command(label=L("Ayarlar"), command=self.open_settings)
        m.add_separator()
        m.add_command(label=L("Bağla"), command=self.on_close)
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                m.grab_release()
            except Exception:
                pass
        return "break"

    def _open_full(self, event=None):
        """Nişana klik / qısayol: tam proqram açılır ve 10 s toxunulmaz qalır
        (siçan hələ nişanın üstündedir — derhal gizlenmesin)."""
        self._hold_until = time.time() + self.AUTOHIDE_MS / 1000
        # Tam pəncərə ekranın ORTASINDA açılsın (badge-in hündürlüyündən asılı deyil)
        left, top, right, bottom = self._monitor_rect_tk()
        self._top = max(top, top + (bottom - top - self.FULL_H) // 2)
        self._show("full")

    MAX_INFO_LINES = 30   # bundan çox sətir olarsa mətn sürüşdürülür

    def _info_lines(self):
        """Mətn sahəsinə lazım olan sətir sayı — uzun sətirlərin sarınması da sayılır."""
        if not hasattr(self, "_measure_font"):
            self._measure_font = tkfont.Font(root=self.root, font=self.text.cget("font"))
        f = self._measure_font
        # en: pəncərə − body padx (6+6) − bir simvol ehtiyat (söz sarınması üçün)
        avail = max(50, self.FULL_W - 12 - f.measure("W"))
        n = 0
        for line in self._display_text().split("\n"):
            w = f.measure(line) if line else 0
            n += max(1, -(-w // avail))
        return n

    def _full_height(self):
        """Tam görünüşün hündürlüyü məlumata görə: çox yazı → aşağı doğru böyüyür,
        az yazı → kiçilir. Ekranın altından çıxmır."""
        lines = max(1, min(self._info_lines(), self.MAX_INFO_LINES))
        self.text.config(height=lines)
        self.full.update_idletasks()
        h = self.full.winfo_reqheight()
        return max(120, min(h, self.root.winfo_screenheight() - self._top - 40))

    def _idle_view(self):
        """Siçan üstündə deyilkən həmişə kiçik A-SERVICE nişanı (yazı qutusu ləğv edildi)."""
        return "mini"

    def _show(self, view):
        if view == "text" and not self._active:
            view = "mini"
        for w in (self.full, self.mini, self.textview):
            w.pack_forget()
        prev = self.view
        self.view = view
        if view == "full":
            self._cancel_autohide()      # istifadəçi işləyir — açıq qalsın
            self._hide_info_popup()      # məlumat pəncərəsi üstde qalmasın
            self.full.pack(fill="both", expand=True)
            self._slide_down(self._full_height())   # yuxarıdan aşağı süzülür
            self._watch_leave()
        elif view == "text":
            w, h = self._draw_outlined_text(self._display_text())
            self.textview.config(width=w, height=h)
            self.textview.pack(fill="both", expand=True)
            self._place(w, h)
            self._schedule_autohide()    # 5 saniyə sonra nişana yığışsın
        else:
            self._cancel_autohide()
            self.mini.pack(fill="both", expand=True)
            self._mini_reset()
            if prev in ("full", "text"):
                self._mini_vertical()    # yığışanda 3 san şaquli A-SERVICE

    def _slide_down(self, target, steps=8, delay=14):
        """Pəncərə yuxarıdan aşağı doğru süzülərək açılır (hündürlük artır)."""
        if getattr(self, "_slide_job", None):
            try:
                self.root.after_cancel(self._slide_job)
            except Exception:
                pass
        start = 26
        if target <= start:
            self._place(self.FULL_W, target)
            return

        def step(i):
            h = start + (target - start) * i // steps
            self._place(self.FULL_W, h)
            if i < steps:
                self._slide_job = self.root.after(delay, step, i + 1)
            else:
                self._slide_job = None
        step(0)

    def _schedule_autohide(self, delay=None):
        """Avtomatik bağlama təyin et. delay=None → AUTOHIDE_MS (10s), başqa → verilən ms."""
        self._cancel_autohide()
        if delay is None:
            delay = self.AUTOHIDE_MS
        self._autohide_job = self.root.after(delay, self._autohide)

    def _cancel_autohide(self):
        if self._autohide_job:
            try:
                self.root.after_cancel(self._autohide_job)
            except Exception:
                pass
            self._autohide_job = None

    def _autohide(self):
        """Məlumat 5 saniyə göründü — nişana (A-SERVICE) yığışdır.
        Siçan hələ üstündədirsə yığışdırma, bir az sonra yenə yoxla."""
        self._autohide_job = None
        if self._mouse_inside():
            self._schedule_autohide()
            return
        if self.view == "text":
            self._show("mini")

    def _draw_mini(self):
        """Sağ kənar zolağı: nazik şaquli XƏTT + ortada kiçik "‹" oxu.
        Fon şəffafdır (CLEAR_BG) — yalnız xətt və ox görünür; kliklə tam
        proqram sağ tərəfdən açılır. Rejimə görə (hover/click) davranış dəyişir."""
        c = self.mini
        c.delete("all")
        cx, cy = self.MINI_W // 2, self.MINI_H // 2
        # sağ kənardaki nazik xətt (demək olar bütün hündürlük boyu)
        c.create_line(self.MINI_W - 2, 4, self.MINI_W - 2, self.MINI_H - 4,
                      fill="#ffffff", width=1)
        # ortada "‹" oxu — qara kontur + ağ daxil (açıq fonda da oxunsun)
        for dx, dy in ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)):
            c.create_text(cx - 3 + dx, cy + dy, text="‹",
                          font=self._mini_font, fill="#000000")
        c.create_text(cx - 3, cy, text="‹", font=self._mini_font, fill="#ffffff")
        if settings().get("badge_pinned"):
            # kiçik firuzəyi nöqtə — nişan sabitlənib (sürüklənmir)
            c.create_oval(cx - 1, 7, cx + 2, 10, fill=self.ACCENT, outline="")
        # Rejim indikatoru: "hover" üçün kiçik "H", "click" üçün "C"
        mode = settings().get("badge_mode", "click")
        if mode == "hover":
            c.create_text(cx, cy + 22, text="H", font=(UI_FONT, 6, "bold"),
                          fill=self.ACCENT)
        else:
            c.create_text(cx, cy + 22, text="C", font=(UI_FONT, 6, "bold"),
                          fill=self.MUT)

    def _setup_mini_bindings(self):
        """Mini canvas bağlamalarını rejimə görə qurur."""
        c = self.mini
        # Əvvəlki bağlamaları təmizlə
        c.unbind("<Enter>")
        c.unbind("<Leave>")
        c.unbind("<Motion>")
        mode = settings().get("badge_mode", "click")
        if mode == "hover":
            # Siçanın nişana gəlməsi _mini_poll-da izlənir (yazı → avtomatik açılma).
            # Full view açıq ikən siçan full view üzərində olduğu müddətcə açıq qalsın
            self.full.bind("<Enter>", lambda e: self._cancel_autohide())
            self.full.bind("<Leave>", lambda e: self._schedule_autohide(500))
            self.textview.bind("<Enter>", lambda e: self._cancel_autohide())
            self.textview.bind("<Leave>", lambda e: self._schedule_autohide(500))
        else:
            # Click rejimində <Enter> bağlaması yoxdur — yalnız kliklə açılır
            self.full.unbind("<Enter>")
            self.full.unbind("<Leave>")
            self.textview.unbind("<Enter>")
            self.textview.unbind("<Leave>")

    def _maybe_autohide(self):
        """Siçan hələ pəncərə (mini canvas VƏ ya full view) üzərində deyilsə bağla."""
        if not self._mouse_inside():
            if self.view in ("full", "text"):
                self._show("mini")

    def _draw_outlined_text(self, text, pad=8):
        """Ağ yazını ətrafında 1 px qara kontur ilə çəkir; (en, hündürlük) qaytarır."""
        c = self.textview
        c.delete("all")
        text = localize_block(text)
        f = self.text_font
        max_w = min(620, self.root.winfo_screenwidth() // 2) - pad * 2
        # Uzun sətirləri kəsmək yerinə sarı (əvvəl 460 px-dən sonrası görünmürdü)
        lines = []
        for line in text.split("\n"):
            while line and f.measure(line) > max_w:
                cut = len(line)
                while cut > 1 and f.measure(line[:cut]) > max_w:
                    cut -= 1
                sp = line.rfind(" ", 0, cut)
                cut = sp if sp > cut // 2 else cut
                lines.append(line[:cut].rstrip())
                line = "   " + line[cut:].lstrip()
            lines.append(line)
        ls = f.metrics("linespace")
        max_lines = max(3, (self.root.winfo_screenheight() - self._top - 40 - pad * 2) // ls)
        if len(lines) > max_lines:
            lines = lines[:max_lines - 1] + ["…"]
        w = max(f.measure(line) for line in lines) + pad * 2
        h = ls * len(lines) + pad * 2
        for i, line in enumerate(lines):
            c.create_text(pad, pad + i * ls, text=line, anchor="nw", font=f,
                          fill=self.BAD if _is_bad(line) else self.ACCENT)
        return w, h

    def _apply_view(self):
        """Cihaz siyahısı dəyişəndə: tam pəncərə açıqdırsa toxunma. Məzmun
        dəyişməyibsə heç nə etmə (5 saniyəlik avto-yığışma taymeri sıfırlanmasın
        və artıq nişana yığışmış pəncərə təkrar açılmasın)."""
        if self.view == "full":
            return
        # Dəyişkən sətirlər (batareya, şarj, işləmə müddəti) hər oxunuşda fərqlənir —
        # onlara görə pəncərə təkrar-təkrar açılmasın (yığışandan sonra yenidən çıxırdı)
        disp = "\n".join(l for l in self._display_text().split("\n")
                         if not l.startswith(("Batareya :", "Şarj :", "İşləyir :", "USB ipucu :")))
        # Yalnız artıq EYNİ mətni göstərərkən təkrar açma (5s taymeri sıfırlanmasın).
        # Nişana yığışmış (mini) olanda isə yeni hadisə gələndə yenidən göstər.
        if disp == getattr(self, "_shown_text", None):
            return
        self._shown_text = disp
        # Telefon tapılanda TAM proqram açılmır — küncdəki nişan qalır, qısa
        # məlumat pəncərəsini on_detect göstərir (5 s, özü bağlanır).
        if self.view != "mini":
            self._show("mini")

    def _watch_leave(self):
        """Tam pəncərə açıq ikən siçan çıxdımı — yoxla (D: əməliyyatı
        gedirsə açıq saxla)."""
        if self._leave_job:
            self.root.after_cancel(self._leave_job)
        self._leave_job = None
        win = getattr(self, "win_set", None)
        settings_open = win is not None and win.winfo_exists()   # ayarlar açıqkən yığışma
        if (self.view == "full" and not self._mouse_inside() and not self._busy
                and not settings_open and time.time() >= self._hold_until):
            self._show(self._idle_view())
            return
        self._leave_job = self.root.after(400, self._watch_leave)

    def _hover_poll(self):
        """Şəffaf fonda siçan hadisələri hərflərin arasından 'keçir' —
        ona görə siçanın yerini özümüz yoxlayırıq: yazının sahəsinə
        gələn kimi tam proqram açılır."""
        if self.view == "text" and self._mouse_inside():
            self._open_full()
        self.root.after(400, self._hover_poll)

    def _mouse_inside(self):
        try:
            px, py = self.root.winfo_pointerxy()
            x0, y0 = self.root.winfo_rootx(), self.root.winfo_rooty()
            return x0 <= px < x0 + self.root.winfo_width() and y0 <= py < y0 + self.root.winfo_height()
        except Exception:
            return False

    def _tile(self, parent, text, cmd, font=(UI_FONT, 8)):
        """Düz (flat) plitə düyməsi: tünd fon, nazik haşiyə, açıq yazı."""
        return tk.Button(
            parent, text=text, command=cmd, font=font,
            bg=self.BTN_BG, fg=self.INFO_FG, activebackground=self.BTN_ACTIVE_BG,
            activeforeground=self.INFO_FG, relief="flat", borderwidth=0,
            highlightthickness=1, highlightbackground=self.LINE,
            highlightcolor=self.LINE, cursor="hand2", padx=6, pady=5)

    def _render_status(self, text):
        """Status: '|' ilə ayrılmış hissələr → kiçik pill-lər; tək mesaj →
        tutqun sətir (Reboot edilir..., Baza nəticəsi və s.)."""
        f = getattr(self, "status_frame", None)
        if not f:
            return
        for w in f.winfo_children():
            w.destroy()
        parts = [p.strip() for p in text.split("|") if p.strip()]
        if len(parts) <= 1:
            tk.Label(f, text=L(text), bg=self.BG, fg=self.STATUS_FG,
                     anchor="w", font=(UI_FONT, 7)).pack(side="left")
            return
        for p in parts:
            tk.Label(f, text=L(p), bg=self.BTN_BG, fg=self.STATUS_FG,
                     font=(UI_FONT, 7), padx=6, pady=1,
                     highlightthickness=1, highlightbackground=self.LINE,
                     highlightcolor=self.LINE).pack(side="left", padx=(0, 5))

    # ---- Ayarlar pəncərəsi (⚙): avto-başlat, səs, avto-baza, tema, rəng, tarixçə ----
    def _refresh_setting_buttons(self):
        btns = getattr(self, "_set_btns", None)
        win = getattr(self, "win_set", None)
        if not btns or win is None or not win.winfo_exists():
            return
        st = settings()
        for k, label, on in (("autostart", "Avto-başlat", autostart_enabled()),
                             ("sound", "Səs", st["sound"]),
                             ("autoupdate", "Avto-baza yeniləmə", st["autoupdate"]),
                             ("detail", "Ətraflı", st["detail"]),
                             ("beyan", "Bəyan", st["beyan"]),
                             ("start_mini", "Kiçik pəncərə", st.get("start_mini", True)),
                             ("keepalive", "Sessiya aktiv", st.get("keepalive", True)),
                             ("badge_mode", "Nişan rejimi", None)):
            if k == "badge_mode":
                mode = st.get("badge_mode", "click")
                btns[k].config(text=f"Hover (avto-aç): {'AÇIQ' if mode == 'hover' else 'BAĞLI'}",
                               fg=self.ACCENT if mode == "hover" else self.MUT)
            else:
                btns[k].config(text=f"{label}: " + ("AÇIQ" if on else "BAĞLI"),
                               fg=self.ACCENT if on else self.MUT)
        ka = getattr(self, "_ka_btn", None)
        if ka is not None:
            try:
                ka.config(text=f"{int(settings().get('keepalive_s', 60) or 60)} s")
            except Exception:
                pass

    def open_settings(self):
        win = getattr(self, "win_set", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        win = self.win_set = tk.Toplevel(self.root)
        win.title("Ayarlar")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.configure(bg=self.BG)
        win.geometry(f"+{max(0, self._right - self.FULL_W - 330)}+{self._top}")
        tk.Label(win, text="Ayarlar", bg=self.BG, fg=self.ACCENT,
                 font=(UI_FONT, 10, "bold")).pack(anchor="w", padx=10, pady=(8, 4))
        self._set_btns = {}
        grid = tk.Frame(win, bg=self.BG)
        grid.pack(fill="x", padx=10, pady=2)
        grid.columnconfigure((0, 1), weight=1, uniform="set")
        for n, (key, cmd) in enumerate((("autostart", self.toggle_autostart),
                                        ("sound", self.toggle_sound),
                                        ("autoupdate", self.toggle_autoupdate),
                                        ("detail", self.toggle_detail),
                                        ("beyan", self.toggle_beyan),
                                        ("start_mini", self.toggle_start_mini),
                                        ("keepalive", self.toggle_keepalive),
                                        ("badge_mode", self.toggle_badge_mode))):
            b = self._tile(grid, "", cmd)
            b.grid(row=n // 2, column=n % 2, sticky="ew", padx=2, pady=2)
            self._set_btns[key] = b
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(4, 0))
        tk.Label(row, text="Sessiya yoxlama aralığı:", bg=self.BG, fg=self.MUT,
                 font=(UI_FONT, 8)).pack(side="left")
        self._ka_btn = self._tile(row, "", self.cycle_keepalive_s, font=(UI_FONT, 8))
        self._ka_btn.pack(side="left", padx=(6, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(4, 0))
        self._an_btn = self._tile(row, "Sessiya analizi", self.toggle_session_analysis,
                                  font=(UI_FONT, 8))
        self._an_btn.pack(side="left")
        self._tile(row, "İMEI linki", self.change_imei_url_dialog,
                   font=(UI_FONT, 8)).pack(side="left", padx=(6, 0))
        self._an_lbl = tk.Label(row, text=getattr(self, "_an_text", ""), bg=self.BG, fg=self.MUT,
                                font=(UI_FONT, 8), wraplength=190, justify="left")
        self._an_lbl.pack(side="left", padx=(6, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(row, text="Tema:", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8)).pack(side="left")
        for mode, txt in (("dark", "Tünd"), ("light", "Açıq")):
            self._tile(row, txt, lambda m=mode: self.set_theme(theme=m)).pack(side="left", padx=(6, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(4, 2))
        tk.Label(row, text="Rəng:", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8)).pack(side="left")
        for key, (name, dark_hex, _light) in ACCENTS.items():
            sw = tk.Button(row, text=name[0], width=3, bg=dark_hex, fg="#101010",
                           activebackground=dark_hex, relief="flat", borderwidth=0,
                           font=(UI_FONT, 8, "bold"), cursor="hand2",
                           command=lambda k=key: self.set_theme(accent=k))
            sw._keep = True      # rəng nümunəsi temaya görə dəyişməsin
            sw.pack(side="left", padx=(6, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(row, text="İnfo tema:", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8)).pack(side="left")
        for mode, txt in (("auto", "Avto"), ("dark", "Tünd"), ("light", "Açıq")):
            self._tile(row, txt, lambda m=mode: self.set_info_style(theme=m)).pack(side="left", padx=(6, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(4, 2))
        tk.Label(row, text="İnfo fon:", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8)).pack(side="left")
        for flag, txt in ((True, "Fonlu"), (False, "Fonsuz")):
            self._tile(row, txt, lambda f=flag: self.set_info_style(bg=f)).pack(side="left", padx=(6, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(4, 2))
        tk.Label(row, text="İnfo rəng:", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8)).pack(side="left")
        self._tile(row, "Avto", lambda: self.set_info_style(accent="auto")).pack(side="left", padx=(6, 0))
        for key, (name, dark_hex, _light) in ACCENTS.items():
            sw = tk.Button(row, text=name[0], width=2, bg=dark_hex, fg="#101010",
                           activebackground=dark_hex, relief="flat", borderwidth=0,
                           font=(UI_FONT, 8, "bold"), cursor="hand2",
                           command=lambda k=key: self.set_info_style(accent=k))
            sw._keep = True
            sw.pack(side="left", padx=(4, 0))
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(4, 2))
        tk.Label(row, text="Dil:", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8)).pack(side="left")
        self._lang_btns = {}
        for lg in ("az", "ru", "en"):
            b = self._tile(row, LANG_NAMES[lg], lambda l=lg: self.set_language(l))
            b.pack(side="left", padx=(6, 0))
            self._lang_btns[lg] = b
        self._refresh_lang_btns()
        row = tk.Frame(win, bg=self.BG)
        row.pack(fill="x", padx=10, pady=(8, 10))
        self._tile(row, "Tarixçə", self.toggle_history).pack(
            side="left", expand=True, fill="x", padx=(0, 2))
        self._tile(row, "Tarixçəni sil", self.clear_history).pack(
            side="left", expand=True, fill="x", padx=(2, 0))
        self._hist_frame = None
        self._refresh_setting_buttons()

    def _refresh_lang_btns(self):
        cur = get_lang()
        for lg, b in getattr(self, "_lang_btns", {}).items():
            try:
                b.config(fg=self.ACCENT if lg == cur else self.MUT)
            except Exception:
                pass

    def set_language(self, lang):
        """AZ / RU / EN: bütün interfeys dərhal tərcümə olunur (tapılan məlumat dəyişmir)."""
        settings()["lang"] = lang
        save_settings()
        set_lang(lang)
        localize_tree(self.root)
        self._refresh_lang_btns()
        self._refresh_setting_buttons()
        self._render_status(self.status_var.get())
        self._render()
        pt = getattr(self, "_popup_text", None)
        if pt and getattr(self, "_info_win", None) is not None and self._info_win.winfo_exists():
            self._set_info_text(pt)
            self._fit_info_popup()
        ht = getattr(self, "_hist_text", None)
        if ht is not None and ht.winfo_exists():
            self._fill_history()
        if getattr(self, "win_imei", None) is not None and self.win_imei.winfo_exists():
            self._imei_refresh()
        if self.view == "text":
            self._show("text")

    def _i18n_tick(self):
        """AZ olmayan dildə yeni açılan pəncərələr və dəyişən mətnlər tərcümə olunur."""
        try:
            if get_lang() != "az":
                localize_tree(self.root)
        except Exception as e:
            log_error("i18n_tick", e)
        self.root.after(400, self._i18n_tick)

    def set_theme(self, theme=None, accent=None):
        if theme:
            settings()["theme"] = theme
        if accent:
            settings()["accent"] = accent
        save_settings()
        self.apply_theme()

    def apply_theme(self):
        """Tünd/açıq + 6 vurğu rəngi. Mövcud bütün vidjetlərin köhnə rəngləri yenisi ilə əvəz olunur."""
        st = settings()
        mode = st.get("theme") if st.get("theme") in THEMES else "dark"
        _name, dark_hex, light_hex = ACCENTS.get(st.get("accent"), ACCENTS["green"])
        new = dict(THEMES[mode])
        new["ACCENT"] = light_hex if mode == "light" else dark_hex
        keys = ("BG", "BAR_BG", "BTN_BG", "BTN_ACTIVE_BG", "LINE", "MUT", "ACCENT", "BAD")
        mapping = {getattr(self, k).lower(): new[k] for k in keys
                   if getattr(self, k).lower() != new[k].lower()}
        for k in keys:
            setattr(self, k, new[k])
        self.FG = self.INFO_FG = self.ACCENT
        self.STATUS_FG = self.MUT
        opts = ("bg", "fg", "activebackground", "activeforeground", "highlightbackground",
                "highlightcolor", "insertbackground")

        def walk(w):
            if not getattr(w, "_keep", False):
                for opt in opts:
                    try:
                        cur = str(w.cget(opt)).lower()
                    except tk.TclError:
                        continue
                    if cur in mapping:
                        w.configure(**{opt: mapping[cur]})
            for c in w.winfo_children():
                walk(c)
        walk(self.root)
        self.root.configure(bg=self.BG)
        self.text.tag_configure("bad", foreground=self.BAD)
        ht = getattr(self, "_hist_text", None)
        if ht is not None and ht.winfo_exists():
            ht.tag_configure("hdr", foreground=self.ACCENT)
            ht.tag_configure("bad", foreground=self.BAD)
        self._render_status(self.status_var.get())
        self._refresh_setting_buttons()
        self._refresh_d_buttons()
        if self.view == "text":
            self._show("text")

    # ---- Tarixçə (ayarlar pəncərəsində, aşağıda siyahı) ----
    def toggle_history(self):
        fr = getattr(self, "_hist_frame", None)
        if fr is not None and fr.winfo_exists():
            fr.destroy()
            self._hist_frame = None
            return
        fr = self._hist_frame = tk.Frame(self.win_set, bg=self.BG)
        fr.pack(fill="both", padx=10, pady=(0, 10))
        self._hist_q = tk.StringVar()
        ent = tk.Entry(fr, textvariable=self._hist_q, bg=self.BTN_BG, fg=self.ACCENT,
                       insertbackground=self.ACCENT, relief="flat", font=(UI_FONT, 9),
                       highlightthickness=1, highlightbackground=self.LINE,
                       highlightcolor=self.ACCENT)
        ent.pack(fill="x", pady=(0, 4), ipady=3)
        self._hist_head = tk.Label(fr, text="", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8),
                                   anchor="w")
        self._hist_head.pack(fill="x")
        box = tk.Frame(fr, bg=self.BG)
        box.pack(fill="both")
        ht = self._hist_text = tk.Text(box, width=56, height=18, wrap="word", bg=self.BG,
                                       fg=self.ACCENT, font=("Consolas", 9), relief="flat",
                                       borderwidth=0, state="disabled")
        sb = tk.Scrollbar(box, command=ht.yview)
        ht.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        ht.pack(side="left", fill="both")
        ht.tag_configure("hdr", foreground=self.ACCENT, font=("Consolas", 9, "bold"))
        ht.tag_configure("bad", foreground=self.BAD)
        self._hist_q.trace_add("write", lambda *a: self._fill_history())
        self._fill_history()
        ent.focus_set()

    HIST_SHOW = 300   # yalnız göstərilən say; fayl limitsizdir, axtarışla hamısına çatmaq olar

    def _fill_history(self):
        ht = getattr(self, "_hist_text", None)
        if ht is None or not ht.winfo_exists():
            return
        rows = history_load()
        q = self._hist_q.get().strip().lower()
        found = [r for r in reversed(rows) if q in (r[0] + " " + r[1]).lower()]
        today = datetime.now().strftime("%Y-%m-%d")
        n_today = sum(1 for t, _ in rows if t.startswith(today))
        more = f" (ilk {self.HIST_SHOW})" if len(found) > self.HIST_SHOW else ""
        self._hist_head.config(text=f"Cəmi: {len(rows)} · bu gün: {n_today} · tapıldı: {len(found)}{more}")
        ht.configure(state="normal")
        ht.delete("1.0", "end")
        for t, body in found[:self.HIST_SHOW]:
            ht.insert("end", f"── {t} ──\n", "hdr")
            for line in body.split("\n"):
                ht.insert("end", localize_line(line) + "\n", "bad" if _is_bad(line) else "")
            ht.insert("end", "\n")
        ht.configure(state="disabled")

    # ---- İMEI yoxla: Chrome ilə arxa fonda (bəyan girişsiz, qeydiyyat my.gov.az girişi ilə) ----
    def _gov_auto(self, text):
        """Bəyan: telefon oxunanda avtomatik. Bir neçə telefon EYNİ ANDA gələndə
        heç biri itmir — hamısı növbəyə düşür və bir-bir yoxlanılır (əvvəl
        `_gov_busy` ikinci/üçüncü telefonun yoxlamasını sakitce atırdı, IMEI
        isə "yoxlanıb" kimi işarələnirdi — Bəyan sətri heç vaxt görünmürdü)."""
        if not settings().get("beyan", True):
            return
        for im in re.findall(r"IMEI(?: \d)?\s*:\s*(\d{15})", text or ""):
            if im in self._gov_tried:
                continue
            self._gov_tried.add(im)      # dərhal işarələ ki, təkrar növbəyə düşməsin
            self._gov_queue.append(im)
        self._gov_pump()

    def _gov_pump(self):
        """Növbədən bir IMEI götürüb yoxlamanı başladır (bir-bir)."""
        if self._gov_busy or not self._gov_queue:
            return
        imei = self._gov_queue.pop(0)
        self._gov_run([imei], reg=False, manual=False)

    def check_imei(self):
        """Qeydiyyat: yalnız düyməyə basanda (IMEI 1 və IMEI 2 ayrıca)."""
        imeis = self._imeis()
        if not imeis:
            self.status_var.set("IMEI tapılmadı — telefon oxunmayıb")
            return
        self._gov_run(imeis, reg=True, manual=True)

    # ---- İMEI yoxlama pəncərəsi: 1/3/5/10 sahə + Bəyan/Qeydiyyat/Hər ikisi ----
    IMEI_COUNTS = (1, 2, 3, 5, 10)
    IMEI_MODES = (("decl", "Bəyan"), ("reg", "Qeydiyyat"), ("both", "Hər ikisi"))

    def open_imei_menu(self):
        """IMEI yoxlama pəncərəsi: seçilmiş sayda (1/3/5/10) sahə — say TAM
        uyğun olur, keçid zamanı yazılanlar saxlanılır. Yalnız rəqəm; hər sahə
        TAM 15 rəqəm olmalıdır, əks halda sahə QIZARIR və «Yoxla» işləmir.
        Rejim: Bəyan / Qeydiyyat / Hər ikisi (iki səhifə paralel)."""
        win = getattr(self, "win_imei", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        w = self.win_imei = tk.Toplevel(self.root)
        w.title("İMEI yoxlama")
        w.attributes("-topmost", True)
        w.configure(bg=self.BG)
        w.resizable(False, False)
        pad = 8
        tk.Label(w, text="IMEI — yalnız rəqəm, hər sahəyə TAM 15 rəqəm",
                 bg=self.BG, fg=self.STATUS_FG, font=(UI_FONT, 8)).pack(
            anchor="w", padx=pad, pady=(pad, 2))

        cnt_row = tk.Frame(w, bg=self.BG)
        cnt_row.pack(fill="x", padx=pad, pady=(0, 4))
        tk.Label(cnt_row, text="Sahə sayı:", bg=self.BG, fg=self.MUT,
                 font=(UI_FONT, 8)).pack(side="left")
        self._imei_cnt_btns = {}
        self._imei_n = getattr(self, "_imei_n", 1)
        for n in self.IMEI_COUNTS:
            b = self._tile(cnt_row, str(n), lambda k=n: self._imei_set_count(k),
                           font=(UI_FONT, 8))
            b.pack(side="left", padx=(4, 0))
            self._imei_cnt_btns[n] = b

        self._imei_box = tk.Frame(w, bg=self.BG)
        self._imei_box.pack(fill="x", padx=pad, pady=(0, 6))
        # ÇOXLU IMEI yapışdırma: pəncərənin istənilən yerində Ctrl+V / Paste
        for _seq in ("<<Paste>>", "<Control-v>", "<Control-V>", "<<PasteSelection>>"):
            for _wid in (w, self._imei_box):
                _wid.bind(_seq, lambda ev: self._imei_paste(None))
        self._imei_fields = []
        self._imei_vals = list(getattr(self, "_imei_vals", []) or []) + [""] * 10
        self._imei_vals = self._imei_vals[:10]
        if not getattr(self, "_imei_prefill", False):
            # Cihazdan oxunan IMEI-lər yalnız BOŞ sahələrə yazılır — istifadəçinin
            # əvvəl yazdığı dəyərlər pəncərə yenidən açılanda pozulmur.
            for i, v in enumerate(self._imeis()[:10]):
                if not self._imei_vals[i]:
                    self._imei_vals[i] = v
        self._imei_build_fields()

        mode_row = tk.Frame(w, bg=self.BG)
        mode_row.pack(fill="x", padx=pad, pady=(0, 4))
        tk.Label(mode_row, text="Yoxlama:", bg=self.BG, fg=self.MUT,
                 font=(UI_FONT, 8)).pack(side="left")
        if not hasattr(self, "_imei_mode"):
            self._imei_mode = tk.StringVar(value="both")
        self._imei_mode_btns = {}
        for key, txt in self.IMEI_MODES:
            b = self._tile(mode_row, txt, lambda k=key: self._imei_set_mode(k),
                           font=(UI_FONT, 8))
            b.pack(side="left", padx=(4, 0))
            self._imei_mode_btns[key] = b
        self._imei_mode_ui()

        row = tk.Frame(w, bg=self.BG)
        row.pack(fill="x", padx=pad, pady=(0, 6))
        self._imei_btn = self._tile(row, "Yoxla", self._imei_start, font=(UI_FONT, 8))
        self._imei_btn.pack(side="left", padx=(0, 4))
        self._tile(row, "Dayandır", self._imei_stop, font=(UI_FONT, 8)).pack(
            side="left", padx=4)
        copy_btn = self._tile(row, "Kopyala ▾", None, font=(UI_FONT, 8))
        copy_btn.pack(side="left", padx=4)
        copy_menu = tk.Menu(w, tearoff=0)
        copy_menu.add_command(label="IMEI", command=lambda: self._imei_copy(False))
        copy_menu.add_command(label="IMEI + info", command=lambda: self._imei_copy(True))
        copy_btn.bind("<Button-1>", lambda ev: copy_menu.tk_popup(
            copy_btn.winfo_rootx(), copy_btn.winfo_rooty() + copy_btn.winfo_height()))
        self._imei_status = tk.StringVar(value="Hazır")
        tk.Label(row, textvariable=self._imei_status, bg=self.BG, fg=self.MUT,
                 font=(UI_FONT, 7)).pack(side="right")
        self._imei_out = tk.Text(w, height=12, width=46, bg=self.BG, fg=self.INFO_FG,
                                 relief="flat", highlightthickness=1,
                                 highlightbackground=self.LINE, font=("Consolas", 9),
                                 state="disabled", wrap="none")
        self._imei_out.pack(padx=pad, pady=(0, pad))
        self._imei_rows = []          # [(imei, Bəyan, Qeydiyyat, qeyd)]
        self._imei_cache = {}         # imei -> {beyan, reg, note, date} (bu sessiya)
        self._imei_stop_ev = threading.Event()
        self._imei_running = False
        self._imei_check_fields()
        self._imei_refresh()

    # --- sahələr: say, yalnız rəqəm, 15 rəqəm yoxlaması ---
    def _imei_set_count(self, n):
        """Sahə sayını dəyişir; yazılanlar İTİR — köçürülür."""
        vals = self._imei_read() if getattr(self, "_imei_fields", None) else []
        self._imei_vals = (vals + [""] * 10)[:10]
        self._imei_n = n
        self._imei_build_fields()
        self._imei_check_fields()

    def _imei_build_fields(self):
        box = getattr(self, "_imei_box", None)
        if box is None or not box.winfo_exists():
            return
        for ch in box.winfo_children():
            ch.destroy()
        self._imei_fields = []
        top = box.winfo_toplevel()
        vcmd = (top.register(lambda P: P == "" or P.isdigit()), "%P")
        n = self._imei_n
        for i in range(n):
            e = tk.Entry(box, width=(26 if n == 1 else 18), bg=self.BTN_BG,
                         fg=self.INFO_FG, insertbackground=self.INFO_FG, relief="flat",
                         font=("Consolas", 10), highlightthickness=1,
                         highlightbackground=self.LINE, highlightcolor=self.LINE,
                         validate="key", validatecommand=vcmd)
            e.grid(row=(0 if n == 1 else i // 2), column=(0 if n == 1 else i % 2),
                   sticky="w", padx=(0, 6), pady=2)
            e.insert(0, self._imei_vals[i] if i < len(self._imei_vals) else "")
            e.bind("<<Paste>>", lambda ev, ent=e: self._imei_paste(ent))
            e.bind("<Control-v>", lambda ev, ent=e: self._imei_paste(ent))
            e.bind("<Control-V>", lambda ev, ent=e: self._imei_paste(ent))
            e.bind("<KeyRelease>", lambda ev: self._imei_check_fields())
            self._imei_fields.append(e)
        for k, b in getattr(self, "_imei_cnt_btns", {}).items():
            try:
                b.config(fg=self.ACCENT if k == n else self.MUT)
            except Exception:
                pass

    def _imei_read(self):
        return [e.get().strip() for e in getattr(self, "_imei_fields", [])]

    IMEI_RUN = re.compile(r"\d+")

    def _imei_parse(self, txt):
        """Clipboard mətnindən IMEI-ləri çıxarır. Ayırıcı hər şeydir: yeni sətir,
        boşluq, tab, vergül, nöqtəli vergül, '|', tire, həmçinin etiketlər
        ('IMEI1:', 'İMEİ -', '•', nöqtə) — onlar sadəcə rəqəm silsilələrini
        ayırır. Yalnız TAM 15 rəqəmli silsilələr IMEI sayılır.
        Qaytarır: (düzgünlər [təkrarsız, sıra ilə], keçərsiz say, təkrar say)."""
        good, bad, dup = [], 0, 0
        for run in self.IMEI_RUN.findall(txt or ""):
            if len(run) == 15:
                if run in good:
                    dup += 1            # eyni IMEI iki dəfə — biri saxlanılır
                else:
                    good.append(run)
            elif 11 <= len(run) <= 17:
                bad += 1                # IMEI-yə bənzəyir, amma 15 rəqəm deyil
        return good, bad, dup

    def _imei_paste(self, entry=None):
        """BİR dəfə yapışdır — IMEI-lər özləri sahələrə yerbəyer olur.
        Tək 15 rəqəmli nömrə köhnə davranışla yalnız fokusdaki sahəyə yazılır.
        Çoxsaylı siyahı: sıra ilə 1..N sahələrə; lazım olsa sahə sayı böyüdülür
        (3→5→10), kiçildilmir. Keçərsiz/təkrar sətirlər statusda göstərilir."""
        try:
            txt = self.root.clipboard_get()
        except Exception:
            return "break"
        good, bad, dup = self._imei_parse(txt)
        if len(good) <= 1 and not bad and not dup:
            digits = re.sub(r"\D", "", txt or "")     # köhnə davranış
            if entry is not None and digits:
                try:
                    if entry.selection_present():
                        entry.delete("sel.first", "sel.last")
                    entry.insert("insert", digits)
                except Exception:
                    pass
            self._imei_check_fields()
            return "break"
        if not good:
            try:
                self._imei_status.set(
                    f"IMEI tapılmadı — {bad} rəqəm 15 deyil, atlandı")
            except Exception:
                pass
            return "break"
        old_n = getattr(self, "_imei_n", 1)
        target = old_n
        if len(good) > old_n:            # yalnız BÖYÜDÜLÜR (özünəməxsus kiçiltmə yox)
            target = next((c for c in self.IMEI_COUNTS if c >= len(good)),
                          self.IMEI_COUNTS[-1])
        placed = good[:target]
        vals = [""] * 10
        for i, v in enumerate(placed):
            vals[i] = v
        self._imei_vals = vals
        self._imei_n = target
        self._imei_build_fields()        # sahələr yenidən qurulur (sıra ilə)
        self._imei_check_fields()        # qırmızı sərhəd dərhal hesablanır
        # Fokus ilk BOŞ/səhv sahəyə (hamısı dolu olsa birinciyə)
        try:
            cur = [e.get().strip() for e in self._imei_fields]
            idx = next((i for i, v in enumerate(cur)
                        if not v or len(v) != 15), 0)
            ent = self._imei_fields[idx]
            ent.focus_set()
            ent.selection_range(0, "end")
        except Exception:
            pass
        try:
            self._imei_refresh()         # pəncərədəki cədvəl
        except Exception:
            pass
        parts = [f"{len(placed)} IMEI yerbəyer edildi ({target} sahə)"]
        if target != old_n:
            parts.append(f"sahə sayı {old_n}→{target}")
        if len(good) > target:
            parts.append(f"{len(good) - target} artıq IMEI yazılmadı (maks 10)")
        if bad:
            parts.append(f"{bad} IMEI keçərli deyil (15 rəqəm deyil) — atlandı")
        if dup:
            parts.append(f"təkrar IMEI atlandı ({dup})")
        if self._imei_check_fields():
            parts.append("«Yoxla» hazırdır")
        try:
            self._imei_status.set("; ".join(parts))
        except Exception:
            pass
        try:
            self._render()               # blok / A-SERVICE paneli dərhal yenilənir
        except Exception:
            pass
        return "break"

    def _imei_check_fields(self):
        """Hər sahə: 15 rəqəm deyilsə və ya təkrardırsa QIZARIR; hamısı düzgün
        olana qədər «Yoxla» düyməsi söndürülür."""
        fields = getattr(self, "_imei_fields", [])
        if not fields:
            return False
        vals = [e.get().strip() for e in fields]
        seen = {}
        for v in vals:
            if v:
                seen[v] = seen.get(v, 0) + 1
        ok = True
        for e, v in zip(fields, vals):
            bad = bool(v) and (len(v) != 15 or not v.isdigit() or seen.get(v, 0) > 1)
            try:
                e.configure(bg=(self.BAD if bad else self.BTN_BG),
                            fg=("#101010" if bad else self.INFO_FG),
                            highlightbackground=(self.BAD if bad else self.LINE))
            except Exception:
                pass
            if bad:
                ok = False
        filled = [v for v in vals if v]
        btn = getattr(self, "_imei_btn", None)
        if btn is not None:
            run = getattr(self, "_imei_running", False)
            try:
                btn.config(state=("normal" if (ok and filled and not run) else "disabled"))
            except Exception:
                pass
        return bool(ok and filled)

    def _imei_set_mode(self, key):
        self._imei_mode.set(key)
        self._imei_mode_ui()

    def _imei_mode_ui(self):
        cur = self._imei_mode.get() if hasattr(self, "_imei_mode") else "both"
        for k, b in getattr(self, "_imei_mode_btns", {}).items():
            try:
                b.config(fg=self.ACCENT if k == cur else self.MUT)
            except Exception:
                pass

    def _imei_refresh(self):
        out = getattr(self, "_imei_out", None)
        if out is None or not out.winfo_exists():
            return
        head = f"{'IMEI':<16} {L('Bəyan'):<14} {L('Qeydiyyat'):<16} {L('Qeyd')}"
        lines = [head, "-" * 62]
        for im, b, r, n in self._imei_rows:
            lines.append(f"{im:<16} {L(str(b)):<14} {L(str(r)):<16} {L(n or '')}")
        out.configure(state="normal")
        out.delete("1.0", "end")
        out.insert("1.0", "\n".join(lines))
        out.configure(state="disabled")

    def _imei_start(self):
        if getattr(self, "_imei_running", False):
            self._imei_status.set("Artıq gedir…")
            return
        vals = self._imei_read()
        bad = [v for v in vals if v and (len(v) != 15 or not v.isdigit())]
        dup = [v for v, c in {x: vals.count(x) for x in vals if x}.items() if c > 1]
        if bad or dup:
            self._imei_check_fields()
            self._imei_status.set(
                ("15 rəqəm deyil: " + ", ".join(bad)) if bad
                else ("Təkrar IMEI: " + ", ".join(dup)))
            return
        good = [v for v in dict.fromkeys(vals) if v]
        if not good:
            self._imei_status.set("IMEI yazılmayıb")
            return
        empties = len(vals) - len(good)
        if empties and not messagebox.askyesno(
                "IMEI yoxlama",
                f"{len(good)} IMEI yoxlanılsın?\n{empties} sahə boş qalır.",
                parent=getattr(self, "win_imei", None) or self.root):
            self._imei_status.set("Ləğv edildi")
            return
        mode = self._imei_mode.get() if hasattr(self, "_imei_mode") else "both"
        want_decl = mode in ("decl", "both")
        want_reg = mode in ("reg", "both")
        self._imei_rows = []
        todo = []
        if all(n in self._imei_cache for n in good):   # hamısı keşdədirsə — yenidən yoxla
            for n in good:
                self._imei_cache.pop(n, None)
        for n in good:
            c = self._imei_cache.get(n)
            if c:
                self._imei_rows.append((n, c.get("beyan") or "", c.get("reg") or "",
                                        c.get("note") or "keşdən"))
            else:
                self._imei_rows.append((n, "…" if want_decl else "",
                                        "…" if want_reg else "", "növbədə"))
                todo.append(n)
        self._imei_refresh()
        if not todo:
            self._imei_status.set("Hamısı keşdədir")
            return
        self._imei_stop_ev = threading.Event()
        self._imei_running = True
        if getattr(self, "_imei_btn", None) is not None:
            self._imei_btn.config(state="disabled")
        self._imei_status.set(f"0/{len(todo)}")
        threading.Thread(target=self._imei_work,
                         args=(todo, self._imei_stop_ev, want_decl, want_reg),
                         daemon=True).start()

    def _imei_work(self, todo, stop, want_decl=True, want_reg=True):
        def status(t):
            self.root.after(0, lambda: self._imei_status.set(t))
        note = None
        try:
            out = self._gov.check_batch(todo, status, should_stop=stop.is_set,
                                        want_decl=want_decl, want_reg=want_reg)
            if out.get("need_login") and want_reg and not stop.is_set():
                # Giriş lazımdır: görünən Chrome açılır (mygovid), giriş ediləndən sonra
                # qeydiyyat həmin pəncərədə yoxlanır
                status("my.gov.az girişi — açılan Chrome-da giriş edin (2 dəq)")
                lo = self._gov.login_and_check(todo, status)
                if lo is None:
                    out["note"] = "my.gov.az girişi edilmədi (pəncərə bağlandı və ya vaxt bitdi)"
                else:
                    for im in todo:
                        reg_item = lo.get("regs", {}).get(im)
                        if reg_item:
                            out["items"][im]["reg"] = reg_item
                    out["need_login"] = bool(lo.get("need_login"))
                    out["note"] = lo.get("note")
            for im in todo:
                it = (out.get("items") or {}).get(im) or {}
                reg = it.get("reg") or {}
                st = reg.get("status")
                if st == "credit":          # kredit: təchizatçının adı (məs. Vorld Telekom MMC)
                    label = reg.get("label") or "Kredit"
                elif st == "unreg":         # qeydiyyat yoxdur
                    label = "X"
                elif st == "ok":
                    label = "Qeydiyyatdan keçib"
                else:                       # cavab alınmadı / tanınmadı
                    label = "yoxlanılmadı"
                if reg.get("status") and it.get("date"):
                    label = f"{label} ({it['date']})"
                if it.get("decl") and label != "yoxlanılmadı":   # natamam nəticəni keşləmə
                    self._imei_cache[im] = {"beyan": it.get("decl"), "reg": label,
                                            "note": it.get("note") or "",
                                            "date": it.get("date")}
            note = out.get("note")
            if out.get("need_login"):
                note = "my.gov.az girişi tələb olunur — «Qeydiyyat» düyməsi ilə bir dəfə giriş edin"
            elif out.get("stopped") and not note:
                note = "dayandırıldı"
        except Exception as e:
            note = f"Xəta: {e}"
        self._imei_running = False
        self.root.after(0, lambda: self._imei_finish(note))

    def _imei_finish(self, note):
        rows = []
        for im, b, r, n in self._imei_rows:
            c = self._imei_cache.get(im)
            if c:
                rows.append((im, c.get("beyan") or "yoxlanmadı", c.get("reg") or "",
                             c.get("note") or ""))
            else:
                rows.append((im, b, r, n))
        self._imei_rows = rows
        self._imei_refresh()
        done = len([1 for im, *_ in self._imei_rows if im in self._imei_cache])
        self._imei_status.set(note or f"Bitdi ({done}/{len(self._imei_rows)})")
        self._imei_check_fields()          # «Yoxla» yenidən aktiv (düzgün sahələrlə)

    def _imei_stop(self):
        ev = getattr(self, "_imei_stop_ev", None)
        if ev is not None:
            ev.set()
            self._imei_status.set("Dayandırılır…")

    def _imei_copy(self, with_info=True):
        """Mübadilə buferinə kopyalayır: yalnız IMEI-lər, ya da IMEI + info (tab-ayrılmış)."""
        if with_info:
            lines = ["IMEI\tBəyan\tQeydiyyat\tQeyd"]
            for im, b, r, n in self._imei_rows:
                lines.append(f"{im}\t{b}\t{r}\t{n or ''}")
        else:
            lines = [im for im, *_ in self._imei_rows]
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))
            self._imei_status.set("Kopyalandı")
        except Exception as e:
            self._imei_status.set(f"Kopyalanmadı: {e}")

    def _gov_run(self, imeis, reg, manual):
        if self._gov_busy:
            if manual:
                self.status_var.set("İMEI yoxlaması artıq gedir…")
            return
        self._gov_busy = True
        ui = lambda f: self.root.after(0, f)
        status = lambda t: ui(lambda: self.status_var.set(t))

        def work():
            try:
                if reg:
                    out = self._gov.check_reg(imeis, status)
                    if out.get("need_login"):
                        out = (self._gov.login_and_check(imeis, status)
                               or {"regs": {}})
                    for im in imeis:
                        r = self._gov_res.setdefault(im, {})
                        r["reg_done"] = True
                        r["reg"] = out.get("regs", {}).get(im)
                        r["note"] = out.get("note")
                else:
                    for im in imeis:
                        r = self._gov_res.setdefault(im, {})
                        d = self._gov.check_decl(im, status)
                        r["decl"] = d
                        # Nəticə yoxdursa SƏBƏBİ saxlayırıq — sətir yox olmur
                        r["decl_note"] = None if d else "sayt cavab vermədi (bəyan tapılmadı)"
            except Exception as e:
                for im in imeis:
                    r = self._gov_res.setdefault(im, {})
                    if "decl" not in r and not reg:
                        r["decl"] = None
                    r["note"] = f"Yoxlama alınmadı: {e}"
                    if not reg:
                        r["decl_note"] = str(e)
            finally:
                self._gov_busy = False
                ui(self._gov_done)
                ui(self._gov_pump)      # növbədəki növbəti IMEI

        threading.Thread(target=work, daemon=True).start()

    def _gov_done(self):
        self.status_var.set("İMEI yoxlaması bitdi")
        self._render()
        self._apply_view()

    def toggle_sound(self):
        settings()["sound"] = not settings()["sound"]
        save_settings()
        self._refresh_setting_buttons()

    def toggle_autoupdate(self):
        settings()["autoupdate"] = not settings()["autoupdate"]
        save_settings()
        self._refresh_setting_buttons()

    def toggle_detail(self):
        settings()["detail"] = not settings()["detail"]
        save_settings()
        self._refresh_setting_buttons()
        self._render()
        self._apply_view()

    def toggle_start_mini(self):
        """Açılışda küncdə kiçik nişan kimi başlamağı söndür/aç."""
        settings()["start_mini"] = not settings().get("start_mini", True)
        save_settings()
        self._refresh_setting_buttons()

    # ---- my.gov.az sessiyasını aktiv saxlama ----
    def toggle_keepalive(self):
        """Sessiya nəzarətini aç/söndür (dərhal təsir edir)."""
        settings()["keepalive"] = not settings().get("keepalive", True)
        save_settings()
        self._refresh_setting_buttons()
        self._sess_update()
        if settings()["keepalive"] and not self._gov.timeout_s and self._gov.logged_in:
            self.toggle_session_analysis()          # açanda sessiya müddəti avtomatik ölçülür

    def _an_set(self, text):
        self._an_text = text
        try:
            if self._an_lbl.winfo_exists():
                self._an_lbl.config(text=text)
        except Exception:
            pass

    def toggle_session_analysis(self):
        """my.gov.az sessiyasının neçə dəqiqəyə bağlandığını ölçür (fonda); təkrar basanda dayandırır."""
        stop = getattr(self, "_an_stop", None)
        th = getattr(self, "_an_thread", None)
        if th is not None and th.is_alive():
            stop.set()
            return
        if not self._gov.logged_in:
            self._an_set("Əvvəl my.gov.az-a giriş edin")
            return
        self._an_stop = stop = threading.Event()

        def work():
            res = self._gov.analyze_session(
                lambda t: self.root.after(0, self._an_set, t), stop)
            self.root.after(0, self._an_set, res[1])
            self.root.after(0, self._sess_update)
        self._an_thread = threading.Thread(target=work, daemon=True)
        self._an_thread.start()
        self._an_set("Analiz başladı (bir neçə dəqiqədən ~1 saata qədər çəkə bilər)")

    def toggle_badge_mode(self):
        """Nişan rejimini dəyiş: 'hover' (siçan üzərində açılsın) ↔ 'click' (oxa basmaqla)."""
        cur = settings().get("badge_mode", "click")
        settings()["badge_mode"] = "hover" if cur == "click" else "click"
        save_settings()
        self._refresh_setting_buttons()
        self._setup_mini_bindings()
        self._draw_mini()

    def cycle_keepalive_s(self):
        """Toxunma aralığı: 30 → 60 → 120 → 180 → 300 s."""
        opts = (30, 60, 120, 180, 300)
        try:
            cur = int(settings().get("keepalive_s", 60) or 60)
            nxt = opts[(opts.index(cur) + 1) % len(opts)]
        except (ValueError, TypeError):
            nxt = 60
        settings()["keepalive_s"] = nxt
        save_settings()
        self._refresh_setting_buttons()
        self._sess_update()

    def _sess_cb(self, _state=None):
        """SessionKeeper fon thread-inden çağırır — UI yalnız əsas thread-də."""
        try:
            self.root.after(0, self._sess_update)
        except Exception:
            pass

    def _sess_tick(self):
        self._sess_update()
        try:
            self.root.after(15000, self._sess_tick)
        except Exception:
            pass

    def _sess_update(self):
        """Sessiya vəziyyəti YALNIZ Ayarlar pəncərəsində göstərilir (əsas ekranda,
        əsas menyuda və cihaz blokunda bu sətir yoxdur)."""
        self._refresh_setting_buttons()

    def toggle_beyan(self):
        settings()["beyan"] = not settings()["beyan"]
        save_settings()
        self._refresh_setting_buttons()
        if settings()["beyan"]:
            # yenidən açılanda qoşulu telefonların bəyanını yoxla
            self._gov_tried.clear()
            for k, v in list(self._active.items()):
                if self._is_phone_key(k):
                    self._gov_auto(v)
        self._render()
        self._apply_view()

    def clear_history(self):
        if not messagebox.askyesno("Tarixçəni sil",
                                   "Bütün tarixçə və loglar (history qovluğu) həmişəlik silinsin? Bunu geri qaytarmaq olmaz.",
                                   parent=self.win_set):
            return
        global _last_history
        try:
            for name in os.listdir(HISTORY_DIR):
                fp = os.path.join(HISTORY_DIR, name)
                if os.path.isfile(fp):
                    os.remove(fp)
            _last_history = None
            self.status_var.set("Tarixçə silindi")
        except Exception as e:
            log_error("clear_history", e)
            self.status_var.set(f"Tarixçə silinmədi: {e}")
        self._fill_history()

    def toggle_full(self):
        """Qlobal qısayol (Ctrl+Alt+A): pəncərəni aç/bağla."""
        if getattr(self, "view", None) == "full":
            self._show(self._idle_view())
        else:
            self._open_full()

    # ---- Avto-başlatma ----
    def toggle_autostart(self):
        set_autostart(not autostart_enabled())
        self._refresh_setting_buttons()

    # ---- D diski: yalnız oxu / yaz+oxu ----
    def _d_readonly(self):
        """True = yalnız oxu, False = yaz+oxu, None = D: tapılmadı."""
        try:
            flags = ctypes.c_uint32()
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                "D:\\", None, 0, None, None, ctypes.byref(flags), None, 0)
            if not ok:
                return None
            return bool(flags.value & 0x00080000)  # FILE_READ_ONLY_VOLUME
        except Exception:
            return None

    def _refresh_d_buttons(self):
        state = self._d_readonly()
        # Aktiv rejim aydın görünür: "✔" işarəsi + rəng. Yalnız oxu = firuzəyi, yaz+oxu = narıncı.
        ro_on = dict(bg="#15302b", fg=self.ACCENT, activebackground="#15302b",
                     activeforeground=self.ACCENT, font=(UI_FONT, 8, "bold"),
                     highlightbackground=self.ACCENT, highlightcolor=self.ACCENT, highlightthickness=2)
        rw_on = dict(bg="#2e2514", fg=self.WARN, activebackground="#2e2514",
                     activeforeground=self.WARN, font=(UI_FONT, 8, "bold"),
                     highlightbackground=self.WARN, highlightcolor=self.WARN, highlightthickness=2)
        idle = dict(bg=self.BTN_BG, fg=self.MUT, activebackground=self.BTN_ACTIVE_BG,
                    activeforeground=self.INFO_FG, font=(UI_FONT, 8),
                    highlightbackground=self.LINE, highlightcolor=self.LINE, highlightthickness=1)
        self.btn_d_ro.config(state="normal", text=("✔ " if state is True else "") + "D: yalnız oxu",
                             **(ro_on if state is True else idle))
        self.btn_d_rw.config(state="normal", text=("✔ " if state is False else "") + "D: yaz + oxu",
                             **(rw_on if state is False else idle))

    def _poll_d(self):
        # Taymer YOXDUR: D: təkrar-təkrar yoxlananda disk "açılıb-bağlanırdı".
        # Vəziyyət yalnız açılışda və düymədən sonra oxunur.
        self._refresh_d_buttons()

    def _d_drive_ok(self):
        """D: yalnız çıxarıla bilən/ikinci disk olarsa icazə (None = uyğundur, str = rədd səbəbi)."""
        k32 = ctypes.windll.kernel32
        dtype = k32.GetDriveTypeW("D:\\")  # mediaya toxunmur
        if dtype not in (2, 3):  # 2=Removable, 3=Fixed
            return "D: uyğun disk deyil (CD/şəbəkə/yoxdur)."
        if os.environ.get("SystemDrive", "C:").upper().startswith("D"):
            return "D: sistem diskidir, toxunulmur."
        return None

    def set_d_mode(self, readonly):
        if getattr(self, "_d_busy", False):
            return   # əvvəlki keçid hələ bitməyib
        why = self._d_drive_ok()
        if why:
            messagebox.showwarning("A-SERVICE", why)
            return
        self._d_busy = True
        self._busy = True
        self._d_progress(readonly, 5)
        threading.Thread(target=self._apply_d_mode, args=(readonly,), daemon=True).start()

    def _d_progress(self, readonly, pct, failed=False):
        """Basılan düymədə faiz göstərir (hər iki düymə bu müddətdə bağlıdır)."""
        btn = self.btn_d_ro if readonly else self.btn_d_rw
        other = self.btn_d_rw if readonly else self.btn_d_ro
        name = "D: yalnız oxu" if readonly else "D: yaz + oxu"
        other.config(state="disabled")
        text = f"{name} — alınmadı ⚠" if failed else f"{name} — {pct}%"
        btn.config(state="disabled", text=text, bg="#2e2514", fg=self.WARN,
                   highlightbackground=self.WARN, highlightcolor=self.WARN)

    def _apply_d_mode(self, readonly):
        ui = lambda pct, failed=False: self.root.after(0, self._d_progress, readonly, pct, failed)
        attr = "set readonly" if readonly else "clear readonly"
        script = os.path.join(tempfile.gettempdir(), "dp_telefon_detektoru.txt")
        no_window = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        ok = False
        try:
            ui(15)
            with open(script, "w") as f:
                f.write(f"select volume D\nattributes volume {attr}\n")
            ui(30)
            if ctypes.windll.shell32.IsUserAnAdmin():
                subprocess.run(["diskpart", "/s", script], capture_output=True, creationflags=no_window)
            else:
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     f"Start-Process diskpart -ArgumentList '/s','\"{script}\"' -Verb RunAs -WindowStyle Hidden -Wait"],
                    creationflags=no_window)
            ui(70)
            # Həqiqətən keçdiyini yoxla (disk vəziyyəti bir az gec yenilənə bilər)
            for i in range(20):
                if self._d_readonly() is readonly:
                    ok = True
                    break
                ui(min(99, 70 + i * 1))
                time.sleep(0.5)
            if ok:
                ui(100)
                time.sleep(0.4)
        except Exception as e:
            log_error("set_d_mode", e)
        finally:
            try:
                os.remove(script)
            except Exception:
                pass
            if not ok:
                ui(0, True)
                time.sleep(2.5)
            self._d_busy = False
            self._busy = False
            self.root.after(0, self._refresh_d_buttons)

    # ---- kopyalama ----
    def _to_clipboard(self, text):
        if text:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update()   # proqram bağlansa da buferdə qalsın

    def _copy_selection(self, event=None):
        try:
            self._to_clipboard(self.text.get("sel.first", "sel.last"))
        except tk.TclError:
            pass   # heç nə seçilməyib
        return "break"

    def _learn_unknown(self):
        """Son görünən naməlum USB cihazına ad ver — növbəti dəfə həmin adla tanınsın."""
        from tkinter import simpledialog
        vp = _vidpid(_LAST_UNKNOWN or "")
        if not vp:
            messagebox.showinfo("A-SERVICE", "Öyrədiləcək naməlum cihaz yoxdur.")
            return
        self._busy = True
        try:
            name = simpledialog.askstring("Öyrət", f"{vp} cihazı üçün ad (məs. Tecno KJ5):", parent=self.root)
        finally:
            self._busy = False
        if name and name.strip():
            learn_device(vp, name)
            self.status_var.set(f"Öyrədildi: {vp} → {name.strip()}")

    def _copy_all(self):
        self._to_clipboard(self.text.get("1.0", "end-1c").strip())

    def _start_hotkey(self):
        """Ümumi qısayol Ctrl+Alt+C: başqa proqramdan da IMEI-ləri kopyalayır."""
        if not hasattr(ctypes, "windll"):
            return
        from ctypes import wintypes
        self._hotkey_ok = False

        def loop():
            u = ctypes.windll.user32
            if not u.RegisterHotKey(None, 1, 0x0002 | 0x0001 | 0x4000, 0x43):   # Ctrl+Alt+C
                return
            self._hotkey_ok = True
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312:   # WM_HOTKEY
                    try:
                        self.root.after(0, self._copy_imeis)
                    except Exception:
                        return
        threading.Thread(target=loop, daemon=True).start()

    def _copy_imeis(self):
        imeis = self._imeis()
        if imeis:
            self._to_clipboard("\n".join(imeis))
            self.status_var.set("IMEI kopyalandı: " + ", ".join(imeis))
        else:
            self.status_var.set("IMEI tapılmadı")

    def _show_copy_menu(self, event):
        self._busy = True   # menyu açıq ikən pəncərə yığılmasın
        try:
            self.copy_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.copy_menu.grab_release()
            self._busy = False

    def _start_drag(self, event):
        self._drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _do_drag(self, event):
        x, y = event.x_root - self._drag[0], event.y_root - self._drag[1]
        self.root.geometry(f"+{x}+{y}")
        self._right, self._top = x + self._cur_w, y   # yeni yer yadda qalsın

    def open_device_manager(self):
        try:
            subprocess.Popen(["mmc.exe", "devmgmt.msc"],
                             creationflags=_no_window())
        except Exception as e:
            log_error("open_device_manager", e)

    def open_task_manager(self):
        try:
            subprocess.Popen(["taskmgr.exe"],
                             creationflags=_no_window())
        except Exception as e:
            if getattr(e, "winerror", None) == 740:
                # taskmgr admin hüququ tələb edir - UAC sorğusu ilə aç
                try:
                    ctypes.windll.shell32.ShellExecuteW(None, "runas", "taskmgr.exe",
                                                        None, None, 1)
                    return
                except Exception as e2:
                    e = e2
            log_error("open_task_manager", e)

    def exit_recovery(self):
        """Yenidən başlat düyməsi: hansı rejimə salınacağını soruşur."""
        win = getattr(self, "win_mode", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        win = self.win_mode = tk.Toplevel(self.root)
        win.title("Yenidən başlat")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.configure(bg=self.BG)
        win.geometry(f"+{max(0, self.root.winfo_x() - 240)}+{self.root.winfo_y() + 40}")
        tk.Label(win, text="Hansı rejimə salınsın?", bg=self.BG, fg=self.ACCENT,
                 font=(UI_FONT, 10, "bold")).pack(anchor="w", padx=10, pady=(8, 4))
        self._busy = True
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_mode_win())
        try:
            apple = bool(usbmux_devices()) or _apple_recovery_present()
        except Exception:
            apple = False
        if apple:   # iPhone qoşuludur: yalnız iPhone üçün keçərli seçimlər
            items = (("iphone_restart", "iPhone: yenidən başlat"),
                     ("recovery", "iPhone: Recovery rejiminə sal"),
                     ("iphone_dfu", "iPhone: DFU-ya sal"),
                     ("iphone_exit", "iPhone: Recovery-dən çıxar"))
        else:
            items = (("normal", "Normal (yenidən başlat)"),
                     ("download", "Download rejimi (Samsung / Odin)"),
                     ("bootloader", "Fastboot (Bootloader) rejimi"),
                     ("recovery", "Recovery rejimi (Android)"),
                     ("sideload", "Sideload (Mi Assistant / ADB sideload)"),
                     ("poweroff", "Söndür (power off)"),
                     ("iphone_dfu", "iPhone: DFU-ya sal"),
                     ("iphone_exit", "iPhone: Recovery-dən çıxar"))
        for mode, txt in items:
            self._tile(win, txt, lambda m=mode: self._mode_pick(m)).pack(fill="x", padx=10, pady=2)
        self._tile(win, "Ləğv et", self._close_mode_win).pack(fill="x", padx=10, pady=(6, 10))

    def _mode_pick(self, m):
        if m == "iphone_dfu":
            self._close_mode_win()
            self._iphone_dfu_dialog()
        else:
            self._do_reboot_mode(m)

    def _iphone_dfu_dialog(self):
        """iPhone DFU rejimi: proqram DFU-nu məcburi edə bilmir, düymə kombinasiyası lazımdır.
        Addım-addım təlimat göstərir və DFU (USB PID 1227) aşkarlananda bildirir."""
        win = tk.Toplevel(self.root)
        win.title("iPhone — DFU rejimi")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.configure(bg=self.BG)
        win.geometry(f"+{max(0, self.root.winfo_x() - 400)}+{self.root.winfo_y() + 40}")
        steps = (
            "iPhone-u kabellə qoşun, sonra modelinizə görə:\n"
            "\n"
            "• iPhone 6s / SE (1-ci nəsil):\n"
            "  Power + Home 8 san saxlayın, Power-u buraxın, Home-u 5 san saxlayın.\n"
            "\n"
            "• iPhone 7 / 7 Plus:\n"
            "  Power + Volume Down 8 san saxlayın, Power-u buraxın, Volume Down-u 5 san saxlayın.\n"
            "\n"
            "• iPhone 8 və yeni (Face ID, SE 2/3):\n"
            "  Volume Up (tez), Volume Down (tez), Side-ı ekran qaralana qədər (~10 san) saxlayın;\n"
            "  sonra Side + Volume Down 5 san, Side-ı buraxın, Volume Down-u 5 san saxlayın.\n"
            "\n"
            "DFU-da ekran tam qara qalır.")
        tk.Label(win, text=steps, bg=self.BG, fg=self.FG, font=(UI_FONT, 9),
                 justify="left", anchor="w").pack(anchor="w", padx=12, pady=(10, 6))
        status = tk.StringVar(value="DFU gözlənilir…")
        tk.Label(win, textvariable=status, bg=self.BG, fg=self.ACCENT,
                 font=(UI_FONT, 10, "bold")).pack(anchor="w", padx=12, pady=(0, 6))
        state = {"job": None}

        def poll():
            try:
                if not win.winfo_exists():
                    return
                ids = _usb_ids_present()
                if "pid_1227" in ids:
                    status.set("DFU rejimi aşkarlandı ✓")
                elif "pid_1281" in ids:
                    status.set("Hazırda Recovery rejimindədir (DFU deyil)")
                else:
                    status.set("DFU gözlənilir…")
                state["job"] = win.after(500, poll)
            except Exception:
                pass

        def close():
            try:
                if state["job"]:
                    win.after_cancel(state["job"])
            except Exception:
                pass
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        self._tile(win, "Bağla", close).pack(fill="x", padx=12, pady=(0, 10))
        poll()

    def _close_mode_win(self):
        win = getattr(self, "win_mode", None)
        if win is not None and win.winfo_exists():
            win.destroy()
        self._busy = False

    def change_csc_dialog(self):
        """CSC (satış kodu) dəyişmə pəncərəsi: yeni kodu seçir/soruşur, təsdiq alır."""
        win = getattr(self, "win_csc", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        win = self.win_csc = tk.Toplevel(self.root)
        win.title("CSC dəyiş")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.configure(bg=self.BG)
        win.geometry(f"+{max(0, self.root.winfo_x() - 240)}+{self.root.winfo_y() + 40}")
        tk.Label(win, text="Yeni CSC (3 hərf, məs: XAA):", bg=self.BG, fg=self.ACCENT,
                 font=(UI_FONT, 10, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
        tk.Label(win, text="DİQQƏT: telefon yenidən başlayacaq. Sınanmamış əməliyyatdır.",
                 bg=self.BG, fg="#ff6b6b", font=(UI_FONT, 8),
                 wraplength=220, justify="left").pack(anchor="w", padx=10)
        
        # Bilinen CSC kodları dropdown-u + əl ilə yazmaq imkanı
        csc_model = adb_model()
        phone_codes = adb_supported_csc()
        if phone_codes:
            csc_db_learn(csc_model, phone_codes)       # real siyahı → ortaq bazaya
        # Region məhdudiyyəti yoxdur: əvvəl telefonun/bazanın kodları, sonra bütün məlum CSC-lər
        csc_src = "telefon (ADB)" if phone_codes else ""
        csc_codes = list(CSC_PRIORITY)
        db_codes, db_src = csc_for_model(csc_model)
        csc_src = csc_src or db_src or "ümumi siyahı"
        for code in phone_codes + db_codes + sorted(CSC_NAMES.keys()):
            if code not in csc_codes:
                csc_codes.append(code)
        tk.Label(win, text=f"{csc_model or 'model bilinmir'} — mənbə: {csc_src} + hamısı", bg=self.BG,
                 fg=self.MUT, font=(UI_FONT, 8)).pack(anchor="w", padx=10)
        csc_display = [f"{code} — {CSC_NAMES.get(code, L('telefon dəstəkləyir'))}" for code in csc_codes]
        csc_var = tk.StringVar(value=csc_display[0] if csc_display else "")
        
        combo = ttk.Combobox(win, textvariable=csc_var, values=csc_display,
                             font=(UI_FONT, 10), state="normal", width=28)
        combo.pack(fill="x", padx=10, pady=(4, 8))
        combo.focus_set()
        
        # Avtomatik filtr: yazdıqda uyğun kodları göstər
        def _filter_csc(*_):
            typed = csc_var.get().strip().upper()
            if not typed:
                combo["values"] = csc_display
            else:
                combo["values"] = [d for d in csc_display if typed in d.split(" — ")[0]]
        csc_var.trace_add("write", _filter_csc)
        
        self._busy = True
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_csc_win())
        self._tile(win, "Göndər", lambda: self._do_change_csc(csc_var.get().split(" — ")[0])).pack(
            fill="x", padx=10, pady=2)
        self._tile(win, "Ləğv et", self._close_csc_win).pack(fill="x", padx=10, pady=(2, 10))

    def _close_csc_win(self):
        win = getattr(self, "win_csc", None)
        if win is not None and win.winfo_exists():
            win.destroy()
        self._busy = False

    def _do_change_csc(self, new_csc):
        self._close_csc_win()

        def st(t):
            self.root.after(0, lambda: self.status_var.set(t))

        def work():
            msg = "CSC dəyişdirilmədi"
            try:
                msg = samsung_write_csc(new_csc, on_status=st)
            except Exception as e:
                log_error("samsung_write_csc", e)
            finally:
                self.root.after(0, lambda: self.status_var.set(msg))
        self.status_var.set("CSC dəyişdirilir...")
        threading.Thread(target=work, daemon=True).start()

    def _do_reboot_mode(self, mode):
        self._close_mode_win()

        def work():
            msg = "Reboot alınmadı"
            try:
                msg = reboot_to(mode)
            except Exception as e:
                log_error("reboot_to", e)
            finally:
                self.root.after(0, lambda: self.status_var.set(msg))
                self.root.after(0, lambda: self.btn_exit_recovery.config(state="normal"))
        self.btn_exit_recovery.config(state="disabled")
        self.status_var.set("Rejimə salınır...")
        threading.Thread(target=work, daemon=True).start()

    def _exit_recovery_old(self):
        def work():
            msg = "Reboot alınmadı"
            try:
                msg = reboot_any_device()
            except Exception as e:
                log_error("exit_recovery", e)
            finally:
                # xəta olsa da düymə yenə aktiv olsun (əvvəl həmişəlik bağlı qalırdı)
                self.root.after(0, lambda: self.status_var.set(msg))
                self.root.after(0, lambda: self.btn_exit_recovery.config(state="normal"))
        self.btn_exit_recovery.config(state="disabled")
        self.status_var.set("Reboot edilir...")
        threading.Thread(target=work, daemon=True).start()

    def update_db(self):
        """İstifadəçi istədiyi vaxt BÜTÜN bazaları dərhal yeniləyir:
        Android (Google) + Apple iPhone/iPad (ipsw.me)."""
        def work():
            parts = []
            try:
                update_model_db(force=True)
                parts.append(f"Android {len(_model_db())}")
            except Exception as e:
                log_error("update_db", e)
            try:
                update_apple_db(force=True)
                parts.append(f"Apple {len(_apple_db())}")
            except Exception as e:
                log_error("update_db.apple", e)
            msg = ("Baza yeniləndi ✓ (" + ", ".join(parts) + ")") if parts \
                else "Baza yenilənmədi (internet?)"
            self.root.after(0, lambda: self.status_var.set(msg))
            self.root.after(0, lambda: self._db_status_refresh())
            self.root.after(0, lambda: self.btn_update_db.config(state="normal", text="Baza yenilə"))
        self.btn_update_db.config(state="disabled", text="Yenilənir...")
        self.status_var.set("Baza yüklənir...")
        threading.Thread(target=work, daemon=True).start()

    def _db_status_refresh(self):
        self._db_status = ModelDbUpdater._status()
        self._refresh_status()

    def open_test_panel(self):
        """'TEST' düyməsi: ADB ilə qoşulu Android telefonda sadə özünü-yoxlama
        paneli. Yalnız OXUMA/qısa təsir əmrləri (dumpsys, pm list, qısa
        vibrasiya) — heç bir yazma/flash əmri yoxdur, risk yoxdur."""
        win = getattr(self, "win_test", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        w = self.win_test = tk.Toplevel(self.root)
        w.title("Testlər")
        w.attributes("-topmost", True)
        w.configure(bg=self.BG)
        w.resizable(False, False)
        pad = 8

        serials = list(getattr(self.adb_watcher, "_known", set()))
        result_var = tk.StringVar(
            value="Android telefon tapılmadı (USB debugging aktiv olmalıdır)." if not serials
            else "Nəticə üçün bir test seç.")

        tk.Label(w, text="Cihaz testləri (ADB)", bg=self.BG, fg=self.STATUS_FG,
                 font=(UI_FONT, 9, "bold")).pack(anchor="w", padx=pad, pady=(pad, 2))
        tk.Label(w, textvariable=result_var, bg=self.BG, fg=self.MUT, font=(UI_FONT, 8),
                 wraplength=320, justify="left").pack(anchor="w", padx=pad, pady=(0, 8))

        def run(cmd, label, parse=None):
            if not serials:
                result_var.set("Android telefon tapılmadı (ADB).")
                return
            serial = serials[0]
            result_var.set(f"{label}: oxunur...")

            def work():
                try:
                    with _ADB_LOCK:
                        _adb_server_start()
                        out = subprocess.run(
                            [ADB_EXE, "-s", serial, "shell", cmd],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="ignore", timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                        ).stdout
                        adb_release()
                    text = (parse(out) if parse else out.strip()) or "Bu cihazda dəstəklənmir"
                except Exception as e:
                    text = "Bu cihazda dəstəklənmir"
                    log_error("test_panel", e)
                self.root.after(0, lambda: result_var.set(f"{label}: {text}"))

            threading.Thread(target=work, daemon=True).start()

        def _vibrate():
            run("cmd vibrator_manager vibrate 400 test 2>/dev/null || "
                "cmd vibrator vibrate 400 test 2>/dev/null", "Vibrasiya",
                lambda o: "Göndərildi ✔")

        def _sensors():
            def parse(out):
                names = [l.split(":", 1)[1].strip() for l in out.splitlines()
                         if "Name:" in l or "name:" in l]
                return ", ".join(names[:6]) if names else None
            run("dumpsys sensorservice | grep -i name | head -20", "Sensorlar", parse)

        def _gps():
            run("dumpsys location | grep -m1 -i 'fix\\|last location'", "GPS",
                lambda o: o.strip() or None)

        def _fp():
            run("pm list features | grep -i fingerprint", "Barmaq izi",
                lambda o: "Var ✔" if o.strip() else "Yoxdur")

        def _hz():
            run("dumpsys display | grep -m1 -i 'refresh-rate\\|fps'", "Ekran Hz",
                lambda o: o.strip() or None)

        tests_row = tk.Frame(w, bg=self.BG)
        tests_row.pack(fill="x", padx=pad, pady=(0, 4))
        for text, fn in (("Vibrasiya", _vibrate), ("Sensorlar", _sensors),
                          ("GPS", _gps), ("Barmaq izi", _fp), ("Ekran Hz", _hz)):
            self._tile(tests_row, text, fn, font=(UI_FONT, 8)).pack(
                side="left", expand=True, fill="x", padx=2)

        tk.Label(w, text="Qeyd: yalnız oxuma/qısa testlər — heç bir yazma əmri yoxdur.",
                 bg=self.BG, fg=self.MUT, font=(UI_FONT, 7)).pack(
            anchor="w", padx=pad, pady=(0, pad))

    def refresh_devices(self):
        """'Yenilə' düyməsi: ADB tapmadığı/köhnəlmiş oxuduğu telefonu dərhal
        yenidən oxumağa məcbur edir (kabeli çıxarıb-taxmağa ehtiyac qalmır)."""
        try:
            # Əvvəlcə öz port qeydlərimizi təmizlə: köhnə "məşğul" işarəsi
            # təkrar cəhdi özümüzə qarşı çevirməsin.
            release_all_ports()
            self.adb_watcher.force_recheck()
            self.watcher.force_recheck()
            self.status_var.set("Yenidən yoxlanılır...")
        except Exception as e:
            log_error("refresh_devices", e)

    def on_detect(self, dev_id, result, raw_name):
        self.root.after(0, self._set_entry, dev_id, result)
        # Yalnız YENİ cihaz üçün 5 s-lik məlumat pəncərəsi (tekrar oxunuşda yox)
        self.root.after(0, self._maybe_popup, dev_id)

    def on_remove(self, dev_id):
        self.root.after(0, self._remove_entry, dev_id)

    def _is_phone_key(self, dev_id):
        return dev_id == SAMSUNG_KEY or dev_id.startswith(("phone:", "mtp:", "chip:"))

    def _set_entry(self, dev_id, result):
        if dev_id not in self._active and self._is_phone_key(dev_id):
            play_sound(True)
        now = datetime.now().strftime("%H:%M:%S")
        if "\n" in result or dev_id == SAMSUNG_KEY or dev_id.startswith(("chip:", "phone:")):
            self._active[dev_id] = result      # olduğu kimi, vaxt və ✅ olmadan
        else:
            self._active[dev_id] = f"[{now}] ✅ {result}"
        self._render()
        self._apply_view()
        self._refresh_status()
        if self._is_phone_key(dev_id):
            self._gov_auto(result)

    def _remove_entry(self, dev_id):
        if dev_id in self._active:
            if self._is_phone_key(dev_id):
                play_sound(False)
                history_add(self._active[dev_id])
            self._popup_seen.discard(dev_id)   # yeniden qoşulanda popup gene görünsün
            del self._active[dev_id]
            self._render()
            self._apply_view()
            self._refresh_status()

    # ---- 5 s-lik məlumat pəncərəsi (Model / Codename / Bit / IMEI) ----
    POPUP_MS = 5000

    def _simple_view_text(self):
        """Qoşulu bütün telefonların sadə görünüşü. Bir neçə telefon tek blokda
        birleşdirilmiş ola biler (Samsung) — her telefona ayrıca baxırıq ki,
        her biri öz Model/Bit/IMEI-sini saxlasın."""
        blocks = []
        for k, v in self._active.items():
            if not self._is_phone_key(k):
                continue
            for sub in (v or "").split("\n\n"):
                s = simple_phone_block(sub)
                if s:
                    blocks.append(s)
        return "\n\n".join(blocks)

    def _maybe_popup(self, dev_id):
        """Yalnız YENİ cihaz geldikde məlumat pəncərəsi açılır. Artıq qoşulu
        telefonun dövri tekrar oxunuşu pəncərəni yeniden AÇMIR — yalnız
        görünürse məzmununu yenileyir (ikinci pəncərə yığılmır)."""
        if not self._is_phone_key(dev_id):
            return
        new = dev_id not in self._popup_seen
        if self.view == "full":
            self._popup_seen.add(dev_id)
            return          # tam proqram artıq açıqdır — popup lazım deyil
        text = self._simple_view_text()
        if not text:
            # hele oxunaqlı sahe yoxdur (mes. ilk "Samsung telefon tapıldı"
            # xeberdarlığı) — "görülmüş" saymırıq, növbeti oxunuşda popup açar
            return
        self._popup_seen.add(dev_id)
        alive = self._info_win is not None and self._info_win.winfo_exists()
        if new:
            self._show_info_popup(text)
        elif alive and text != self._popup_text:
            self._set_info_text(text)
            self._fit_info_popup()
            self._arm_popup_timer()

    def _show_info_popup(self, text):
        """Kiçik, həmişə üstdə, düğmesiz məlumat pəncərəsi — 5 s sonra özü
        bağlanır (after(5000), bloklayan sleep yoxdur). Tam pəncərə küncdə
        gizli qalır; klaviatura fokusu alınmır."""
        win = self._info_win
        try:
            alive = win is not None and win.winfo_exists()
        except Exception:
            alive = False
        if not alive:
            win = self._info_win = tk.Toplevel(self.root)
            win.withdraw()            # ölçü verilene qeder görünmesin (qığılcım yox)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            try:
                win.attributes("-alpha", 0.97)
            except tk.TclError:
                pass
            _ibg, _iline, _ifg = self._info_colors()
            win.configure(bg=_iline)
            self._info_lbl = tk.Label(win, bg=_ibg, fg=_ifg,
                                      font=("Consolas", 11), justify="left",
                                      anchor="w", padx=12, pady=9, wraplength=460)
            self._info_lbl.pack(fill="both", expand=True, padx=1, pady=1)
            self._info_lbl._i18n_skip = True    # blok mətni: etiketlər localize_block ilə
            self._info_cv = tk.Canvas(win, highlightthickness=0, bd=0)
            win._keep = self._info_lbl._keep = self._info_cv._keep = True    # əsas temanın rəng dəyişməsi toxunmasın
        self._popup_text = text
        self._apply_info_colors()
        self._set_info_text(text)
        self._fit_info_popup()
        win.deiconify()
        win.lift()
        self._arm_popup_timer()

    def _info_colors(self):
        """Balaca info pəncərəsinin (fon, haşiyə, yazı) rəngləri: öz tema/rəng seçimi,
        "auto" olanda əsas temaya uyğun."""
        st = settings()
        main = st.get("theme") if st.get("theme") in THEMES else "dark"
        mode = st.get("info_theme") if st.get("info_theme") in THEMES else main
        th = THEMES[mode]
        key = st.get("info_accent")
        if key in ACCENTS:
            fg = ACCENTS[key][2 if mode == "light" else 1]
        elif mode == main:
            fg = self.INFO_FG
        else:
            _n, dk, lt = ACCENTS.get(st.get("accent"), ACCENTS["green"])
            fg = lt if mode == "light" else dk
        return th["BG"], th["LINE"], fg

    def _apply_info_colors(self):
        win = getattr(self, "_info_win", None)
        if win is None or not win.winfo_exists():
            return
        bg, line, fg = self._info_colors()
        cv = self._info_cv
        if settings().get("info_bg", True):
            win.configure(bg=line)
            self._info_lbl.configure(bg=bg, fg=fg)
            cv.pack_forget()
            if not self._info_lbl.winfo_manager():
                self._info_lbl.pack(fill="both", expand=True, padx=1, pady=1)
            try:
                win.attributes("-transparentcolor", "")
            except tk.TclError:
                pass
        else:
            # fonsuz: pəncərə şəffaf rəngdədir, yazı kontur ilə çəkilir (hər fonda oxunur)
            key = self.INFO_KEY
            win.configure(bg=key)
            cv.configure(bg=key)
            self._info_lbl.pack_forget()
            if not cv.winfo_manager():
                cv.pack()
            try:
                win.attributes("-transparentcolor", key)
            except tk.TclError:
                pass
        self._draw_info_cv(getattr(self, "_popup_text", ""))

    INFO_KEY = "#010203"     # fonsuz info: bu rəng şəffaf olur

    def _draw_info_cv(self, text):
        """Fonsuz rejimdə info mətni: kontur + yazı."""
        cv = self._info_cv
        cv.delete("all")
        if settings().get("info_bg", True):
            return
        _bg, _line, fg = self._info_colors()
        lines = localize_block(text or "").split("\n")
        f = tkfont.Font(root=self.root, family="Consolas", size=11)
        ls = f.metrics("linespace")
        w = max([f.measure(l) for l in lines] + [40]) + 16
        h = ls * len(lines) + 12
        cv.configure(width=w, height=h)
        lum = int(fg[1:3], 16) * 0.3 + int(fg[3:5], 16) * 0.59 + int(fg[5:7], 16) * 0.11
        edge = "#000000" if lum > 128 else "#ffffff"
        for i, line in enumerate(lines):
            x, y = 8, 6 + i * ls
            for dx, dy in ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)):
                cv.create_text(x + dx, y + dy, text=line, anchor="nw", font=f, fill=edge)
            cv.create_text(x, y, text=line, anchor="nw", font=f, fill=fg)

    def _set_info_text(self, text):
        self._info_lbl.config(text=localize_block(text))
        self._popup_text = text
        self._draw_info_cv(text)

    def set_info_style(self, theme=None, accent=None, bg=None):
        """Ayarlar: info pəncərəsinin temasını / yazı rəngini seç ("auto" = əsas tema)."""
        if theme:
            settings()["info_theme"] = theme
        if accent:
            settings()["info_accent"] = accent
        if bg is not None:
            settings()["info_bg"] = bg
        save_settings()
        self._apply_info_colors()
        # nümunə: dəyişikliyi görmək üçün pəncərə qısa müddət açılır
        self._show_info_popup(getattr(self, "_popup_text", "") or "Model : Samsung A22")

    def _fit_info_popup(self):
        """Pəncərəni məzmuna göre ölçüb sağ kənar zolağının yanında yerleşdirir."""
        win = self._info_win
        if win is None or not win.winfo_exists():
            return
        win.update_idletasks()
        w = max(170, win.winfo_reqwidth())
        h = max(40, win.winfo_reqheight())
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        # həmişə sağ yuxarı küncdə (nişan harada olursa olsun)
        left, top, right, _bottom = self._monitor_rect_tk()
        x = max(left, right - w - 6)
        y = top + 6
        win.geometry(f"{w}x{h}+{x}+{y}")

    def _arm_popup_timer(self):
        self._cancel_popup_timer()
        self._popup_job = self.root.after(self.POPUP_MS, self._hide_info_popup)

    def _cancel_popup_timer(self):
        if self._popup_job:
            try:
                self.root.after_cancel(self._popup_job)
            except Exception:
                pass
            self._popup_job = None

    def _hide_info_popup(self):
        """5 s bitdi: pəncərə bağlanır. Fokus heç vaxt istenmeyib, ona göre
        klaviatura fokusu heç yerde ilişib qalmır."""
        self._popup_job = None
        win = self._info_win
        self._info_win = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        self._popup_text = ""

    def _display_text(self):
        # bloklar arasında boş sətir — bir neçə telefon qarışmasın
        if not self._active:
            return self.EMPTY_MSG
        show_all = settings().get("detail", True)
        return plain_glyphs("\n\n".join(
            arrange_block(self._with_gov(self._fold_sensors(v)), show_all, self._detail_open)
            for v in self._active.values()))

    def _imeis(self):
        """Qoşulu telefonların IMEI-ləri (maskasız, xam mətndən)."""
        raw = "\n".join(self._active.values())
        return list(dict.fromkeys(re.findall(r"IMEI(?: \d)?\s*:\s*(\d{15})", raw)))

    def _with_gov(self, block):
        """Hər telefon bloku AYRICA işlənir (eyni markanın iki telefonu bir
        bloka düşse belə, hər biri öz IMEI/Bəyan/Qeydiyyat sətirini alır)."""
        out = []
        for phone in (block or "").split("\n\n"):
            if phone.strip():
                out.append(self._with_gov_one(phone))
        return "\n\n".join(out)

    def _beyan_line(self, nums):
        """Bəyan sətri: YALNIZ nəticə işarəsi (✅ / ⛔️ / … / —). Səbəb mətni
        bloka yazılmır — loga gedir (log_note). Uydurulmur."""
        if not nums:
            log_note("Bəyan", "IMEI oxunmadı — Bəyan yoxlanıla bilməz")
            return ""
        recs = [self._gov_res.get(n) or {} for n in nums]
        vals = [r.get("decl") for r in recs]
        pending = [n for n, v, r in zip(nums, vals, recs) if v is None and "decl" not in r]
        if pending:
            if any(n not in self._gov_tried for n in pending):
                log_note("Bəyan", "yoxlama növbəyə düşmədi")
                return ""
            return "…"
        if vals and all(v == "Olunub" for v in vals):
            return "✅"
        if any(v == "Olunmayıb" for v in vals):
            return "⛔️"
        reasons = [r.get("decl_note") or r.get("note") for r in recs if not r.get("decl")]
        reasons = [x for x in dict.fromkeys(reasons) if x]
        log_note("Bəyan", "yoxlanmadı — " + ("; ".join(reasons) if reasons else "cavab yoxdur"))
        return ""

    def _with_gov_one(self, block):
        """Bir telefon: IMEI sətirlərinə işarə, altına Bəyan/Qeydiyyat."""
        lines = block.split("\n")
        nums, last, done = [], -1, []
        im_re = r"^(IMEI(?: \d)?) : (\d{15})( ✔)?\s*$"   # ✔ — Luhn işarəsi
        multi = sum(1 for l in lines if re.match(im_re, l)) > 1
        for i, l in enumerate(lines):
            m = re.match(im_re, l)
            if not m:
                continue
            if multi and m.group(1) == "IMEI":
                lines[i] = l = f"IMEI 1 : {m.group(2)}{m.group(3) or ''}"
                m = re.match(im_re, l)
            last = i
            nums.append(m.group(2))
            r = self._gov_res.get(m.group(2)) or {}
            reg = r.get("reg")
            if reg and reg.get("status"):
                st = reg.get("status")
                num = m.group(2)
                if st == "ok":
                    lines[i] = f"{m.group(1)} : {num} ✅"
                elif st == "unreg":
                    lines[i] = f"{m.group(1)} : xxx{num[3:]} ❌"
                elif st == "credit":
                    firm = re.sub(r"\s*\(.*$", "", reg.get("label") or "").strip()
                    lines[i] = f"{m.group(1)} : {num} 🛑" + (f"({firm})" if firm else "")
                else:
                    lines[i] = f"{m.group(1)} : {num} ❔"
            if r.get("reg_done"):
                done.append(r)
        extra = []
        # Bəyan: IMEI oxunursa HƏMİŞƏ göstərilir (əvvəl "decl" açarı yoxdursa
        # sətir tamamilə yox olurdu — bəzi modellərdə görünməməsinin səbəbi).
        if settings().get("beyan", True):
            _bl = self._beyan_line(nums)
            if _bl:
                extra.append("Bəyan : " + _bl)
        if done:
            ok = all((r.get("reg") or {}).get("status") for r in done)
            extra.append("Qeydiyyat : " + ("✅" if ok else "⛔️"))
        # my.gov.az-ın qeyd mətnləri blokda cümlə kimi görünmür — loga yazılır
        for _n in dict.fromkeys(r.get("note") for r in (
                done or [self._gov_res.get(n) or {} for n in nums]) if r.get("note")):
            log_note("my.gov.az", _n)
        if last < 0:
            # IMEI sətri yoxdur — yalnız Bəyan/Qeydiyyat işarəsi əlavə olunur
            return "\n".join(lines + extra)
        return "\n".join(lines[:last + 1] + extra + lines[last + 1:])

    def _fold_sensors(self, block):
        """'Sensor : hamısı var (a; b; c)' -> 'Sensor : hamısı var ▾'; basanda siyahı açılır."""
        out = []
        for l in block.split("\n"):
            m = re.match(r"^(Sensor : .*?) \((.+)\)$", l)
            if not m:
                out.append(l)
            elif self._sensors_open:
                out.append(m.group(1) + " ▴")
                out += ["   • " + x.strip() for x in m.group(2).split(";")]
            else:
                out.append(m.group(1) + " ▾")
        return "\n".join(out)

    def _toggle_sensors(self):
        self._sensors_open = not self._sensors_open
        self._render()

    def _toggle_detail_open(self):
        self._detail_open = not self._detail_open
        self._render()

    def _render(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        disp = self._display_text()
        shown = localize_block(disp)          # yalnız etiketlər tərcümə olunur, tapılan dəyərlər yox
        self.text.insert("end", shown + "\n")
        self.text.tag_remove("bad", "1.0", "end")
        self.text.tag_remove("sens", "1.0", "end")
        self.text.tag_remove("detl", "1.0", "end")
        self.text.tag_configure("gok", foreground="#2ecc71")
        self.text.tag_configure("gno", foreground=self.BAD)
        self.text.tag_configure("gwarn", foreground="#e6a817")
        for i, (line, sline) in enumerate(zip(disp.split("\n"), shown.split("\n")), 1):
            for mm in re.finditer(r"[✔✘⚠]|!(?=\()", sline):
                tg = {"✔": "gok", "✘": "gno", "⚠": "gwarn", "!": "gwarn"}[mm.group()]
                self.text.tag_add(tg, f"{i}.{mm.start()}", f"{i}.{mm.end()}")
            if _is_bad(line):
                self.text.tag_add("bad", f"{i}.0", f"{i}.end")
            if line.startswith("Sensor :") and line.rstrip().endswith(("▾", "▴")):
                self.text.tag_add("sens", f"{i}.0", f"{i}.end")
            if line in (f"{DETAIL_TOGGLE} ▾", f"{DETAIL_TOGGLE} ▴"):
                self.text.tag_add("detl", f"{i}.0", f"{i}.end")
        self.text.configure(state="disabled")
        # Tam pəncərə açıqdırsa məlumat dəyişəndə hündürlüyü də yenilə
        if getattr(self, "view", None) == "full" and hasattr(self, "_right"):
            h = self._full_height()
            # Siçan pəncərənin içindədirsə kiçiltmə — pəncərə siçanın altından
            # "qaçmasın" (böyütmək olar); siçan çıxanda onsuz da yığışır
            if h < self._cur_h and self._mouse_inside():
                h = self._cur_h
            self._place(self.FULL_W, h)
        # Mini nişan sabitdir ("A-SERVICE") — Canvas-da çəkilir, burada toxunulmur

    def on_wmi_status(self, msg):
        self._wmi_status = msg
        self._refresh_status()

    def on_db_status(self, msg):
        if msg != self._db_status:
            self._db_status = msg
            self._refresh_status()

    def on_fastboot_status(self, msg):
        if msg != self._fastboot_status:   # hər 0.5 san. eyni mətni yeniləmə
            self._fastboot_status = msg
            self._refresh_status()

    def _phone_count(self):
        """Ekrandakı telefon bloklarının sayı — bütün rejimlər: adi/ADB/Fastboot
        (phone:), Samsung, generic MTP (mtp:), Qualcomm/MTK/Spreadtrum (chip:),
        iPhone Recovery/DFU və Exynos BootROM (çoxsətirli blok). Tək sətirli
        "Naməlum cihaz" kimi yazılar sayılmır."""
        n = 0
        for key, text in self._active.items():
            if key == SAMSUNG_KEY or key.startswith(("phone:", "mtp:", "chip:")) \
                    or "\n" in text:
                n += 1
        return n

    def _refresh_status(self):
        # APP_VERSION artıq başlıqdakı çipdə görünür — status: Telefon/Fastboot/Baza
        # (USB izləyicisinin öz mesajı yalnız xəta olanda görünür).
        # İzləyici thread-lərindən də çağırılır — _active yalnız əsas (Tk) thread-də
        # oxunsun deyə hesablama after() içindədir.
        def apply():
            parts = [p for p in (f"Telefon: {self._phone_count()}", self._wmi_status,
                                 self._fastboot_status, self._db_status) if p]
            text = " | ".join(parts)
            if text != self.status_var.get():   # eyni mətni təkrar çəkmə
                self.status_var.set(text)
        self.root.after(0, apply)

    # ---- səssiz proqram yeniləməsi ----
    def _update_idle(self):
        return (not self._busy and not getattr(self._gov, "busy", False)
                and not getattr(self._gov, "analyzing", False) and self.view == "mini")

    def _update_tick(self):
        """Hər dəqiqə: yeni versiya yoxlanır (3 saatdan bir), hazırdırsa və proqram boşdursa əvəz edilir."""
        try:
            if getattr(sys, "frozen", False):
                ready = getattr(self, "_upd_ready", None)
                if ready:
                    if os.path.isfile(ready) and self._update_idle():
                        bat = update_apply_script(ready, sys.executable)
                        subprocess.Popen(["cmd", "/c", bat], close_fds=True, creationflags=0x08000000 | 0x00000200)
                        log_at("UPDATE", "yeni versiya quraşdırılır, proqram yenidən açılacaq")
                        self.on_close()
                        return
                elif not getattr(self, "_upd_running", False) and time.time() - getattr(self, "_upd_last", 0) > 3 * 3600:
                    self._upd_last = time.time()
                    self._upd_running = True

                    def work():
                        try:
                            self._upd_ready = update_download()
                        except Exception as e:
                            log_error("update_download", e)
                        self._upd_running = False
                    threading.Thread(target=work, daemon=True).start()
        except Exception as e:
            log_error("update_tick", e)
        self.root.after(60000, self._update_tick)

    # ---- İMEI yoxlama linkini dəyişmək (sual-cavabla) ----
    IMEI_QUIZ_RESERVE = (   # ehtiyatda (hazırda işlənmir): paytaxt sualları
        ("Ouagadougou (Vaqaduqu) hansı ölkənin paytaxtıdır?", ("burkina faso", "burkina-faso", "burkinafaso", "буркина-фасо", "буркина фасо")),
        ("Gitega (Giteqa) hansı ölkənin paytaxtıdır?", ("burundi", "бурунди")),
        ("Burundinin paytaxtı hansı şəhərdir?", ("gitega", "giteqa", "bujumbura", "bucumbura", "гитега", "бужумбура")),
        ("Tegucigalpa (Tequsiqalpa) hansı ölkənin paytaxtıdır?", ("honduras", "гондурас")),
        ("Mbabane hansı ölkənin paytaxtıdır?", ("esvatini", "eswatini", "svaziland", "swaziland", "эсватини", "свазиленд")),
    )

    @staticmethod
    def _math_quiz():
        """Link dəyişmə sualı: toplama və ya çıxma (məs. 17 + 13 = ?). Cavab həmişə müsbət tam ədəddir."""
        import random
        if random.random() < 0.5:
            a, b = random.randint(10, 99), random.randint(10, 99)
            return f"{a} + {b} = ?", (str(a + b),)
        a = random.randint(20, 99)
        b = random.randint(10, a - 1)
        return f"{a} - {b} = ?", (str(a - b),)

    @staticmethod
    def _norm_answer(t):
        import unicodedata
        t = (t or "").strip().lower().replace("ə", "e").replace("ı", "i")
        t = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
        return t

    def change_imei_url_dialog(self):
        """Ayarlar: İMEI yoxlama linki. Əvvəl sual verilir; düz cavabdan sonra link dəyişir."""
        import random
        win = tk.Toplevel(self.root)
        win.title("İMEI yoxlama linki")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.configure(bg=self.BG)
        win.geometry(f"+{max(0, self.root.winfo_x() - 380)}+{self.root.winfo_y() + 60}")
        q, answers = self._math_quiz()
        ok = {self._norm_answer(a) for a in answers}
        box = tk.Frame(win, bg=self.BG)
        box.pack(fill="both", padx=12, pady=10)
        tk.Label(box, text="Dəyişmək üçün suala cavab verin:", bg=self.BG, fg=self.ACCENT,
                 font=(UI_FONT, 10, "bold")).pack(anchor="w")
        tk.Label(box, text=q, bg=self.BG, fg=self.INFO_FG, font=(UI_FONT, 10),
                 wraplength=420, justify="left").pack(anchor="w", pady=(4, 4))
        ent = tk.Entry(box, font=(UI_FONT, 10), width=48)
        ent.pack(anchor="w")
        ent.focus_set()
        msg = tk.Label(box, text="", bg=self.BG, fg=self.MUT, font=(UI_FONT, 8),
                       wraplength=420, justify="left")
        msg.pack(anchor="w", pady=(4, 4))
        btns = tk.Frame(box, bg=self.BG)
        btns.pack(anchor="w")
        state = {"step": 1}

        def go(_e=None):
            if state["step"] == 1:
                if self._norm_answer(ent.get()) in ok:
                    state["step"] = 2
                    ent.delete(0, "end")
                    ent.insert(0, gov_service_url())
                    msg.config(text="Link yalnız https:// ilə başlamalıdır.", fg=self.MUT)
                    go_btn.config(text="Saxla")
                    reset_btn.pack(side="left", padx=(6, 0))
                else:
                    msg.config(text="Cavab düz deyil.", fg="#ff6b6b")
                return
            u = ent.get().strip()
            if not u.startswith("https://") or len(u) < 12 or " " in u:
                msg.config(text="Link yalnız https:// ilə başlamalıdır.", fg="#ff6b6b")
                return
            settings()["imei_url"] = u
            save_settings()
            win.destroy()

        def reset():
            settings().pop("imei_url", None)
            save_settings()
            win.destroy()
        go_btn = self._tile(btns, "Yoxla", go)
        go_btn.pack(side="left")
        reset_btn = self._tile(btns, "Standarta qaytar", reset)
        ent.bind("<Return>", go)

    def on_close(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        # Tk döngüsü məşğul olsa belə proses 1.5 saniyədən sonra mütləq bitsin
        watchdog = threading.Timer(1.5, lambda: os._exit(0))
        watchdog.daemon = True
        watchdog.start()
        # pəncərə dərhal yox olsun (brauzer bağlanması arxa planda gedir)
        try:
            self.root.withdraw()
        except Exception:
            pass
        for k, v in list(self._active.items()):
            if self._is_phone_key(k):
                history_add(v)
        self.watcher.stop()
        self.fastboot_watcher.stop()
        self.adb_watcher.stop()
        self.iphone_watcher.stop()
        self.mtp_watcher.stop()
        self.db_updater.stop()
        try:
            self.keeper.stop()
        except Exception:
            pass
        self._cancel_popup_timer()
        self._hide_info_popup()
        try:
            self._save_badge_pos()          # bağlananda mövqe itməsin
        except Exception:
            pass
        # Chrome/sessiya bağlanışı ayrı thread-də; Tk-nı 4 saniyədən çox bloklamır
        self._close_done = threading.Event()

        def _finish():
            try:
                self._gov.close()
            except Exception:
                pass
            finally:
                self._close_done.set()
        threading.Thread(target=_finish, daemon=True).start()
        self._close_wait(0)

    def _close_wait(self, ticks):
        """Hər 100 ms yoxlayır; bitəndə və ya 1.5 saniyə keçəndə pəncərəni məhv edir."""
        if self._close_done.is_set() or ticks >= 15:
            try:
                self.root.destroy()
            except Exception:
                pass
        else:
            self.root.after(100, self._close_wait, ticks + 1)


# =========================================================================
#  İLK AÇILIŞDA ÇATIŞMAYAN SÜRÜCÜLƏRİ AVTOMATİK QURAŞDIRMA (offline)
# =========================================================================
# EXE-nin yanında 'drivers\' qovluğu olarsa, orada olan quraşdırıcılardan
# çatışmayan komponentləri BİR dəfə (bir UAC icazəsi ilə) səssizcə qurur.
# İnternet lazım deyil. Hər şey qurulubsa heç nə etmir — hər açılışda
# yoxlama cəmi bir neçə millisaniyədir, qurma yalnız həqiqətən çatışanda olur.
#
# platform-tools (adb/fastboot) QURAŞDIRMA tələb etmir — EXE-nin yanında
# 'platform-tools' qovluğu kimi gətirmək kifayətdir (find_tool onu tapır).

def _app_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _nowin():
    return subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def _apple_present():
    """Apple Mobile Device Support qurulubmu? (iPhone üçün usbmux + DLL)."""
    dll = os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                       "Common Files", "Apple", "Mobile Device Support", "MobileDevice.dll")
    if os.path.isfile(dll):
        return True
    try:
        out = subprocess.run(["sc", "query", "Apple Mobile Device Service"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_nowin())
        return "SERVICE_NAME" in (out.stdout or "")
    except Exception:
        return False


def _samsung_driver_present():
    """Samsung USB sürücüsü (modem/download portu) qurulubmu?"""
    sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
    drv = os.path.join(sysroot, "System32", "drivers")
    for f in ("ssudbus.sys", "ssudmdm.sys", "ssudserd.sys", "ssudmdmmgmt.sys"):
        if os.path.isfile(os.path.join(drv, f)):
            return True
    return False


def _vcredist_present():
    """Visual C++ 2015-2022 x64 Redistributable qurulubmu?"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64") as k:
            val, _ = winreg.QueryValueEx(k, "Installed")
            return bool(val)
    except Exception:
        return False


# (ad, yoxlama, fayl adı namizədləri — baş hərflərə həssas deyil)
_DRIVER_SPECS = [
    ("Apple Mobile Device Support (iPhone)", _apple_present,
     ("applemobiledevicesupport64.msi", "applemobiledevicesupport.msi",
      "appledevices", "itunes64setup.exe", "itunessetup.exe")),
    ("Samsung USB Driver", _samsung_driver_present,
     ("samsung_usb_driver", "samsungusbdriver", "samsung usb driver")),
    ("Visual C++ Redistributable", _vcredist_present,
     ("vc_redist.x64.exe", "vcredist_x64.exe")),
]


def _find_installer(drivers_dir, name_hints):
    """drivers\\ içində adı namizədlərdən birinə uyğun .exe/.msi faylı tapır."""
    try:
        files = os.listdir(drivers_dir)
    except Exception:
        return None
    low = {f.lower(): f for f in files}
    # əvvəl dəqiq ad, sonra 'başlanğıcla uyğun' axtarışı
    for hint in name_hints:
        if hint in low:
            return os.path.join(drivers_dir, low[hint])
    for hint in name_hints:
        for lf, orig in low.items():
            if (lf.endswith(".exe") or lf.endswith(".msi")) and lf.startswith(hint):
                return os.path.join(drivers_dir, orig)
    return None


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong), ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p), ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p), ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_ulong), ("hIcon", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _elevate_run_wait(cmd_file):
    """cmd faylını admin (UAC) ilə işə salır və bitməsini gözləyir.
    UAC rədd edilsə / xəta olsa False."""
    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = "cmd.exe"
    sei.lpParameters = f'/c ""{cmd_file}""'
    sei.nShow = 1  # pəncərə görünsün — gedişat bilinsin
    try:
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            return False
        if sei.hProcess:
            # Sonsuz yox — ən çox 5 dəqiqə gözlə. İlişən quraşdırıcı proqramı
            # (hələ pəncərə görünməzkən) həmişəlik dondurmasın.
            ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 300000)
            ctypes.windll.kernel32.CloseHandle(sei.hProcess)
        return True
    except Exception as e:
        log_error("elevate_run_wait", e)
        return False


def _setup_marker():
    """İlk-açılış yoxlamasının bir dəfə olduğunu qeyd edən fayl (quraşdırılmış qovluqda;
    silinəndə birlikdə gedir)."""
    return os.path.join(_log_dir, "setup_done.txt")


def _write_marker(path, status=None):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("A-SERVICE ilk yoxlama: " + datetime.now().isoformat() + "\n")
            for n, p, i in (status or []):
                f.write(("VAR    " if p else "YOX    ") + n + "\n")
    except Exception as e:
        log_error("write_marker", e)


def ensure_dependencies():
    """YALNIZ İLK AÇILIŞDA işləyir (marker faylı ilə — hər dəfə yox):
      • Nəsə çatışırsa → soruşur; «Bəli» desə köhnə sürücünü silib yenisini qurur.
      • Hər şey varsa → qısa «hazırdır» məlumatı göstərir.
    Sonrakı açılışlarda heç nə etmir — proqram sakitcə açılır."""
    if os.name != "nt":
        return False

    marker = _setup_marker()
    if os.path.isfile(marker):
        return False          # ilk açılış artıq olub — sakitcə aç

    drivers = os.path.join(_app_base_dir(), "drivers")

    # hər komponentin vəziyyəti: (ad, var_mı, installer_yolu | None)
    status = []
    for name, check, hints in _DRIVER_SPECS:
        try:
            present = bool(check())
        except Exception:
            present = True    # yoxlaya bilmədiksə, toxunma
        inst = None if present else _find_installer(drivers, hints)
        status.append((name, present, inst))

    pending = [(n, i) for n, p, i in status if (not p) and i]
    cant = [n for n, p, i in status if (not p) and (not i)]

    # --- HƏR ŞEY VAR: yalnız məlumat göstər ---
    if not pending:
        if cant:      # yalnız problem varsa xəbər ver; hər şey qaydasındadırsa sakit aç
            try:
                messagebox.showinfo(
                    "A-SERVICE",
                    "Qurula bilmədi (quraşdırıcı tapılmadı):\n\n"
                    + "\n".join(f"   ✗  {n}" for n in cant))
            except Exception:
                pass
        _write_marker(marker, status)
        return False

    # --- NƏSƏ ÇATIŞIR: soruş ---
    ad_list = "\n".join(f"   •  {n}" for n, _ in pending)
    cant_txt = ("\n\nQeyd: quraşdırıcısı tapılmadığı üçün bunları qura bilmərəm:\n"
                + "\n".join(f"   ✗  {n}" for n in cant)) if cant else ""
    try:
        ok = messagebox.askyesno(
            "A-SERVICE — İlk quraşdırma",
            "Bu kompüterdə telefonların tam oxunması üçün aşağıdakı "
            "komponentlər çatışmır:\n\n"
            f"{ad_list}\n\n"
            "İndi quraşdıraq? Köhnə sürücü varsa silinib yenisi ilə əvəz olunacaq.\n"
            "Windows admin icazəsi (UAC) soruşacaq — «Bəli» deyin."
            f"{cant_txt}",
        )
    except Exception:
        ok = True
    if not ok:
        _write_marker(marker, status)   # ilk açılışda soruşduq; bir daha soruşma
        return False

    lines = ["@echo off", "chcp 65001 >nul",
             "echo A-SERVICE surucu qurasdirmasi...", "echo."]
    for name, inst in pending:
        low = inst.lower()
        lines.append(f'echo === {name} ===')
        if low.endswith(".msi"):
            # MSI: köhnə versiya varsa avtomatik yenilənir/əvəz olunur
            lines.append(f'msiexec /i "{inst}" /qn /norestart')
        elif "vc_redist" in low or "vcredist" in low:
            lines.append(f'"{inst}" /install /quiet /norestart')
        elif "samsung" in low:
            # TƏMİZ ƏVƏZ: əvvəl köhnə Samsung sürücüsünü sil, sonra yenisini qur
            # QEYD: 'if exist "..." ( ... )' bloku İŞLƏMİR, çünki %ProgramFiles(x86)%
            # içindəki ')' bloku vaxtından əvvəl bağlayır. Ona görə bloksuz 'call'.
            lines.append(r'if exist "%ProgramFiles(x86)%\SAMSUNG\USB Drivers\Uninstall.exe" call "%ProgramFiles(x86)%\SAMSUNG\USB Drivers\Uninstall.exe" /S')
            lines.append(r'if exist "%ProgramFiles%\SAMSUNG\USB Drivers\Uninstall.exe" call "%ProgramFiles%\SAMSUNG\USB Drivers\Uninstall.exe" /S')
            lines.append(f'"{inst}" /S')
        elif "itunes" in low:
            lines.append(f'"{inst}" /quiet /norestart')
        elif "appledevices" in low:
            lines.append(f'"{inst}" /quiet')
        else:
            lines.append(f'"{inst}" /S')
        lines.append("echo.")
    lines.append("exit /b 0")

    # Təsadüfi adlı, yalnız bu istifadəçiyə məxsus qovluq: admin kimi işə
    # salınan skripti başqa proses əvvəlcədən yaradıb dəyişə bilməsin
    tmp_dir = None
    try:
        tmp_dir = tempfile.mkdtemp(prefix="aservice_")
        bat = os.path.join(tmp_dir, "aservice_setup.cmd")
        with open(bat, "x", encoding="utf-8") as f:
            f.write("\r\n".join(lines))
    except Exception as e:
        log_error("ensure_dependencies_write", e)
        return False

    done = _elevate_run_wait(bat)
    shutil.rmtree(tmp_dir, ignore_errors=True)

    # Marker YALNIZ quraşdırma həqiqətən işləsə yazılsın. UAC rədd edilsə və ya
    # elevasiya alınmasa (done=False), marker yazılmır → növbəti açılışda yenə
    # soruşur (əks halda bir dəfəlik səhv quraşdırmanı həmişəlik bloklayırdı).
    if done:
        _write_marker(marker, status)
        try:
            messagebox.showinfo(
                "A-SERVICE — Quraşdırma bitdi",
                "Sürücülər quraşdırıldı.\n\nƏgər iPhone və ya Samsung hələ də "
                "tam oxunmursa, kompüteri bir dəfə yenidən başladın (restart).",
            )
        except Exception:
            pass
    return done


_INSTANCE_MUTEX = None   # proqram işlədikcə açıq qalmalıdır (bağlansa qoruma itir)


def already_running() -> bool:
    """Proqramın başqa nüsxəsi artıq işləyirmi? Windows adlı mutex ilə yoxlanır.
    İki nüsxə eyni Samsung COM portunu açmağa çalışırdı ("Access denied") və
    pəncərələr üst-üstə düşürdü — ona görə ikinci nüsxə açılmır."""
    global _INSTANCE_MUTEX
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        _INSTANCE_MUTEX = k32.CreateMutexW(None, False, "Local\\A-SERVICE-TelefonDetektoru")
        # 183 = ALREADY_EXISTS; 5 = ACCESS_DENIED: mutex admin nüsxəyə məxsusdur,
        # adi hüquqla açılan nüsxə onu aça bilmir — bu da "işləyir" deməkdir
        return ctypes.get_last_error() in (183, 5)
    except Exception:
        return False


AUTOSTART_TASK = "A-SERVICE"


def _autostart_off_marker():
    return os.path.join(_log_dir, "autostart_off")


def _autostart_lnk():
    """Köhnə versiyaların Startup qısayolu (admin EXE üçün işləmir — təmizlənir)."""
    return os.path.join(os.environ["APPDATA"], "Microsoft", "Windows",
                        "Start Menu", "Programs", "Startup", "TelefonDetektoru.lnk")


def _schtasks(*args):
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=_no_window())


def _task_exists() -> bool:
    try:
        return _schtasks("/Query", "/TN", AUTOSTART_TASK).returncode == 0
    except Exception:
        return False


def autostart_enabled() -> bool:
    return not os.path.exists(_autostart_off_marker())


def _task_create(exe: str):
    """Windows girişində UAC soruşmadan, yüksək hüquqla başlayan tapşırıq."""
    r = _schtasks("/Create", "/TN", AUTOSTART_TASK, "/TR", f'"{exe}"', "/SC", "ONLOGON",
                  "/RL", "HIGHEST", "/F")
    if r.returncode != 0:
        log_error("autostart_task_create", RuntimeError((r.stderr or r.stdout or "").strip()))


def set_autostart(on: bool):
    """İstifadəçi seçimi: açıq → marker silinir, tapşırıq yaradılır; bağlı → marker yazılır, tapşırıq silinir."""
    try:
        marker = _autostart_off_marker()
        if on:
            if os.path.exists(marker):
                os.remove(marker)
            ensure_autostart(force=True)
        else:
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            open(marker, "w").close()
            if _task_exists():
                _schtasks("/Delete", "/TN", AUTOSTART_TASK, "/F")
            if os.path.exists(_autostart_lnk()):
                os.remove(_autostart_lnk())
    except Exception as e:
        log_error("set_autostart", e)


def ensure_autostart(force: bool = False):
    """Avto-başlatma tapşırığı həmişə EXE-nin İNDİKİ yerini göstərsin (qovluq köçürülsə
    yeni yerdən bir dəfə açmaq kifayətdir). İstifadəçi avto-başlatmanı söndürübsə
    toxunmur. Proqram admin hüquqla işləyir, ona görə Startup qısayolu əvəzinə
    Task Scheduler (ONLOGON + HIGHEST) işlədilir — UAC pəncərəsi çıxmır."""
    if not getattr(sys, "frozen", False):
        return   # .py kimi işləyəndə toxunma
    if not autostart_enabled():
        return
    try:
        exe = os.path.abspath(sys.executable)
        try:
            if os.path.exists(_autostart_lnk()):
                os.remove(_autostart_lnk())   # köhnə qısayol (admin EXE-ni açmır)
        except Exception:
            pass
        if not force:
            q = _schtasks("/Query", "/TN", AUTOSTART_TASK, "/XML")
            if q.returncode == 0 and os.path.normcase(exe) in os.path.normcase(q.stdout):
                return   # artıq düzgündür
        _task_create(exe)
    except Exception as e:
        log_error("ensure_autostart", e)


def main():
    if already_running():
        # başqa nüsxə artıq açıqdır — ikincisini açma, amma səssiz də bağlanma
        # (əks halda "proqram açılmır" kimi görünürdü)
        try:
            ctypes.windll.user32.MessageBoxW(
                None, "A-SERVICE artıq işləyir — ekranın sağ yuxarı küncündədir.\n\n"
                      "Yeni versiyanı açmaq üçün əvvəlcə köhnəsini ✕ ilə bağlayın.",
                "A-SERVICE", 0x40 | 0x40000)   # MB_ICONINFORMATION | MB_TOPMOST
        except Exception:
            pass
        return
    cleanup_old_logs()
    ensure_autostart()
    root = tk.Tk()
    root.withdraw()          # sürücü yoxlaması bitənə qədər pəncərəni gizlə
    try:
        ensure_dependencies()
    except Exception as e:
        log_error("ensure_dependencies", e)
    try:
        App(root)             # overrideredirect(True) burada qoyulur
        root.deiconify()      # ANCAQ indi göstər — taskbar-da ikon yaranmasın
        root.mainloop()
        os._exit(0)           # pəncərə bağlananda prosesi dərhal bitir (alt proseslər gözləmir)
    except Exception as e:
        log_error("main", e)
        try:
            messagebox.showerror(
                "Telefon Detektoru — Xəta",
                f"Proqram işə düşərkən xəta baş verdi:\n\n{e}\n\n"
                f"Ətraflı məlumat bu fayldadır:\n{LOG_PATH}",
            )
        except Exception:
            pass


if __name__ == "__main__":
    main()
