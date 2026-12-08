"""UI language tables for A-SERVICE (AZ is the source language; RU and EN are translated).

Only the program's own words are translated (buttons, menus, field names, status and
dialog texts). Values the program finds (model names, IMEI, codes) are never touched.
"""
import re

LANGS = ("az", "ru", "en")
LANG_NAMES = {"az": "AZ", "ru": "RU", "en": "EN"}
_cur = {"lang": "az"}


def set_lang(lang):
    _cur["lang"] = lang if lang in LANGS else "az"


def get_lang():
    return _cur["lang"]


def next_lang(lang):
    return LANGS[(LANGS.index(lang) + 1) % len(LANGS)] if lang in LANGS else "az"


# ---- Field names of the phone block: (az, ru, en) ----
_LABEL_ROWS = (
    ("Model", "Модель", "Model"),
    ("Kod", "Код", "Code"),
    ("Codename", "Кодовое имя", "Codename"),
    ("Android version", "Версия Android", "Android version"),
    ("OneUI version", "Версия OneUI", "OneUI version"),
    ("Patch", "Патч", "Patch"),
    ("Security patch level", "Уровень патча безопасности", "Security patch level"),
    ("Build", "Сборка", "Build"),
    ("Serial number", "Серийный номер", "Serial number"),
    ("AP version", "Версия AP", "AP version"),
    ("BL version", "Версия BL", "BL version"),
    ("CP version", "Версия CP", "CP version"),
    ("CSC version", "Версия CSC", "CSC version"),
    ("Batareya", "Батарея", "Battery"),
    ("Şarj", "Зарядка", "Charge"),
    ("İşləyir", "Время работы", "Uptime"),
    ("USB sürəti", "Скорость USB", "USB speed"),
    ("USB ipucu", "Подсказка USB", "USB hint"),
    ("Touch Panel", "Тачпанель", "Touch panel"),
    ("Verified boot", "Проверенная загрузка", "Verified boot"),
    ("Yaddaş", "Память", "Storage"),
    ("Region/Model №", "Регион/Модель №", "Region/Model no."),
    ("Aktivləşmə", "Активация", "Activation"),
    ("Aktivleşmə", "Активация", "Activation"),
    ("Ən son iOS", "Последняя iOS", "Latest iOS"),
    ("Sensor", "Датчики", "Sensors"),
    ("Casus proqram", "Шпионские приложения", "Spyware check"),
    ("Bootloader", "Загрузчик", "Bootloader"),
    ("Bit", "Бит", "Bit"),
    ("Bəyan", "Декларация", "Declaration"),
    ("Qeydiyyat", "Регистрация", "Registration"),
    ("Qeyd", "Примечание", "Note"),
    ("Marka", "Марка", "Brand"),
    ("Çipset", "Чипсет", "Chipset"),
    ("Ətraflı", "Подробнее", "Details"),
    ("Baseband", "Baseband", "Baseband"),
)
LABELS = {"ru": {r[0]: r[1] for r in _LABEL_ROWS}, "en": {r[0]: r[2] for r in _LABEL_ROWS}}
_REV = {}
for _lg in ("ru", "en"):
    for _az, _tr in LABELS[_lg].items():
        _REV.setdefault(_tr, _az)


def az_label(label):
    """Label in any language -> its Azerbaijani key."""
    return _REV.get(label, label)


