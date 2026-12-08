#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Samsung CSC (region / satis kodu) oxuyan ve deyisen mustaqil skript.
"Telefon Detektoru" proqramindaki CSC funksiyasindan cixarilib.

NE EDIR
  - USB ile qosulmus Samsung-un modem portunu tapir
  - AT+DEVCONINFO ile model + hazirki CSC-ni oxuyur
  - isteye gore CSC-ni deyisir (AT+PRECONFG) ve telefonu yeniden basladir

QELEBE / RISK
  AT+PRECONFG ucuncu-teref alətlərin (SamFW ve b.) istifade etdiyi melum
  ardicilliqdir. Telefon yeniden baslayir; butun melumat silinmir, amma
  neticeye zemanet yoxdur. Ilk defe OZ telefonunuzda yoxlayin.
  Bazi yeni modeller (Auto Blocker acik olanlar) AT qebul etmir.

TELAB
  pip install pyserial
  + Samsung USB Driver for Mobile Phones (Windows)
  + telefonda USB debugging / MTP rejimi (adeten kifayet edir)

ISTIFADE
  python samsung_csc.py                 # portlari ve hazirki CSC-ni goster
  python samsung_csc.py --list          # yalniz portlar
  python samsung_csc.py XAA             # CSC-ni XAA-ya deyis (tesdiq isteyir)
  python samsung_csc.py --port COM5 XAA # portu ozun sec
