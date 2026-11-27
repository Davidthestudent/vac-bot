"""OCR для постов-скриншотов (Воркшоп | Вакансии и т.п.).

Использует встроенный в macOS Apple Vision через пакет `ocrmac`
(pip install ocrmac) — офлайн, русский + английский, ~0.3–1 с на картинку.
На других ОС или без ocrmac просто возвращает пустую строку.
"""
import os
import re
import tempfile

try:
    from ocrmac import ocrmac as _ocrmac
    AVAILABLE = True
except Exception:          # не macOS / пакет не установлен
    _ocrmac = None
    AVAILABLE = False

LANGS = ["ru-RU", "en-US"]

# служебные элементы интерфейса LinkedIn на скриншоте: шапка автора, кнопки, таймстемпы
LINKEDIN_NOISE = re.compile(
    r"^(?:\.{2,}|•+|[+&°]?\s*(?:Отслеживать|Установить контакт|Follow|Connect)|Показать перевод|See translation|"
    r"Про-|смотреть|вакансию|View job|Перейти на мой сайт|#?HIRING)$"
    r"|(?:•\s*)?\b[123]-й\+?\s*(?:\+\s*Отслеживать)?$|^\d+\s*(?:ч|мин|дн|нед)\.?$|^(?:Вчера|Yesterday|\d+[hdwm])$"
    r"|^\d+\s*(?:ч|мин|дн)\.?\s*$",
    re.I,
)


def ocr_file(path: str) -> str:
    """Текст с картинки, строки в порядке сверху вниз (Vision отдаёт координаты от нижнего левого угла)."""
    if not AVAILABLE:
        return ""
    try:
        res = _ocrmac.OCR(path, language_preference=LANGS, recognition_level="accurate").recognize()
    except Exception as e:
        print(f"  ocr error: {e}")
        return ""
    lines = sorted(res, key=lambda r: (-round(r[2][1], 2), r[2][0]))
    out = []
    for l in lines:
        t = l[0].strip()
        if not t or LINKEDIN_NOISE.search(t):
            continue
        out.append(t)
    text = "\n".join(out)
    # частая ошибка распознавания ссылок LinkedIn
    return text.replace("Inkd.in", "lnkd.in")


async def ocr_message(client, msg) -> str:
    """Скачивает фото из сообщения Telegram во временный файл и распознаёт его."""
    if not AVAILABLE or not getattr(msg, "photo", None):
        return ""
    tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
    tmp.close()
    try:
        path = await client.download_media(msg, file=tmp.name)
        return ocr_file(path) if path else ""
    except Exception as e:
        print(f"  ocr download error: {e}")
        return ""
    finally:
        try:
            os.remove(tmp.name)
        except OSError:
            pass