# ---- Interface texts: (az, ru, en) ----
_UI_ROWS = (
    # window titles
    ("Telefon Detektoru", "Детектор телефонов", "Phone Detector"),
    ("Ayarlar", "Настройки", "Settings"),
    ("İMEI yoxlama", "Проверка IMEI", "IMEI check"),
    ("IMEI yoxlama", "Проверка IMEI", "IMEI check"),
    ("Yenidən başlat", "Перезагрузка", "Restart"),
    ("CSC dəyiş", "Смена CSC", "Change CSC"),
    ("İMEI yoxlama linki", "Ссылка проверки IMEI", "IMEI check link"),
    ("Tarixçəni sil", "Очистить историю", "Clear history"),
    # main window
    ("Telefon qoşulmasını gözləyirəm...", "Ожидаю подключения телефона...", "Waiting for a phone to connect..."),
    ("Başladılır...", "Запуск...", "Starting..."),
    ("Qurğu meneceri", "Диспетчер устройств", "Device Manager"),
    ("Tapşırıq meneceri", "Диспетчер задач", "Task Manager"),
    ("Baza yenilə", "Обновить базу", "Update database"),
    ("Qeydiyyat", "Регистрация", "Registration"),
    ("İMEI", "IMEI", "IMEI"),
    ("Yenilə", "Обновить", "Refresh"),
    ("D: yalnız oxu", "D: только чтение", "D: read-only"),
    ("D: yaz + oxu", "D: запись + чтение", "D: read + write"),
    ("Kopyala", "Копировать", "Copy"),
    ("Hamısını kopyala", "Копировать всё", "Copy all"),
    ("Yalnız IMEI-ləri kopyala", "Копировать только IMEI", "Copy IMEIs only"),
    ("Naməlum cihazı öyrət…", "Обучить неизвестное устройство…", "Teach unknown device…"),
    ("Sabitliyi götür", "Открепить", "Unpin"),
    ("Sabit saxla", "Закрепить", "Pin"),
    ("Bağla", "Закрыть", "Close"),
    ("Ətraflı", "Подробнее", "Details"),
    # settings
    ("Avto-başlat", "Автозапуск", "Autostart"),
    ("Səs", "Звук", "Sound"),
    ("Avto-baza yeniləmə", "Автообновление базы", "Auto DB update"),
    ("Bəyan", "Декларация", "Declaration"),
    ("Kiçik pəncərə", "Мини-окно", "Mini window"),
    ("Sessiya aktiv", "Сессия активна", "Keep session"),
    ("Nişan rejimi", "Режим значка", "Badge mode"),
    ("Hover (avto-aç)", "Наведение (автооткрытие)", "Hover (auto-open)"),
    ("AÇIQ", "ВКЛ", "ON"),
    ("BAĞLI", "ВЫКЛ", "OFF"),
    ("Sessiya yoxlama aralığı:", "Интервал проверки сессии:", "Session check interval:"),
    ("Sessiya analizi", "Анализ сессии", "Session analysis"),
    ("İMEI linki", "Ссылка IMEI", "IMEI link"),
    ("Tema:", "Тема:", "Theme:"),
    ("Tünd", "Тёмная", "Dark"),
    ("Açıq", "Светлая", "Light"),
    ("Rəng:", "Цвет:", "Color:"),
    ("Tarixçə", "История", "History"),
    ("Tarixçə silindi", "История удалена", "History cleared"),
    ("Bütün tarixçə həmişəlik silinsin? Bunu geri qaytarmaq olmaz.",
     "Удалить всю историю навсегда? Это нельзя отменить.",
     "Delete all history permanently? This cannot be undone."),
    ("Əvvəl my.gov.az-a giriş edin", "Сначала войдите в my.gov.az", "Sign in to my.gov.az first"),
    ("Analiz başladı (bir neçə dəqiqədən ~1 saata qədər çəkə bilər)",
     "Анализ запущен (может занять от нескольких минут до ~1 часа)",
     "Analysis started (may take from a few minutes up to ~1 hour)"),
    # IMEI window
    ("IMEI — yalnız rəqəm, hər sahəyə TAM 15 rəqəm",
     "IMEI — только цифры, ровно 15 цифр в каждом поле",
     "IMEI — digits only, exactly 15 digits per field"),
    ("Sahə sayı:", "Кол-во полей:", "Fields:"),
    ("Yoxlama:", "Проверка:", "Check:"),
    ("Hər ikisi", "Обе", "Both"),
    ("Yoxla", "Проверить", "Check"),
    ("Dayandır", "Остановить", "Stop"),
    ("Kopyala ▾", "Копировать ▾", "Copy ▾"),
    ("IMEI + info", "IMEI + инфо", "IMEI + info"),
    ("Hazır", "Готово", "Ready"),
    ("Artıq gedir…", "Уже идёт…", "Already running…"),
    ("IMEI yazılmayıb", "IMEI не введён", "No IMEI entered"),
    ("Ləğv edildi", "Отменено", "Cancelled"),
    ("keşdən", "из кэша", "cached"),
    ("növbədə", "в очереди", "queued"),
    ("Hamısı keşdədir", "Всё уже в кэше", "All results are cached"),
    ("dayandırıldı", "остановлено", "stopped"),
    ("yoxlanmadı", "не проверено", "not checked"),
    ("Dayandırılır…", "Останавливаю…", "Stopping…"),
    ("Kopyalandı", "Скопировано", "Copied"),
    ("«Yoxla» hazırdır", "«Проверить» готово", "«Check» is ready"),
    ("IMEI tapılmadı", "IMEI не найден", "IMEI not found"),
    ("IMEI tapılmadı — telefon oxunmayıb", "IMEI не найден — телефон не прочитан", "IMEI not found — phone not read"),
    ("İMEI yoxlaması artıq gedir…", "Проверка IMEI уже идёт…", "IMEI check is already running…"),
    ("İMEI yoxlaması bitdi", "Проверка IMEI завершена", "IMEI check finished"),
    ("sayt cavab vermədi (bəyan tapılmadı)", "сайт не ответил (декларация не найдена)",
     "site did not respond (declaration not found)"),
    ("gömrük saytı açılmadı", "сайт таможни не открылся", "customs site did not open"),
    ("my.gov.az girişi — açılan Chrome-da giriş edin (2 dəq)",
     "Вход в my.gov.az — войдите в открывшемся Chrome (2 мин)",
     "my.gov.az sign-in — sign in in the Chrome window that opens (2 min)"),
    ("my.gov.az girişi edilmədi (pəncərə bağlandı və ya vaxt bitdi)",
     "Вход в my.gov.az не выполнен (окно закрыто или время истекло)",
     "my.gov.az sign-in not completed (window closed or timed out)"),
    ("my.gov.az girişi tələb olunur — «Qeydiyyat» düyməsi ilə bir dəfə giriş edin",
     "Требуется вход в my.gov.az — войдите один раз кнопкой «Регистрация»",
     "my.gov.az sign-in required — sign in once with the «Registration» button"),
    ("Dil:", "Язык:", "Language:"),
    ("İnfo tema:", "Тема инфо:", "Info theme:"),
    ("İnfo rəng:", "Цвет инфо:", "Info color:"),
    ("Avto", "Авто", "Auto"),
    ("İnfo fon:", "Фон инфо:", "Info background:"),
    ("Fonlu", "С фоном", "With background"),
    ("Fonsuz", "Без фона", "No background"),
    ("Olunub", "Подана", "Declared"),
    ("Olunmayıb", "Не подана", "Not declared"),
    ("Analiz dayandırıldı", "Анализ остановлен", "Analysis stopped"),
    ("Vəziyyət aydın deyil — sonra yenidən yoxlayın", "Ситуация неясна — проверьте позже",
     "The result is unclear — try again later"),
    ("Chrome tapılmadı", "Chrome не найден", "Chrome not found"),
    ("Chrome açıldı — giriş edin (parolu saxlaya bilərsiniz)",
     "Chrome открыт — войдите (пароль можно сохранить)",
     "Chrome opened — sign in (you may save the password)"),
    ("Bəyan yoxlanır…", "Проверка декларации…", "Checking declaration…"),
    ("Captcha çıxdı — açılan Chrome pəncərəsində həll edin",
     "Появилась капча — решите её в открывшемся окне Chrome",
     "Captcha appeared — solve it in the Chrome window that opened"),
    # IMEI link dialog
    ("Dəyişmək üçün suala cavab verin:", "Ответьте на вопрос, чтобы изменить:", "Answer the question to change it:"),
    ("Link yalnız https:// ilə başlamalıdır.", "Ссылка должна начинаться с https://",
     "The link must start with https://"),
    ("Cavab düz deyil.", "Неверный ответ.", "Wrong answer."),
    ("Saxla", "Сохранить", "Save"),
    ("Standarta qaytar", "Вернуть стандартную", "Restore default"),
    ("Ouagadougou (Vaqaduqu) hansı ölkənin paytaxtıdır?",
     "Столицей какой страны является Уагадугу?", "Ouagadougou is the capital of which country?"),
    ("Gitega (Giteqa) hansı ölkənin paytaxtıdır?",
     "Гитега — столица какой страны?", "Gitega is the capital of which country?"),
    ("Burundinin paytaxtı hansı şəhərdir?",
     "Какой город является столицей Бурунди?", "Which city is the capital of Burundi?"),
    ("Tegucigalpa (Tequsiqalpa) hansı ölkənin paytaxtıdır?",
     "Столицей какой страны является Тегусигальпа?", "Tegucigalpa is the capital of which country?"),
    ("Mbabane hansı ölkənin paytaxtıdır?",
     "Мбабане — столица какой страны?", "Mbabane is the capital of which country?"),
    # reboot / CSC dialogs
    ("Hansı rejimə salınsın?", "В какой режим перевести?", "Which mode to enter?"),
    ("Normal (yenidən başlat)", "Обычный (перезагрузка)", "Normal (restart)"),
    ("Download rejimi (Samsung / Odin)", "Режим Download (Samsung / Odin)", "Download mode (Samsung / Odin)"),
    ("Fastboot (Bootloader) rejimi", "Режим Fastboot (Bootloader)", "Fastboot (Bootloader) mode"),
    ("Recovery rejimi (Android / iPhone)", "Режим Recovery (Android / iPhone)", "Recovery mode (Android / iPhone)"),
    ("Söndür (power off)", "Выключить (power off)", "Power off"),
    ("Ləğv et", "Отмена", "Cancel"),
    ("Yeni CSC (3 hərf, məs: XAA):", "Новый CSC (3 буквы, напр.: XAA):", "New CSC (3 letters, e.g. XAA):"),
    ("DİQQƏT: telefon yenidən başlayacaq. Sınanmamış əməliyyatdır.",
     "ВНИМАНИЕ: телефон перезагрузится. Операция не проверена.",
     "WARNING: the phone will restart. This operation is untested."),
    ("Göndər", "Отправить", "Send"),
    ("model bilinmir", "модель неизвестна", "model unknown"),
    ("telefon (ADB)", "телефон (ADB)", "phone (ADB)"),
    ("ümumi siyahı", "общий список", "general list"),
    ("telefon dəstəkləyir", "поддерживается телефоном", "supported by the phone"),
    # status messages
    ("CSC dəyişdirilir...", "Смена CSC...", "Changing CSC..."),
    ("CSC dəyişdirilmədi", "CSC не изменён", "CSC not changed"),
    ("Reboot alınmadı", "Перезагрузка не выполнена", "Reboot failed"),
    ("Rejimə salınır...", "Переключение режима...", "Switching mode..."),
    ("Reboot edilir...", "Перезагрузка...", "Rebooting..."),
    ("Yenilənir...", "Обновление...", "Updating..."),
    ("Baza yüklənir...", "Загрузка базы...", "Loading database..."),
    ("Yenidən yoxlanılır...", "Повторная проверка...", "Re-checking..."),
    ("Baza yenilənmədi (internet?)", "База не обновлена (интернет?)", "Database not updated (internet?)"),
    ("Reboot üçün cihaz tapılmadı (Recovery/Fastboot/Download/ADB)",
     "Не найдено устройство для перезагрузки (Recovery/Fastboot/Download/ADB)",
     "No device found to reboot (Recovery/Fastboot/Download/ADB)"),
    ("Telefon yenidən başlayır (ADB)…", "Телефон перезагружается (ADB)…", "Phone is restarting (ADB)…"),
    ("Telefon yenidən başlayır…", "Телефон перезагружается…", "Phone is restarting…"),
    ("Reboot rədd edildi (PACM) — telefonu əllə yenidən başladın",
     "Перезагрузка отклонена (PACM) — перезапустите телефон вручную",
     "Reboot refused (PACM) — restart the phone manually"),
    ("fastboot.exe tapılmadı", "fastboot.exe не найден", "fastboot.exe not found"),
    ("Fastboot: xəta", "Fastboot: ошибка", "Fastboot: error"),
    ("USB: xəta", "USB: ошибка", "USB: error"),
    ("Baza: daxili", "База: встроенная", "DB: built-in"),
    # first-run installer boxes (line by line)
    ("A-SERVICE — Hazırdır", "A-SERVICE — Готово", "A-SERVICE — Ready"),
    ("A-SERVICE — İlk quraşdırma", "A-SERVICE — Первая установка", "A-SERVICE — First-time setup"),
    ("A-SERVICE — Quraşdırma bitdi", "A-SERVICE — Установка завершена", "A-SERVICE — Setup finished"),
    ("Telefon Detektoru — Xəta", "Детектор телефонов — Ошибка", "Phone Detector — Error"),
    ("Bu kompüterdə lazımi komponentlər quraşdırılıb:",
     "На этом компьютере установлены необходимые компоненты:",
     "The required components are installed on this computer:"),
    ("Proqram işləməyə hazırdır.", "Программа готова к работе.", "The program is ready."),
    ("Qurula bilmədi (quraşdırıcı tapılmadı):", "Не удалось установить (установщик не найден):",
     "Could not be installed (installer not found):"),
    ("Qeyd: quraşdırıcısı tapılmadığı üçün bunları qura bilmərəm:",
     "Примечание: не найден установщик, поэтому эти компоненты я установить не смогу:",
     "Note: no installer was found, so I cannot install these:"),
    ("Bu kompüterdə telefonların tam oxunması üçün aşağıdakı komponentlər çatışmır:",
     "Для полного чтения телефонов на этом компьютере не хватает следующих компонентов:",
     "The following components are missing for full phone reading on this computer:"),
    ("İndi quraşdıraq? Köhnə sürücü varsa silinib yenisi ilə əvəz olunacaq.",
     "Установить сейчас? Старый драйвер, если он есть, будет удалён и заменён новым.",
     "Install now? An old driver, if any, will be removed and replaced with the new one."),
    ("Windows admin icazəsi (UAC) soruşacaq — «Bəli» deyin.",
     "Windows запросит права администратора (UAC) — нажмите «Да».",
     "Windows will ask for administrator permission (UAC) — click “Yes”."),
    ("Sürücülər quraşdırıldı.", "Драйверы установлены.", "Drivers installed."),
    ("Əgər iPhone və ya Samsung hələ də tam oxunmursa, kompüteri bir dəfə yenidən başladın (restart).",
     "Если iPhone или Samsung всё ещё читается не полностью, перезагрузите компьютер один раз.",
     "If an iPhone or Samsung is still not read fully, restart the computer once."),
    ("Proqram işə düşərkən xəta baş verdi:", "Ошибка при запуске программы:", "An error occurred while starting:"),
    ("Ətraflı məlumat bu fayldadır:", "Подробности в этом файле:", "Details are in this file:"),
    ("Öyrədiləcək naməlum cihaz yoxdur.", "Нет неизвестных устройств для обучения.",
     "There is no unknown device to teach."),
    ("D: uyğun disk deyil (CD/şəbəkə/yoxdur).", "D: неподходящий диск (CD/сеть/отсутствует).",
     "D: is not a suitable drive (CD/network/missing)."),
    ("D: sistem diskidir, toxunulmur.", "D: — системный диск, не затрагивается.",
     "D: is the system drive and is left untouched."),
)
_UI = {"ru": {r[0]: r[1] for r in _UI_ROWS}, "en": {r[0]: r[2] for r in _UI_ROWS}}
# label names are also valid UI texts (buttons / headers)
for _lg in ("ru", "en"):
    for _az, _tr in LABELS[_lg].items():
        _UI[_lg].setdefault(_az, _tr)

