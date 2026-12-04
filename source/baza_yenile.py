"""
Telefon modelləri bazasını DƏRHAL yeniləyir (phone_models.json.gz).

Adətən buna ehtiyac yoxdur: proqram bazanı həftədə bir dəfə özü yeniləyir.
Bu skript yalnız dərhal yeniləmək lazım olanda, ya da EXE-ni yenidən yığmazdan
əvvəl daxili bazanı təzələmək üçündür (sonra exe_yarat.bat).

Mənbə: Google-un rəsmi "Google Play supported devices" siyahısı.

İŞLƏTMƏ:
    python baza_yenile.py
"""

import sys

import telefon_detektoru as td

# Konsol kodlaşması Azərbaycan hərflərini dəstəkləməyə bilər (cp1251 və s.) —
# çap zamanı çökməsin deyə stdout-u UTF-8-ə keçiririk.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main():
    print("Yüklənir:", td.MODEL_DB_URL)
    td.update_model_db(force=True)
    print(f"Hazırdır: {len(td._model_db())} model -> {td._user_db_path()}")


if __name__ == "__main__":
    main()
