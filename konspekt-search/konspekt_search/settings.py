import os
from pathlib import Path
from dotenv import load_dotenv, set_key

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"

load_dotenv(ENV_PATH)

DATABASE_PATH = os.getenv("DATABASE_PATH", "instance/konspekt.db")
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "instance/uploads")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES") or 15 * 1024 * 1024)
RESIZE_LONG_SIDE = int(os.getenv("RESIZE_LONG_SIDE") or 1400)

VLM_PROVIDER = os.getenv("VLM_PROVIDER", "local").strip().lower()
if VLM_PROVIDER not in ("api", "local"):
    VLM_PROVIDER = "local"

API_BASE_URL = os.getenv(
    "API_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"
).rstrip("/")
API_KEY = os.getenv("API_KEY", "").strip()
API_MODEL = os.getenv("API_MODEL", "gemini-4-hydrogen").strip()
API_FALLBACK_MODEL = os.getenv("API_FALLBACK_MODEL", "gemini-3.8-flash").strip()
API_TIMEOUT = float(os.getenv("API_TIMEOUT") or 90.0)
API_REASONING_EFFORT = os.getenv("API_REASONING_EFFORT", "low").strip()

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3-vl:4b-instruct").strip()
OLLAMA_FALLBACK_MODEL = os.getenv("OLLAMA_FALLBACK_MODEL", "qwen3-vl:8b").strip()
OLLAMA_TIMEOUT = float(os.getenv("OLLAMA_TIMEOUT") or 300.0)

SECRET_KEY = os.getenv("SECRET_KEY") or os.urandom(24)


def set_vlm_provider(provider: str) -> str:
    global VLM_PROVIDER

    provider = provider.strip().lower()
    if provider not in ("api", "local"):
        raise ValueError(f"Неизвестный провайдер VLM: {provider}")

    VLM_PROVIDER = provider
    if ENV_PATH.is_file():
        set_key(ENV_PATH, "VLM_PROVIDER", provider, quote_mode="never")

    return VLM_PROVIDER