# ---- Templates with {} placeholders: (az, ru, en) ----
_PAT_ROWS = (
    ("Telefon: {}", "Телефон: {}", "Phone: {}"),
    ("Baza: {}", "База: {}", "DB: {}"),
    ("Fastboot: {} cihaz", "Fastboot: {} устр.", "Fastboot: {} device(s)"),
    ("{}: AÇIQ", "{}: ВКЛ", "{}: ON"),
    ("{}: BAĞLI", "{}: ВЫКЛ", "{}: OFF"),
    ("{} s", "{} с", "{} s"),
    ("✔ {}", "✔ {}", "✔ {}"),
    ("{} — alınmadı ⚠", "{} — не удалось ⚠", "{} — failed ⚠"),
    ("Cəmi: {} · bu gün: {} · tapıldı: {}{}", "Всего: {} · сегодня: {} · найдено: {}{}",
     "Total: {} · today: {} · found: {}{}"),
    ("Tarixçə silinmədi: {}", "История не удалена: {}", "History not cleared: {}"),
    ("Öyrədildi: {}", "Обучено: {}", "Taught: {}"),
    ("IMEI kopyalandı: {}", "IMEI скопирован: {}", "IMEI copied: {}"),
    ("15 rəqəm deyil: {}", "Не 15 цифр: {}", "Not 15 digits: {}"),
    ("Təkrar IMEI: {}", "Повторяющийся IMEI: {}", "Duplicate IMEI: {}"),
    ("{} IMEI yoxlanılsın?\n{} sahə boş qalır.", "Проверить {} IMEI?\nПустых полей: {}.",
     "Check {} IMEI?\n{} fields stay empty."),
    ("{} IMEI yerbəyer edildi ({} sahə)", "IMEI размещено: {} (полей: {})", "{} IMEI placed ({} fields)"),
    ("sahə sayı {}→{}", "кол-во полей {}→{}", "fields {}→{}"),
    ("{} artıq IMEI yazılmadı (maks 10)", "Лишних IMEI не добавлено: {} (макс. 10)",
     "{} extra IMEI not added (max 10)"),
    ("{} IMEI keçərli deyil (15 rəqəm deyil) — atlandı", "Недействительных IMEI: {} (не 15 цифр) — пропущены",
     "{} IMEI invalid (not 15 digits) — skipped"),
    ("təkrar IMEI atlandı ({})", "повторяющийся IMEI пропущен ({})", "duplicate IMEI skipped ({})"),
    ("Xəta: {}", "Ошибка: {}", "Error: {}"),
    ("Bitdi ({}/{})", "Готово ({}/{})", "Done ({}/{})"),
    ("Kopyalanmadı: {}", "Не скопировано: {}", "Not copied: {}"),
    ("Yoxlama alınmadı: {}", "Проверка не удалась: {}", "Check failed: {}"),
    ("Bəyan yoxlanır ({}/{})…", "Проверка декларации ({}/{})…", "Checking declaration ({}/{})…"),
    ("Qeydiyyat yoxlanır ({}/{})…", "Проверка регистрации ({}/{})…", "Checking registration ({}/{})…"),
    ("Giriş olundu — parolu saxlayın ({} san), sonra yoxlama davam edir",
     "Вход выполнен — сохраните пароль ({} с), затем проверка продолжится",
     "Signed in — save the password ({} s), then the check continues"),
    ("{} — mənbə: {}", "{} — источник: {}", "{} — source: {}"),
    ("Baza yeniləndi ✓ ({})", "База обновлена ✓ ({})", "Database updated ✓ ({})"),
    ("Reboot edildi ✓  ({})", "Перезагружено ✓  ({})", "Rebooted ✓  ({})"),
    ("CSC göndərilmədi — port xətası: {}", "CSC не отправлен — ошибка порта: {}", "CSC not sent — port error: {}"),
    ("CSC {} modemə yazıldı (+PRECONFG:1,{}), amma telefon reboot əmrini rədd etdi (PACM bloku) — "
     "qüvvəyə minməyib. Telefonu əllə söndürüb yandırın, sonra CSC-ni yoxlayın.",
     "CSC {} записан в модем (+PRECONFG:1,{}), но телефон отклонил команду перезагрузки (блок PACM) — "
     "изменение не вступило в силу. Выключите и включите телефон вручную, затем проверьте CSC.",
     "CSC {} was written to the modem (+PRECONFG:1,{}), but the phone refused the reboot command "
     "(PACM block) — not in effect. Power the phone off and on manually, then check the CSC."),
    ("CSC : {} → {} (modem təsdiqi: {})", "CSC : {} → {} (подтверждение модема: {})",
     "CSC : {} → {} (modem confirmation: {})"),
    ("CSC : {} → {} (gözlənilən {})", "CSC : {} → {} (ожидалось {})", "CSC : {} → {} (expected {})"),
    ("Naməlum cihaz — COM{} portu{}  (Fayl adı: {})", "Неизвестное устройство — порт COM{}{}  (Имя файла: {})",
     "Unknown device — port COM{}{}  (File name: {})"),
    ("{} dəq", "{} мин", "{} min"),
    ("Analiz: {} dəq boş qalma, {} san qalıb", "Анализ: простой {} мин, осталось {} с",
     "Analysis: {} min idle, {} s left"),
    ("Sessiya {} – {} dəq boş qalanda bağlanır. Toxunma aralığı avtomatik {} san",
     "Сессия {} – закрывается при простое {} мин. Интервал касания автоматически {} с",
     "Session {} – closes after {} min idle. Touch interval is set automatically to {} s"),
    ("Sessiya {} dəq boş qalmağa dözdü. Mütləq vaxt limiti bu üsulla görünmür",
     "Сессия выдержала простой {} мин. Абсолютный лимит времени этим способом не виден",
     "The session survived {} min idle. An absolute time limit is not visible with this method"),
    ("Analiz xətası: {}", "Ошибка анализа: {}", "Analysis error: {}"),
    ("{} — {}", "{} — {}", "{} — {}"),      # generic: translate both sides separately
)
_PATS = {"ru": [], "en": []}


