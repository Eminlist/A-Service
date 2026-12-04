# A-SERVICE / Telefon Detektoru — davam qeydi

Bu qeyd söhbət silinsə, qaldığımız yerdən davam etmək üçündür.
Yeni sessiyada Claude-a deyin: "akif 2\source\DAVAM_ET.md faylını oxu və davam et".

Son yeniləmə: 26.10.2026

## Proqram nədir
Windows üçün USB telefon tanıma aləti (SamFW / 3uTools kimi). Python + Tkinter,
PyInstaller ilə tək EXE-yə yığılır. Ekranın sağ yuxarı küncündə kiçik pəncərədir:
- telefon yoxdursa: kiçik "A-SERVICE" nişanı;
- telefon qoşulanda: məlumat yazısı (10 saniyə sonra nişana yığılır);
- siçan üstünə gələndə: tam pəncərə (düymələr + məlumat). Tam pəncərənin
  hündürlüyü məlumatın uzunluğuna görə dəyişir (30 sətirə qədər).

## Fayllar (source)
| Fayl | Nədir |
|---|---|
| `telefon_detektoru.py` | Bütün proqram (tək fayl) |
| `TelefonDetektoru.spec` | PyInstaller qurğusu (bazaları EXE-yə daxil edir) |
| `phone_models.json.gz` | Android model bazası (Google, ~44 000 model) |
| `apple_models.json.gz` | iPhone/iPad bazası (AppleDB: ad + çip) |
| `exe_yarat.bat` | Köhnə EXE yığma skripti (Startup qısayolu da yaradır) |
| `baza_yenile.py` | Android bazasını əl ilə yeniləmə skripti |
| `OXU_deyisikikler.txt` | Köhnə dəyişiklik qeydləri |

