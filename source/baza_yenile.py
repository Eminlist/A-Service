"""Android (Google) və Apple (AppleDB) model bazalarını əl ilə yeniləyir.

İstifadə:  python baza_yenile.py
"""
import sys

import telefon_detektoru as td


def main() -> int:
    ok = True
    for name, fn in (("Android", td.update_model_db), ("Apple", td.update_apple_db)):
        try:
            fn(force=True)
            print(f"{name}: yeniləndi")
        except Exception as e:  # internet yoxdur / mənbə cavab vermir — köhnə baza qalır
            ok = False
            print(f"{name}: yenilənmədi ({e})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