def _compile(tpl):
    return re.compile("(.*?)".join(re.escape(p) for p in tpl.split("{}")), re.S)


for _az, _ru, _en in _PAT_ROWS:
    _rx = _compile(_az)
    _PATS["ru"].append((_rx, _ru))
    _PATS["en"].append((_rx, _en))


def _fill(tpl, groups):
    out = tpl
    for g in groups:
        out = out.replace("{}", g, 1)
    return out


def L(s, lang=None):
    """Translate an interface text (exact text, template or a multi-part text)."""
    lang = lang or _cur["lang"]
    if lang == "az" or not isinstance(s, str) or not s.strip():
        return s
    tbl = _UI[lang]
    if s in tbl:
        return tbl[s]
    core = s.strip()
    lead, trail = s[:len(s) - len(s.lstrip())], s[len(s.rstrip()):]
    if core in tbl:
        return lead + tbl[core] + trail
    for rx, tpl in _PATS[lang]:
        m = rx.fullmatch(core)
        if m:
            return lead + _fill(tpl, [L(g, lang) for g in m.groups()]) + trail
    for sep in ("\n", "; ", " · "):
        if sep in core:
            parts = core.split(sep)
            new = [L(p, lang) for p in parts]
            if new != parts:
                return lead + sep.join(new) + trail
    return s


