from dataclasses import dataclass
import sqlite3

import httpx

from konspekt_search import settings


@dataclass
class HealthResult:
    name: str
    status: str
    detail: str = ""


def check_fts5() -> HealthResult:
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _test_fts USING fts5(content, tokenize='trigram')")
        conn.execute("INSERT INTO _test_fts VALUES ('тест')")
        rows = conn.execute("SELECT rowid FROM _test_fts WHERE content MATCH 'тест'").fetchall()
        conn.close()
        if not rows:
            return HealthResult("FTS5", "fail", "индекс создан, но поиск не вернул строк")
        return HealthResult("FTS5", "ok", "FTS5 с триграммами работает")
    except Exception as e:
        return HealthResult("FTS5", "fail", str(e))


def check_ollama_available() -> HealthResult:
    try:
        resp = httpx.get(f"{settings.OLLAMA_BASE_URL}/api/tags", timeout=5.0)
        if resp.status_code == 200:
            return HealthResult("Ollama", "ok", "сервер запущен")
        return HealthResult("Ollama", "fail", f"ошибка сервера (HTTP {resp.status_code})")
    except httpx.RequestError:
        return HealthResult("Ollama", "fail", "сервер не запущен")


def check_ollama_model() -> HealthResult:
    model = settings.OLLAMA_MODEL
    try:
        resp = httpx.get(f"{settings.OLLAMA_BASE_URL}/api/tags", timeout=5.0)
        if resp.status_code != 200:
            return HealthResult(model, "fail", f"сервер Ollama недоступен (HTTP {resp.status_code})")
        installed = [m["name"] for m in resp.json().get("models", [])]
        if model in installed or f"{model}:latest" in installed:
            return HealthResult(model, "ok", "модель установлена")
        return HealthResult(model, "fail", f"модель не установлена (выполните: ollama pull {model})")
    except httpx.RequestError:
        return HealthResult(model, "fail", "нет связи с сервером Ollama")


def check_api_available() -> HealthResult:
    if not settings.API_KEY:
        return HealthResult("VLM API", "fail", "не задан API_KEY в .env")
    try:
        resp = httpx.get(
            f"{settings.API_BASE_URL}/models",
            headers={"Authorization": f"Bearer {settings.API_KEY}"},
            timeout=6.0,
        )
        if resp.status_code == 200:
            return HealthResult("VLM API", "ok", f"API: {settings.API_MODEL}")
        return HealthResult("VLM API", "fail", f"ошибка API (HTTP {resp.status_code})")
    except httpx.RequestError:
        return HealthResult("VLM API", "fail", "нет связи с сервером (проверьте интернет или VPN)")


def all_checks() -> dict[str, HealthResult]:
    fts = check_fts5()
    results = {fts.name: fts}

    if settings.VLM_PROVIDER == "local":
        ollama = check_ollama_available()
        results[ollama.name] = ollama
        if ollama.status == "ok":
            model = check_ollama_model()
            results[model.name] = model
    else:
        api = check_api_available()
        results[api.name] = api

    return results