EXE-nin yanında olmalı olanlar (`akif 2` qovluğunda var): `platform-tools\`
(adb, fastboot), `drivers\` (Apple/Samsung/VC++ quraşdırıcıları), `OXU_MENI.txt`.

## EXE necə yığılır
```
pip install pyinstaller wmi pywin32 pyserial comtypes
python -m PyInstaller --noconfirm TelefonDetektoru.spec
```
Nəticə: `dist\TelefonDetektoru.exe`. Yığmadan əvvəl işləyən EXE-ni bağlayın
(əks halda "Access denied").

## Qaydalar (istifadəçi ilə razılaşma)
- `akif 2` qovluğunu YALNIZ istifadəçi "köçür" deyəndə yeniləyin.
- Dəyişiklikləri `C:\Users\user\Desktop\Akif\rezerv_2026-10-16` qovluğunda edin.
- Danışıq azərbaycan dilindədir.

## Əsas imkanlar (hazırda işləyir)
- **Samsung:** AT+DEVCONINFO (model, IMEI, CSC, bit, patch, operator kilidi);
  ekran kilidlidirsə əvvəl MTP ilə "oyadır". Download rejimində DVIF
  (model, region, yaddaş, yaddaş çipi, UN, DID). Download-dan reboot (Odin/Loke).
- **iPhone/iPad:** usbmux/lockdown ilə model, iOS, SN, IMEI, ECID, Find My;
  çip (CPU) AppleDB-dən. Recovery/DFU-da CPID+BDID ilə dəqiq model, reboot.
- **Android (ADB/fastboot):** model, codename, OS, Android, patch, bootloader,
  Xiaomi anti. Motorola XT kodu (daxili cədvəl + baza).
- **Generic MTP** (naməlum markalar, məs. MediaTek P17Pro): ad + çipset.
- **Universal reboot düyməsi:** iPhone recovery → Samsung download → fastboot → ADB.
- **Baza yenilə:** Android (Google) + Apple (AppleDB, ehtiyat ipsw.me) — həm
  düymə ilə, həm həftədə bir avtomatik.
- **İlk açılış:** çatışmayan sürücüləri `drivers\`-dən səssiz quraşdırır
  (bir dəfə, uğurlu olanda marker yazır).
- **Resurs:** telefon yoxkən CPU ~0.1%, RAM ~70 MB.

## Bilinən məhdudiyyətlər
- Motorola XT kodunun regional suffiksi (-3) MTP-də yoxdur.
- Samsung çipi (MTK/Qualcomm/Exynos) heç bir rejimdə birbaşa gəlmir.

## Startup
Windows Startup qısayolu `C:\BOXSLAR\TelefonDetektoru\TelefonDetektoru.exe`-ni (02.11.2026-dan; əvvəl `Desktop\akif 2`-ni açırdı, qovluq köçəndə işləmirdi).
Köhnə qeyd: `C:\Users\user\Desktop\akif 2\TelefonDetektoru.exe`-ni
açır (26.10.2026-dan; əvvəl `rezerv_2026-10-16\dist`-i açırdı).

## ADB başqa proqramlara mane olmur (10.11.2026)
- Öz ADB serverimiz **5038** portunda (`ANDROID_ADB_SERVER_PORT`), 5037-dəki
  başqa proqramların (XRY, UnlockTool...) serverinə toxunmur — versiya dalaşması yoxdur.
- "Oxu və burax": `ADBWatcher` yalnız USB siyahısı dəyişəndə adb işlədir, ~6 s
  yoxlayır, oxuyub `adb_release()` (kill-server) edir — telefon digər proqramlara boşalır.
  İcazə (Allow) gözlənəndə server 2 dəq-ə qədər açıq qalır. adb-də görünməyən, amma USB-də
  qalan telefonun bloku silinmir (başqa proqram tutub). Reboot və Samsung ADB oxuması da buraxır.
- Məhdudiyyət: qoşulu ikən USB debugging bağlansa, blok telefon çıxarılana qədər qalır.
- Fastboot dəyişməyib (istifadəçi yalnız port + buraxma istədi).

## MIDI / formatlanmış telefon (05.11.2026)
- Telefon model bildirmir (VID 18D1, ad "SM6375-QRD _SN:...", MIDI rejimi) →
  `phone_by_platform()`: marka USB istehsalçı sətrindən (WinUSB ilə birbaşa
  cihazdan, `usb_device_strings()`), çip `SOC_NAMES` cədvəlindən, SN, rejim.
  Blokda "Qeyd" sətri: dəqiq model üçün MTP/ADB lazımdır. Model MIDI-də fiziki olaraq ötürülmür.

## Avtomatik başlama — yerdən asılı deyil (02.11.2026)
- `ensure_autostart()`: EXE hər açılışda Startup qısayolunu ÖZ yerinə yönləndirir
  (ünvan fərqlidirsə köhnə .lnk silinir, təzəsi yaradılır). Qovluğu hara
  köçürsəniz, yeni yerdən BİR DƏFƏ əl ilə açın — sonra Windows açılanda oradan açılır.

## Düzəlişlər paketi 2 (26.10.2026)
- USB / Fastboot / ADB izləyiciləri: hər dövr ayrıca try — xəta thread-i öldürmür.
- Fastboot oxuma xətasında da blok "Rejim : Fastboot" ilə görünür (təkrar fırtına yox).
- ADB cavab verməyən telefon: artan fasilə (2→30 s).
- Status "Telefon: N" ekrandakı bloklardan sayılır (MTP, Recovery, EDL/BootROM daxil).
- Samsung COM portu başqa proqramdadırsa blokda "⚠ COMx başqa proqramdadır".
- 2 iPhone: birincisi çıxanda ikincisi "Apple" blokuna keçir (ikiləşmə yox).
- İkinci nüsxə açılanda "A-SERVICE artıq işləyir" mesajı çıxır.
- Versiya = yığılma vaxtı, EXE-nin içində (`build_stamp.txt`, spec yaradır).
- Cihaz siyahısı 0.5 s keşlənir; köhnə loglarda IMEI/SN maskalandı.
- `exe_yarat.bat` artıq `TelefonDetektoru.spec` ilə yığır.

## Düzəlişlər paketi (26.10.2026, "hamısını həll et")
- Tək nüsxə: proqram ikinci dəfə açılmır (mutex `Local\A-SERVICE-TelefonDetektoru`).
- VID siyahısı ilə bağlama götürüldü: cihaz siyahısı dəyişəndə (cfgmgr32, ~2 ms)
  və ən geci 10 s-dən bir yoxlanır (`poll_due`) — naməlum markalar da görünür,
  kompüterin öz COM portları "Naməlum cihaz" kimi çıxmır.
- iPhone: thread xətada ölmür; 2+ Apple cihaz ayrı blok ("Apple 2"); uğursuz
  oxumada artan fasilə (1→30 s).
- Log: 1 MB-dan sonra `.old`; AT logunda IMEI/SN maskalanır.
- Reboot düyməsi xətada bağlı qalmır; status "Telefon: N"; Baza = Android+Apple.
- Versiya çipi = EXE yığılma tarixi; sürücü skripti təsadüfi temp qovluqda.
- Yazı görünüşü uzun sətirləri sarıyır; tam pəncərə siçan altında kiçilmir.
- Huawei USB COM → "Rejim : COM"; Infinix fastboot "X6858" → "Infinix NOTE 50".

## Son dəyişikliklər (26.10.2026)
- Düymələr əvvəlki ölçüyə qaytarıldı; "Task Manager" → "Tapşırıq meneceri".
- Tam pəncərənin hündürlüyü məlumata görə avtomatik dəyişir.
- Infinix: "Infinix/Tecno/itel NOTE 50" → "Infinix NOTE 50", Kod "X6858".
- Fastboot getvar səhvi düzəldi (boş cavabda "Finished." oxunurdu → Xiaomi sanılırdı).

## Yeniliklər (04.12.2026)
- **D: düymələri:** icazə soruşmur (proqram admin hüquqla işləyir, `uac_admin`); basanda faiz görünür (5→100%),
  bitəndə aktiv düymə "✔" + rənglə seçilir; D: yalnız çıxarıla bilən/ikinci disk olarsa işləyir, sistem diski rədd edilir.
- **Avto-başlatma:** Task Scheduler (ONLOGON + HIGHEST) — UAC çıxmır; proqramda və Setup-da açıb-bağlamaq olur
  (`%APPDATA%\A-SERVICE\autostart_off` markeri).
- **Android (ADB):** batareya (faiz/sağlamlıq/dövr), canlı şarj, yaddaş, root, bootloader, Wi-Fi/BT MAC, IMEI 2, SIM,
  sensor, casus proqram (açar söz əsaslı, təxmini), patch yaşı xəbərdarlığı. iPhone (Trust ilə): IMEI 2, MAC, batareya %, aktivləşmə, SN tarixi (yalnız 2021-dən əvvəl).
- **Samsung:** KG/RMM/FRP yalnız Download rejimi (DVIF) göndərərsə; ADB açıqdırsa əlavə sətirlər.
- **Ayarlar** (`settings.json`, `portable.flag` olsa EXE yanında): səs, avto-baza, dil (AZ/RU/EN — yalnız sahə adları), Ctrl+Alt+A qısayolu.
- **Tez yoxlama** düyməsi, **"Naməlum cihazı öyrət…"** (sağ klik menyusu), COM portu tutan proqram təxmini.
- **Baza:** yeni baza 80%-dən kiçikdirsə rədd edilir, əvvəlki `.bak` saxlanır. Loglar `%LOCALAPPDATA%\A-SERVICE`-də, 30 gündən köhnə silinir.
- Test edilməyib (telefon lazımdır): ADB/iPhone/Samsung oxumaları real cihazda; D: keçidi real diskdə.
