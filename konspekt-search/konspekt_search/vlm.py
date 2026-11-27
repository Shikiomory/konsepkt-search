import base64
import json
import sqlite3
import threading
import time

import httpx

from konspekt_search import settings
from konspekt_search.db import (
    PageRecord,
    get_page,
    get_previous_indexed_page,
    update_card,
)
from konspekt_search.images import prepare_vlm_copy

vlm_lock = threading.Lock()
RETRY_CODES = {429, 502, 503, 504}


class VlmIndexingError(Exception):
    def __init__(self, message: str, kind: str = "unknown", status_code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code


PROMPT_TEMPLATE = """Ты распознаёшь страницу рукописного учебного конспекта для полнотекстового поиска.
{context_block}Прочитай ВСЮ страницу строго сверху вниз (включая светлый почерк) и верни ТОЛЬКО валидный JSON-объект без пояснений и без markdown-разметки.

ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА ЧТЕНИЯ РУКОПИСИ:
- Все сокращения переводи в полноценные русские слова во всех полях: «д-во» / «док-во» → «доказательство», «опр.» / «опред.» / «оп-е» → «определение», «т-ма» / «теор.» → «теорема», «сл-е» → «следствие», «зам.» → «замечание», «св-во» → «свойство», «ф-я» / «ф-ла» → «функция» / «формула», «мн-во» → «множество», «ур-е» → «уравнение», «окр-ть» → «окрестность», «веществ.» → «вещественная», «компл.» → «комплексная», «однозн.» → «однозначная», «многозначн.» → «многозначная».
- Распознавай тип конструкции ПО СМЫСЛУ независимо от стиля оформления тетради, даже если автор не поставил маркер или слово «Определение», «Доказательство» или «Пример» (например: фраза «...называется ... в области, если...» — это определение; «Покажем, что...» или цепочка выкладок — это доказательство или вывод формулы; разбор конкретной функции или числа — это пример решения).
- Различай даты и номера: запись вида ДД.ММ.ГГ или ДД.ММ.ГГГГ (например, 14.09.26 рядом с «лекция» или сбоку) — это ДАТА занятия, а не номер задачи, теоремы или параграфа. Никогда не превращай дату в номер задачи.
- Если в самом верху листа есть 1–2 строки дописывания формул с предыдущей страницы, а ниже начинается новое определение или теорема — не выноси эти обрывки формул сверху в теги и заголовки текущей страницы.
- Если фото нечитаемое, размытое или на нём нет конспекта — верни пустые строки и пустые списки.

Заполняй поля строго в этом порядке:

1. headings — массив строк со смысловыми заголовками и самостоятельными структурными блоками листа: датами/номерами лекций, параграфов, а также определениями (включая неявные, без слова «определение»), теоремами, леммами, свойствами, замечаниями, примерами и задачами. Оформляй блоки по единому шаблону «Тип [номер, если есть]: краткая суть в 2–4 слова» (примеры: ["Лекция 14.09.26", "Определение 4: собственный вектор", "Определение: непрерывность в области", "Теорема 2: критерий диагонализируемости", "Замечание: единственность разложения", "Пример: непрерывность степенной функции"]). Не разбивай промежуточные шаги одного доказательства или вычисления на отдельные заголовки и не выдумывай то, чего нет на листе. Если на странице нет ни одного самостоятельного блока (например, сплошное продолжение доказательства с прошлого листа) — верни [].

2. description — строка со связным пересказом содержания всей страницы сверху вниз (3–5 предложений): какие определения вводятся, какие случаи или свойства разбираются, как идёт доказательство или вывод формул, что изображено на графиках/схемах и какие примеры или задачи решены (даже если они не подписаны словами «Пример» или «Задача»).

3. terms — массив из 6–12 поисковых тегов с ЭТОГО листа (обязательно объедини все категории ниже):
   - метки конструкций, присутствующие на листе по подписи или ПО СМЫСЛУ (из списка: "определение", "теорема", "доказательство", "замечание", "вывод формулы", "график", "схема", "таблица", "пример решения", "задача");
   - нумерованные элементы с листа в нижнем регистре, если они есть (например: "определение 4", "теорема 2", "замечание 1");
   - конкретные русские термины, понятия и именные теоремы с листа в начальной форме (например: "собственное значение", "собственный вектор", "характеристический многочлен", "теорема Кронекера-Капелли");
   - осмысленные ключевые формулы или неравенства целиком без LaTeX-слешей (например: "det(A - lambda*E) = 0");
   - ЗАПРЕЩЕНО ограничиваться только метками конструкций (вроде ["определение", "пример решения"]) — всегда добавляй конкретные предметные понятия с листа;
   - ЗАПРЕЩЕНО включать одиночные буквы и обозначения короче 3 символов (вроде "ε", "δ", "z0", "x", "y"), дублировать дату лекции, писать общие названия предмета («математика», «физика») и копировать слова из примеров выше.

4. topic — строка с точной смысловой темой этого листа (4–10 слов), сформулированная на основе description и headings (или унаследованная с прошлой страницы, если лист продолжает её тему без нового заголовка).

Формат ответа:
{"headings": ["..."], "description": "...", "terms": ["..."], "topic": "..."}"""


def format_prev_context(prev_page: PageRecord | None) -> str:
    if prev_page is None:
        return ""
    parts = [f"Стр. {prev_page.page_number}: тема — «{prev_page.topic}»"]
    if prev_page.headings:
        headings = ", ".join(h.strip() for h in prev_page.headings.splitlines() if h.strip())
        parts.append(f"заголовки — «{headings}»")
    if prev_page.description:
        parts.append(f"содержание — {prev_page.description}")
    return "; ".join(parts)


def build_prompt(prev_context: str = "") -> str:
    if prev_context.strip():
        context_block = (
            f"КОНТЕКСТ ПРЕДЫДУЩЕЙ СТРАНИЦЫ ТЕТРАДИ:\n{prev_context.strip()}\n"
            "Правило связности:\n"
            "- Если текущий лист начинается с продолжения определения, доказательства, формул или замечания "
            "с предыдущей страницы без нового заголовка (например, «на языке ε-δ определение выглядит так...» "
            "или «Доказательство.») — ОБЯЗАТЕЛЬНО сохрани тему в topic, укажи в description, что это продолжение "
            "соответствующего материала с прошлой страницы, и добавь в terms смысловую связку с объектом "
            "с прошлой страницы (например: «определение непрерывности функции», «доказательство теоремы о пределе»). "
            "Если у определения или теоремы на прошлой странице был номер — добавь в terms и его "
            "(например: «определение 6»).\n"
            "- Если на листе явно начинается новый параграф, лекция или новая теорема — укажи новую тему.\n\n"
        )
    else:
        context_block = ""
    return PROMPT_TEMPLATE.replace("{context_block}", context_block)


def extract_json_text(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def clean_str_list(field: str, val) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        items = [val.strip()] if val.strip() else []
    elif isinstance(val, list) and all(isinstance(x, str) for x in val):
        items = [x.strip() for x in val if x.strip()]
    else:
        raise VlmIndexingError(
            f"Поле '{field}' должно быть списком строк: {type(val).__name__}",
            kind="parse",
        )

    seen = set()
    unique = []
    for item in items:
        if field == "terms" and len(item) < 3:
            continue
        key = item.lower()
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return "\n".join(unique)


def request_ollama(
    encoded_jpeg: str,
    prompt: str,
    size_kb: int,
    transport: httpx.BaseTransport | None = None,
) -> str:
    payload = {
        "model": settings.OLLAMA_MODEL,
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "options": {
            "temperature": 0.1,
            "num_ctx": 4096,
            "num_predict": 3072,
        },
        "messages": [
            {
                "role": "user",
                "content": f"/no_think\n{prompt}",
                "images": [encoded_jpeg],
            },
        ],
    }

    print(f"[vlm] ollama -> {settings.OLLAMA_MODEL} ({size_kb} КБ)")
    try:
        client_kw = {"timeout": httpx.Timeout(settings.OLLAMA_TIMEOUT)}
        if transport is not None:
            client_kw["transport"] = transport
        with httpx.Client(**client_kw) as client:
            resp = client.post(f"{settings.OLLAMA_BASE_URL}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.TimeoutException:
        raise VlmIndexingError(f"Таймаут Ollama ({settings.OLLAMA_TIMEOUT} с)", kind="timeout")
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        print(f"[vlm] ollama HTTP {status}: {e.response.text[:300]}")
        raise VlmIndexingError(f"Ollama HTTP {status}", kind="http", status_code=status)
    except httpx.RequestError as e:
        print(f"[vlm] ollama error: {e}")
        raise VlmIndexingError("Ошибка соединения с Ollama", kind="connection")
    except (json.JSONDecodeError, KeyError, TypeError):
        raise VlmIndexingError("Неожиданный ответ Ollama", kind="parse")

    try:
        raw_content = data["message"]["content"]
    except (KeyError, TypeError) as e:
        raise VlmIndexingError(f"Ответ Ollama без message.content: {e}", kind="parse")

    done_reason = data.get("done_reason", "?")
    if not isinstance(raw_content, str) or not raw_content.strip():
        raise VlmIndexingError(f"Ollama вернула пустой content (done_reason={done_reason})", kind="empty")
    return raw_content


def request_openai_api(
    encoded_jpeg: str,
    prompt: str,
    size_kb: int,
    transport: httpx.BaseTransport | None = None,
) -> str:
    if not settings.API_KEY:
        raise VlmIndexingError("Не задан API_KEY в файле .env", kind="config")

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.API_KEY}",
    }

    models = [settings.API_MODEL]
    if settings.API_FALLBACK_MODEL and settings.API_FALLBACK_MODEL != settings.API_MODEL:
        models.append(settings.API_FALLBACK_MODEL)

    last_error = None
    data = None
    max_attempts = 2

    for model_name in models:
        payload = {
            "model": model_name,
            "temperature": 0.1,
            "max_tokens": 1500,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{encoded_jpeg}"},
                        },
                    ],
                },
            ],
        }
        if settings.API_REASONING_EFFORT:
            payload["reasoning_effort"] = settings.API_REASONING_EFFORT

        for attempt in range(max_attempts):
            print(f"[vlm] api -> {model_name} ({size_kb} КБ, попытка {attempt + 1}/{max_attempts})")
            try:
                client_kw = {"timeout": httpx.Timeout(settings.API_TIMEOUT)}
                if transport is not None:
                    client_kw["transport"] = transport
                with httpx.Client(**client_kw) as client:
                    resp = client.post(
                        f"{settings.API_BASE_URL}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                break
            except httpx.TimeoutException:
                last_error = VlmIndexingError(f"Таймаут VLM API ({settings.API_TIMEOUT} с)", kind="timeout")
                break
            except httpx.HTTPStatusError as e:
                status = e.response.status_code
                print(f"[vlm] api HTTP {status} ({model_name}): {e.response.text[:300]}")
                last_error = VlmIndexingError(f"HTTP {status}", kind="http", status_code=status)
                if status in RETRY_CODES:
                    if attempt + 1 < max_attempts and transport is None:
                        time.sleep(2.0 * (attempt + 1))
                    continue
                raise last_error
            except httpx.RequestError as e:
                print(f"[vlm] api error: {e}")
                raise VlmIndexingError("Ошибка соединения с VLM API", kind="connection")
            except (json.JSONDecodeError, KeyError, TypeError):
                raise VlmIndexingError("Неожиданный ответ VLM API", kind="parse")

        if data is not None:
            break

    if data is None:
        raise last_error or VlmIndexingError("Не удалось получить ответ от VLM API")

    try:
        choice = data["choices"][0]
        raw_content = choice["message"]["content"]
        finish_reason = choice.get("finish_reason", "?")
    except (KeyError, IndexError, TypeError) as e:
        raise VlmIndexingError(f"Ответ VLM API без choices[0].message.content: {e}", kind="parse")

    if not isinstance(raw_content, str) or not raw_content.strip():
        raise VlmIndexingError(f"VLM API вернул пустой content (finish={finish_reason})", kind="empty")
    return raw_content


def describe_page_image(
    jpeg_bytes: bytes,
    transport: httpx.BaseTransport | None = None,
    prev_context: str = "",
) -> dict[str, str]:
    encoded = base64.b64encode(jpeg_bytes).decode("ascii")
    prompt = build_prompt(prev_context)
    size_kb = len(jpeg_bytes) // 1024

    with vlm_lock:
        if settings.VLM_PROVIDER == "local":
            raw_content = request_ollama(encoded, prompt, size_kb, transport=transport)
        else:
            raw_content = request_openai_api(encoded, prompt, size_kb, transport=transport)

    try:
        parsed = json.loads(extract_json_text(raw_content))
    except (json.JSONDecodeError, TypeError) as e:
        raise VlmIndexingError(f"Ответ модели не валидный JSON: {e}", kind="parse")

    result = {}
    for field in ("topic", "description"):
        val = parsed.get(field)
        if not isinstance(val, str):
            raise VlmIndexingError(f"Поле '{field}' не строка: {type(val).__name__}", kind="parse")
        result[field] = val.strip()

    result["topic"] = result["topic"].rstrip(".")
    result["terms"] = clean_str_list("terms", parsed.get("terms"))
    result["headings"] = clean_str_list("headings", parsed.get("headings"))

    if not any(result.values()):
        raise VlmIndexingError("Модель вернула пустые поля — фото нечитаемое или не конспект", kind="empty")

    return result


def index_page(
    conn: sqlite3.Connection,
    page_id: int,
    transport: httpx.BaseTransport | None = None,
) -> PageRecord:
    page = get_page(conn, page_id)
    if page is None:
        raise ValueError(f"Page {page_id} not found")

    prev_page = get_previous_indexed_page(conn, page.page_number)
    prev_context = format_prev_context(prev_page)

    try:
        jpeg_bytes = prepare_vlm_copy(page.photo_path)
        card = describe_page_image(jpeg_bytes, transport=transport, prev_context=prev_context)
    except VlmIndexingError as e:
        update_card(conn, page_id, index_status="error", error_message=str(e))
        raise
    except FileNotFoundError as e:
        update_card(conn, page_id, index_status="error", error_message="Файл фотографии не найден на диске")
        raise VlmIndexingError(str(e), kind="file")

    update_card(
        conn,
        page_id,
        topic=card["topic"],
        terms=card["terms"],
        headings=card["headings"],
        description=card["description"],
        index_status="indexed",
    )

    return get_page(conn, page_id)