def localize_line(line, lang=None):
    """One line of a phone block: translate the field name, keep the found value."""
    lang = lang or _cur["lang"]
    if lang == "az" or not line:
        return line
    body = line.lstrip(" ")
    ind = line[:len(line) - len(body)]
    if " : " in body:
        lab, val = body.split(" : ", 1)
        az = az_label(lab.strip())
        return ind + LABELS[lang].get(az, az) + " : " + val
    m = re.fullmatch(r"(.+?) ([▾▴])", body)
    if m:
        return ind + L(m.group(1), lang) + " " + m.group(2)
    return ind + L(body, lang)


def localize_block(text, lang=None):
    lang = lang or _cur["lang"]
    if lang == "az" or not text:
        return text
    return "\n".join(localize_line(l, lang) for l in text.split("\n"))


def _tr_widget_text(w, cur_getter, setter):
    """Remember the AZ source text of a widget; translate it to the current language."""
    if getattr(w, "_i18n_skip", False):
        return
    cur = cur_getter()
    if not isinstance(cur, str) or not cur.strip():
        return
    if cur != getattr(w, "_i18n_last", None):
        w._i18n_src = cur          # the program set a new (AZ) text
    src = getattr(w, "_i18n_src", cur)
    new = L(src)
    if new != cur:
        setter(new)
    w._i18n_last = new


