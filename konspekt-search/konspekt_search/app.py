from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

from konspekt_search import settings
from konspekt_search.db import (
    PageRecord,
    count_pages,
    count_search_pages,
    delete_page,
    get_page,
    get_page_by_number,
    init_db,
    insert_page,
    list_pages,
    search_pages,
    suggest_query,
)
from konspekt_search.health import all_checks
from konspekt_search.images import ImageValidationError, validate_and_save_original
from konspekt_search.vlm import VlmIndexingError, index_page


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = init_db()
    yield
    app.state.db.close()


app = FastAPI(title="konspekt-search", version="0.1.0", lifespan=lifespan)

Path(settings.DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
Path(settings.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)

app_dir = Path(__file__).parent
templates = Jinja2Templates(directory=str(app_dir / "templates"))
app.mount("/static", StaticFiles(directory=str(app_dir / "static")), name="static")

HTTP_ERRORS = {
    400: "некорректный запрос или неподдерживаемый формат фото",
    401: "неверный API_KEY",
    403: "доступ запрещён (проверьте API_KEY и VPN)",
    404: "модель или адрес API не найдены",
    429: "превышен лимит запросов, попробуйте позже",
    500: "внутренняя ошибка сервера распознавания",
    502: "шлюз API временно недоступен",
    503: "серверы модели временно перегружены",
    504: "сервер API не успел ответить",
}


def split_items(raw: str) -> list[str]:
    if not raw:
        return []
    if "\n" in raw:
        return [x.strip() for x in raw.split("\n") if x.strip()]
    if "(" in raw or "=" in raw:
        return [raw.strip()]
    return [x.strip() for x in raw.split(",") if x.strip()]


def format_error(raw: str | None) -> str | None:
    if not raw:
        return None
    if raw == "Ошибка соединения с VLM API":
        return "Нет связи с VLM API (проверьте интернет или VPN)"
    if raw == "Ошибка соединения с Ollama":
        return "Нет связи с Ollama (проверьте, что приложение запущено)"
    if raw.startswith("Таймаут "):
        return "Модель не успела ответить — попробуйте переиндексировать"
    if "HTTP " in raw:
        try:
            code = int(raw.split("HTTP ", 1)[1].split()[0])
            hint = HTTP_ERRORS.get(code)
            return f"Ошибка сервиса (HTTP {code}): {hint}" if hint else f"Ошибка сервиса (HTTP {code})"
        except (IndexError, ValueError):
            pass
    if raw.startswith(("Неожиданный ответ", "Ответ ", "Поле ")):
        return "Модель вернула некорректный ответ — попробуйте переиндексировать"
    if "пустой content" in raw:
        return "Модель вернула пустой ответ — попробуйте ещё раз"
    return raw


def serialize_page(rec: PageRecord) -> dict:
    terms_list = split_items(rec.terms)
    headings_list = split_items(rec.headings)
    return {
        "id": rec.id,
        "page_number": rec.page_number,
        "photo_url": f"/uploads/{rec.photo_path}",
        "topic": rec.topic,
        "terms": ", ".join(terms_list),
        "terms_list": terms_list,
        "headings": ", ".join(headings_list),
        "headings_list": headings_list,
        "description": rec.description,
        "index_status": rec.index_status,
        "error_message": format_error(rec.error_message),
    }


@app.get("/health")
def health():
    checks = all_checks()
    ok = all(r.status == "ok" for r in checks.values())
    return {
        "status": "ok" if ok else "degraded",
        "vlm_provider": settings.VLM_PROVIDER,
        "api_model": settings.API_MODEL,
        "local_model": settings.OLLAMA_MODEL,
        "checks": {k: {"status": v.status, "detail": v.detail} for k, v in checks.items()},
    }


@app.post("/api/vlm/provider")
def set_vlm_provider(provider: str = Body(..., embed=True)):
    try:
        active = settings.set_vlm_provider(provider)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "vlm_provider": active,
        "model": settings.OLLAMA_MODEL if active == "local" else settings.API_MODEL,
    }


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, name="index.html")


@app.get("/api/pages")
def api_pages(
    q: str = "",
    tag: str = "",
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
):
    conn = app.state.db
    offset = (page - 1) * limit
    q = q.strip()
    tag = tag.strip()

    if q or tag:
        items = search_pages(conn, q, limit=limit, offset=offset, tag=tag)
        total = count_search_pages(conn, q, tag=tag)
    else:
        items = list_pages(conn, limit=limit, offset=offset)
        total = count_pages(conn)

    suggestion = suggest_query(conn, q) if (q and total == 0) else None

    return {
        "items": [serialize_page(r) for r in items],
        "total": total,
        "page": page,
        "limit": limit,
        "has_prev": page > 1,
        "has_next": (offset + limit) < total,
        "suggestion": suggestion,
    }


@app.get("/api/pages/number/{page_number}")
def api_page_by_number(page_number: int):
    rec = get_page_by_number(app.state.db, page_number)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Страница №{page_number} не найдена")
    return serialize_page(rec)


@app.post("/api/upload")
def api_upload(
    page_number: int = Query(..., ge=1),
    file: UploadFile = File(...),
):
    conn = app.state.db

    existing = get_page_by_number(conn, page_number)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Страница с номером {page_number} уже существует (id={existing.id})",
        )

    file_bytes = file.file.read(settings.MAX_UPLOAD_BYTES + 1)
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Пустой файл")

    try:
        filename = validate_and_save_original(file_bytes, file.filename or "upload")
    except ImageValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))

    page_id = insert_page(conn, PageRecord(page_number=page_number, photo_path=filename))

    try:
        updated = index_page(conn, page_id)
    except (VlmIndexingError, FileNotFoundError):
        updated = get_page(conn, page_id)

    return serialize_page(updated)


@app.post("/api/pages/{page_id}/reindex")
def api_reindex_page(page_id: int):
    conn = app.state.db
    if get_page(conn, page_id) is None:
        raise HTTPException(status_code=404, detail=f"Страница id={page_id} не найдена")

    try:
        updated = index_page(conn, page_id)
    except (VlmIndexingError, FileNotFoundError):
        updated = get_page(conn, page_id)

    return serialize_page(updated)


@app.delete("/api/pages/{page_id}")
def api_delete_page(page_id: int):
    conn = app.state.db
    rec = get_page(conn, page_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Страница id={page_id} не найдена")

    delete_page(conn, page_id)
    upload_dir = Path(settings.UPLOAD_DIR).resolve()
    target = (upload_dir / rec.photo_path).resolve()
    if target.is_relative_to(upload_dir) and target.is_file():
        target.unlink(missing_ok=True)

    return {"deleted": True, "id": page_id}


@app.get("/uploads/{filename:path}")
def serve_upload(filename: str):
    upload_dir = Path(settings.UPLOAD_DIR).resolve()
    target = (upload_dir / filename).resolve()
    if not target.is_relative_to(upload_dir) or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(target)