"""

import argparse
import re
import sys
import time

try:
    import serial
    import serial.tools.list_ports as list_ports
except ImportError:
    print("Xeta: 'pyserial' tapilmadi.  Quraşdır:  pip install pyserial")
    sys.exit(1)

SAMSUNG_VID = 0x04E8
BAUD = 115200

# En cox islenen CSC kodlari (kodu -> olke/region adi)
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


def find_ports():
    """Samsung (VID 04E8) COM portlari. 'Modem' portu birinci gelir."""
    found = []
    for p in list_ports.comports():
        desc = "%s %s" % (p.description or "", p.manufacturer or "")
        if "samsung" in desc.lower() or p.vid == SAMSUNG_VID:
            found.append((0 if "modem" in desc.lower() else 1, p.device, p.pid))
    found.sort(key=lambda t: (t[0], t[1]))
    return [(dev, pid) for _, dev, pid in found]


def at_exchange(ser, cmd, wait=1.5, first_byte=2.5):
    """AT emrini yolla ve cavabi topla (OK/ERROR/e#OK# gelenе qeder)."""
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
    buf = b""
    last = start
    while time.time() - start < wait:
        chunk = ser.read(512)
        if chunk:
            buf += chunk
            last = time.time()
            if b"\r\nOK\r\n" in buf or b"\r\nERROR" in buf or buf.rstrip().endswith(b"OK") \
                    or b"#OK#" in buf:
                break
        elif not buf and time.time() - start > first_byte:
            break                      # cavab ummumiyyetle gelmir - bosuna gozlemeyik
        elif time.time() - last > 1.0:
            break                      # cavab basladi, sonra kesildi
    return buf.decode("ascii", errors="ignore")


def open_port(dev):
    ser = serial.Serial()
    ser.port = dev
    ser.baudrate = BAUD
    ser.timeout = 1
    ser.write_timeout = 2
    ser.dtr = True                     # Samsung modem cavab vermesi ucun vacibdir
    ser.rts = True
    ser.open()
    time.sleep(0.15)
    return ser


def read_info(dev):
    """Model, CSC, AP, Android - AT+DEVCONINFO ile. Tapilmasa None."""
    ser = open_port(dev)
    try:
        at_exchange(ser, b"AT\r\n", wait=0.8)
        dev_info = ""
        start = time.time()
        last_send = start
        while time.time() - start < 8:
            try:
                ser.reset_input_buffer()
                ser.write(b"AT+DEVCONINFO\r\n")
                ser.flush()
            except Exception:
                pass
            last_send = time.time()
            while time.time() - last_send < 4:
                chunk = ser.read(512)
                if not chunk:
                    break
                dev_info += chunk.decode("ascii", errors="ignore")
                if "#OK#" in dev_info:
                    break
            if dev_info or time.time() - start > 6:
                break
    finally:
        try:
            ser.close()
        except Exception:
            pass

    if not dev_info.strip():
        return None
    if "AUTOBLOCKER" in dev_info.upper():
        return {"error": "AUTOBLOCKER"}      # Auto Blocker AT-ni bloklayir

    pairs = {}
    for k, v in re.findall(r"([A-Za-z_]+)\(([^)]*)\)", dev_info):
        pairs.setdefault(k.upper(), v.strip())

    model = (re.search(r"\bMN\(([^)]+)\)", dev_info).group(1) if re.search(
        r"\bMN\(([^)]+)\)", dev_info) else (pairs.get("MODEL") or "")) or None
    csc = None
    for key in ("PRD", "OMCCODE", "SALESCODE", "CSC", "CC"):
        val = pairs.get(key, "")
        if re.fullmatch(r"[A-Za-z]{3}", val):
            csc = val.upper()
            break
    ap = None
    m = re.search(r"\bVER\(([^/)]+)", dev_info)
    if m:
        ap = m.group(1).strip().upper()
    android = pairs.get("ANDROID")
    if android and not re.match(r"\d+", android):
        android = None
    return {"model": (model or "").upper() or None, "csc": csc, "ap": ap, "android": android}


def change_csc(dev, new_csc):
    """CSC-ni deyis ve telefonu yeniden baslat.

    (melumat, ugur?, tesdiqlendi?) qaytarir.

    SamFw Tool 6.3-in ardicilligi ve gozleme muddetleri (tersine muhendislikle
    cixarilib): hazirliq emirleri 3 saniye, CSC yazma emri AT+PRECONFG=2,...
    ise 10 saniye cavab gozlemesi ile gonderilir. Yazmadan sonra cavabda
    'PRECONFG:1,<YENI_CSC>' gorunmelidir - bu, CSC-nin qebul olundugunu gosterir.
    """
    ser = open_port(dev)
    log = []
    all_resp = ""
    try:
        at_exchange(ser, b"AT\r\n", wait=0.8)
        # Auto Blocker yoxla
        dev_info = at_exchange(ser, b"AT+DEVCONINFO\r\n", wait=8.0, first_byte=3.0) or ""
        if "AUTOBLOCKER" in dev_info.upper():
            return [], False, False  # Auto Blocker aktivdir
        # SamFW / Z3X ardıcıllığı: (emr, cavab gozleme saniyesi)
        commands = [
            ("AT+KSTRINGB=0,3", 3.0), ("AT+DUMPCTRL=1,0", 3.0),
            ("AT+DEBUGLVC=0,5", 3.0), ("AT+SWATD=0", 3.0),
            ("AT+ACTIVATE=0,0,0", 3.0), ("AT+SWATD=1", 3.0),
            ("AT+DEBUGLVC=0,5", 3.0),
            ("AT+PRECONFG=2,%s" % new_csc, 10.0),   # CSC yazma - uzun gozleme
            ("AT+PRECONFG=1,0", 10.0),
        ]
        for cmd, wait in commands:
            resp = at_exchange(ser, (cmd + "\r\n").encode(), wait=wait)
            all_resp += resp
            log.append("%-28s -> %s" % (cmd, resp.strip().replace("\r\n", " | ") or "(bos)"))
        resp = at_exchange(ser, b"AT+CFUN=1,1\r\n", wait=10.0)
        all_resp += resp
        log.append("%-28s -> %s" % ("AT+CFUN=1,1", resp.strip().replace("\r\n", " | ") or "(bos)"))
        ok = any("PRECONFG" in line and "ERROR" not in line.upper() for line in log)
        # SamFw yoxlamasi: cavabda "PRECONFG:1,<YENI_CSC>" olmalidir
        verified = ("PRECONFG:1," + new_csc.upper()) in all_resp.upper()
    finally:
        try:
            ser.close()
        except Exception:
            pass
    return log, ok, verified


def main():
    ap = argparse.ArgumentParser(
        description="Samsung CSC (region) oxuyan/deyisen skript")
    ap.add_argument("csc", nargs="?", help="yeni CSC kodu (3 herf, mes: XAA)")
    ap.add_argument("--port", help="COM portu ozun sec (mes: COM5)")
    ap.add_argument("--list", action="store_true", help="yalniz portlari goster")
    ap.add_argument("-y", "--yes", action="store_true", help="tesdiq sorusunu kec")
    args = ap.parse_args()

    ports = find_ports()
    if args.list or (not ports and not args.port):
        if not ports:
            print("Samsung portu tapilmadi.")
            print("Yoxlayin: kablo, Samsung USB driver, telefonda MTP/debugging rejimi.")
            return 1
        print("Samsung portlari:")
        for dev, pid in ports:
            print("  %-8s  PID=%s" % (dev, ("%04X" % pid) if pid else "?"))
        return 0

    dev = args.port or ports[0][0]
    print("Port: %s" % dev)

    info = read_info(dev)
    if info and info.get("error") == "AUTOBLOCKER":
        print("Telefonda Auto Blocker aktivdir - AT emirleri bloklanib.")
        print("Ayarlar > Tehlukesizlik > Auto Blocker -> sondurun ve tekrar yoxlayin.")
        return 2
    if not info:
        print("Telefon AT emrine cavab vermedi (ekran bagli ola biler).")
        print("Ekrani acin, kilidi achın ve tekrar cehd edin.")
        return 2

    csc = info.get("csc")
    print("Model  : %s" % (info.get("model") or "?"))
    print("CSC    : %s%s" % (csc or "?", (" (%s)" % CSC_NAMES[csc]) if csc in CSC_NAMES else ""))
    if info.get("ap"):
        print("AP     : %s" % info["ap"])
    if info.get("android"):
        print("Android: %s" % info["android"])

    if not args.csc:
        print("\nCSC deyismek ucun:  python samsung_csc.py YENI_KOD")
        return 0

    new_csc = args.csc.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", new_csc):
        print("CSC 3 herfden ibaret olmalidir (mes: XAA, DBT, SEK).")
        return 1
    if new_csc == csc:
        print("Telefon artiq %s-dedir - deyismeye ehtiyac yoxdur." % csc)
        return 0

    print("\n%s  ->  %s%s" % (csc or "?", new_csc,
                              (" (%s)" % CSC_NAMES[new_csc]) if new_csc in CSC_NAMES else ""))
    print("DIQQET: bu YAZMA emeliyyatidir, telefon yeniden baslayacaq.")
    if not args.yes:
        try:
            if input("Davam etmek ucun 'YES' yazin: ").strip().upper() != "YES":
                print("Legv edildi.")
                return 1
        except (EOFError, KeyboardInterrupt):
            print("\nLegv edildi.")
            return 1

    print("Gonderilir...")
    log, ok, verified = change_csc(dev, new_csc)
    if not log:
        print("\nCSC deyisdirilmedi — Auto Blocker aktivdir!")
        print("Ayarlar > Tehlukesizlik > Auto Blocker -> sondurun.")
        print("Diagnostik rejim (*#0*#) daxil edib: Modem / USB Settings -> RNDIS + DM + DIAG.")
        return 2
    for line in log:
        print("  " + line)
    if verified:
        print("\nCSC -> %s tesdiqlendi (cavabda PRECONFG:1,%s gorundu)." % (new_csc, new_csc))
        print("Telefon yeniden baslayir, ~1-2 deqiqe gozleyin.")
        print("Sonra yoxlamaq ucun:  python samsung_csc.py")
        return 0
    if ok:
        print("\nCSC -> %s gonderildi, amma cavabda PRECONFG:1,%s tesdiqi gorunmedi." % (new_csc, new_csc))
        print("Telefon yeniden baslayir. Sonra 'python samsung_csc.py' ile yoxlayin.")
        return 0
    # SWATD/ACTIVATE səhv veribsə
    swatd_failed = any("SWATD" in line and "ERROR" in line.upper() for line in log)
    swatd_failed = swatd_failed or any("ACTIVATE" in line and "ERROR" in line.upper() for line in log)
    if swatd_failed:
        print("\nCSC deyisdirilmedi — SWATD/ACTIVATE səhv verdi.")
        print("Auto Blocker aktivdirsa: Ayarlar > Tehlukesizlik > Auto Blocker -> sondurun.")
        print("Diagnostik rejim (*#0*#) -> Modem / USB Settings -> RNDIS + DM + DIAG.")
        return 3
    print("\nNetice qeyri-mueyyendir: PRECONFG cavabi ugurli gorunmedi.")
    print("Telefonu yeniden basladib 'python samsung_csc.py' ile CSC-ni yoxlayin.")
    return 3


if __name__ == "__main__":
    sys.exit(main())