def localize_tree(widget):
    """Translate texts of all labels, buttons, menus and window titles under `widget`."""
    try:
        cls = widget.winfo_class()
    except Exception:
        return
    try:
        if cls in ("Label", "Button"):
            try:
                var = str(widget.cget("textvariable"))
            except Exception:
                var = ""
            if var:
                _tr_widget_text(widget, lambda: widget.getvar(var), lambda t: widget.setvar(var, t))
            else:
                _tr_widget_text(widget, lambda: widget.cget("text"), lambda t: widget.configure(text=t))
        elif cls == "Menu":
            last = widget.index("end")
            for i in range(0, (last + 1) if last is not None else 0):
                try:
                    if widget.type(i) not in ("command", "cascade", "checkbutton", "radiobutton"):
                        continue
                    cur = widget.entrycget(i, "label")
                except Exception:
                    continue
                store = widget.__dict__.setdefault("_i18n_menu", {})
                src, lst = store.get(i, (cur, None))
                if cur != lst:
                    src = cur
                new = L(src)
                if new != cur:
                    widget.entryconfigure(i, label=new)
                store[i] = (src, new)
        elif cls in ("Tk", "Toplevel"):
            _tr_widget_text(widget, widget.title, widget.title)
    except Exception:
        pass
    try:
        for child in widget.winfo_children():
            localize_tree(child)
    except Exception:
        pass


def patch_messagebox(mb):
    """Translate title and message of standard message boxes."""
    for name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel", "askquestion"):
        orig = getattr(mb, name, None)
        if orig is None or getattr(orig, "_i18n", False):
            continue

        def wrap(title=None, message=None, _o=orig, **kw):
            return _o(L(title), L(message), **kw)
        wrap._i18n = True
        setattr(mb, name, wrap)
