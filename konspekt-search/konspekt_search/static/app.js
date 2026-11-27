const PAGE_LIMIT = 10;
const $ = (id) => document.getElementById(id);

let currentQuery = "";
let currentTag = "";
let currentPage = 1;
let itemsById = new Map();
let modalPageNumber = null;

function escapeHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escapeRegex(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function extractHighlightTokens(raw) {
  if (!raw) return [];

  const mathOps = /\s*(<=|>=|!=|->|[=<>+*/])\s*/g;
  const spacedOps = /(<=|>=|!=|->|[=<>+])/g;
  const mathMinus = /(?<![а-яёА-ЯЁ])\s*-\s*(?![а-яёА-ЯЁ])/g;
  const binaryMinus = /(?<=[a-zA-Z0-9_)'\]|])-(?=[a-zA-Z0-9_('\[|])/g;

  const normalized = raw
    .replace(/"/g, "")
    .replace(/\(([^()]+)\)/g, (m, inner) =>
      /[а-яёА-ЯЁ]{2,}/.test(inner) ? m : `(${inner.replace(/\s+/g, "")})`
    )
    .replace(mathOps, "$1")
    .replace(mathMinus, "-");

  const withWordNums = normalized.replace(
    /(?<![а-яёА-ЯЁa-zA-Z0-9_])([а-яёА-ЯЁa-zA-Z]{3,})\s+(\d+)(?![а-яёА-ЯЁa-zA-Z0-9_])/g,
    "$1\u0000$2"
  );

  const tokens = new Set();
  for (const part of withWordNums.split(/\s+/)) {
    const tok = part.replace(/\u0000/g, " ").replace(/^[.,;:!?]+|[.,;:!?+*/=><!-]+$/g, "");
    if (tok.length < 3) continue;

    tokens.add(tok);
    const spaced = tok
      .replace(spacedOps, " $1 ")
      .replace(binaryMinus, " - ")
      .replace(/,\s*/g, ", ")
      .trim();
    if (spaced !== tok) {
      tokens.add(spaced);
    }
  }

  return [...tokens];
}

function highlightHtml(text, query, tag) {
  if (!text) return "";
  const raw = String(text);
  const tokens = extractHighlightTokens(`${query || ""} ${(tag || "").replace(/\|/g, " ")}`);
  if (tokens.length === 0) return escapeHtml(raw);

  tokens.sort((a, b) => b.length - a.length);
  const pattern = new RegExp(
    `(${tokens.map(t => escapeRegex(t).replace(/ /g, "\\s+")).join("|")})`,
    "gi"
  );
  return raw
    .split(pattern)
    .map((part, idx) => (idx % 2 === 1 ? `<mark>${escapeHtml(part)}</mark>` : escapeHtml(part)))
    .join("");
}

function syncFilterChips() {
  document.querySelectorAll("#tag-filters .chip").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.tag === currentTag);
  });
}

async function loadHealth() {
  const badge = $("health-badge");
  const apiBtn = $("btn-provider-api");
  const localBtn = $("btn-provider-local");
  try {
    const resp = await fetch("/health");
    const data = await resp.json();

    if (data.api_model) apiBtn.textContent = `API: ${data.api_model}`;
    if (data.local_model) localBtn.textContent = `Qwen: ${data.local_model}`;
    apiBtn.classList.toggle("active", data.vlm_provider === "api");
    localBtn.classList.toggle("active", data.vlm_provider === "local");

    if (data.status === "ok") {
      badge.textContent = data.vlm_provider === "api"
        ? (data.checks?.["VLM API"]?.detail || `API: ${data.api_model}`)
        : `Ollama: ${data.local_model}`;
      badge.title = "";
      badge.className = "badge ok";
    } else {
      const broken = Object.entries(data.checks || {})
        .filter(([, v]) => v.status !== "ok")
        .map(([k, v]) => `${k}: ${v.detail}`)
        .join("; ");
      badge.textContent = broken || "VLM недоступна (поиск работает)";
      badge.title = broken;
      badge.className = "badge degraded";
    }
  } catch {
    badge.textContent = "Ошибка соединения";
    badge.className = "badge degraded";
  }
}

$("provider-switch").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-provider]");
  if (!btn || btn.classList.contains("active")) return;
  const provider = btn.dataset.provider;
  btn.disabled = true;
  try {
    const resp = await fetch("/api/vlm/provider", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider }),
    });
    if (resp.ok) {
      await loadHealth();
    } else {
      alert("Не удалось переключить провайдер VLM.");
    }
  } finally {
    btn.disabled = false;
  }
});

function renderCard(item) {
  const termsHtml = (item.terms_list || [])
    .map(t => {
      const label = highlightHtml(t, currentQuery, currentTag);
      return `<button type="button" class="term-tag" data-term="${escapeHtml(t)}" title="Искать по тегу">${label}</button>`;
    })
    .join("");

  const statusBadge = item.index_status === "error"
    ? `<span class="badge degraded">Ошибка индексации</span>`
    : item.index_status === "pending"
      ? `<span class="badge">В очереди</span>`
      : "";

  const bodyContent = item.index_status === "error"
    ? `<div class="card-error">${escapeHtml(item.error_message || "Не удалось распознать страницу")}</div>`
    : `<p class="card-desc">${highlightHtml(item.description || "", currentQuery, currentTag)}</p>`;

  const prevBtnHtml = item.page_number > 1
    ? `<button type="button" class="secondary btn-sm" data-open-num="${item.page_number - 1}">← Стр. ${item.page_number - 1}</button>`
    : "";

  return `
    <article class="card" data-id="${item.id}">
      <button type="button" class="card-thumb" data-open-id="${item.id}" title="Открыть страницу ${item.page_number}">
        <img src="${escapeHtml(item.photo_url)}" alt="Страница ${item.page_number}" loading="lazy">
      </button>
      <div class="card-body">
        <div class="card-head">
          <span class="page-num">Стр. ${item.page_number}</span>
          <h2 class="card-topic">${highlightHtml(item.topic || "Без названия", currentQuery, currentTag)}</h2>
          ${statusBadge}
        </div>
        ${item.headings ? `<div class="card-headings">${highlightHtml(item.headings, currentQuery, currentTag)}</div>` : ""}
        ${termsHtml ? `<div class="terms">${termsHtml}</div>` : ""}
        ${bodyContent}
        <div class="card-actions">
          <button type="button" class="secondary btn-sm" data-open-id="${item.id}">Открыть лист</button>
          ${prevBtnHtml}
          <button type="button" class="secondary btn-sm" data-open-num="${item.page_number + 1}">Стр. ${item.page_number + 1} →</button>
          <span class="spacer"></span>
          <button type="button" class="secondary btn-sm" data-reindex-id="${item.id}">Переиндексировать</button>
          <button type="button" class="danger btn-sm" data-delete-id="${item.id}" data-page-num="${item.page_number}">Удалить</button>
        </div>
      </div>
    </article>
  `;
}

function renderEmptyState(q, tag) {
  const trimmed = q.trim();
  if (!trimmed && !tag) {
    return `<div class="empty-state">В тетради пока нет страниц. Загрузите первую фотографию конспекта выше.</div>`;
  }
  if (trimmed && trimmed.length < 3 && !tag) {
    return `<div class="empty-state">Для поиска введите слово минимум из 3 букв (особенность триграммного индекса).</div>`;
  }
  const parts = [];
  if (trimmed) parts.push(`запросу «${escapeHtml(trimmed)}»`);
  if (tag) parts.push(`фильтру «${escapeHtml(tag)}»`);
  return `<div class="empty-state">По ${parts.join(" и ")} ничего не найдено.</div>`;
}

async function loadPages(q = "", tag = "", page = 1) {
  currentQuery = q;
  currentTag = tag;
  currentPage = page;
  syncFilterChips();

  const meta = $("results-meta");
  const container = $("results-container");
  const pagination = $("pagination");
  const suggestionBox = $("suggestion-banner");

  const params = new URLSearchParams({
    q,
    tag,
    page: String(page),
    limit: String(PAGE_LIMIT),
  });

  try {
    const resp = await fetch(`/api/pages?${params}`);
    const data = await resp.json();

    itemsById = new Map((data.items || []).map(item => [item.id, item]));

    if (data.suggestion) {
      suggestionBox.innerHTML = `
        <span>Возможно, вы имели в виду:</span>
        <button type="button" class="suggestion-link" id="apply-suggestion">${escapeHtml(data.suggestion)}</button>
      `;
      suggestionBox.classList.add("visible");
      $("apply-suggestion").addEventListener("click", () => {
        $("search-input").value = data.suggestion;
        loadPages(data.suggestion, currentTag, 1);
      });
    } else {
      suggestionBox.classList.remove("visible");
      suggestionBox.innerHTML = "";
    }

    if (q.trim() || tag.trim()) {
      const scope = [q.trim() ? `«${q.trim()}»` : "", tag.trim() ? `фильтр: ${tag.trim()}` : ""]
        .filter(Boolean)
        .join(", ");
      meta.textContent = `Найдено страниц: ${data.total} (${scope})`;
    } else {
      meta.textContent = `Всего страниц в тетради: ${data.total}`;
      const pageInput = $("page-number");
      if (!pageInput.value && data.items.length > 0 && page === 1) {
        const maxNum = Math.max(...data.items.map(i => i.page_number));
        pageInput.placeholder = `Напр. ${maxNum + 1}`;
      }
    }

    if (!data.items || data.items.length === 0) {
      container.innerHTML = renderEmptyState(q, tag);
      pagination.style.display = "none";
      return;
    }

    container.innerHTML = `<div class="cards">${data.items.map(renderCard).join("")}</div>`;

    const totalPages = Math.max(1, Math.ceil(data.total / PAGE_LIMIT));
    if (totalPages > 1) {
      pagination.style.display = "flex";
      $("page-indicator").textContent = `Страница ${data.page} из ${totalPages}`;
      $("prev-btn").disabled = !data.has_prev;
      $("next-btn").disabled = !data.has_next;
    } else {
      pagination.style.display = "none";
    }
  } catch {
    meta.textContent = "Ошибка загрузки списка";
    container.innerHTML = `<div class="empty-state">Не удалось получить данные от сервера.</div>`;
    pagination.style.display = "none";
  }
}

function openPageModal(item, notice = "") {
  modalPageNumber = item.page_number;
  $("modal-page-title").textContent = `Стр. ${item.page_number}`;
  $("modal-prev-page").disabled = item.page_number <= 1;
  $("modal-notice").textContent = notice;
  $("modal-raw-link").href = item.photo_url;
  $("modal-img").src = item.photo_url;
  $("modal-img").alt = `Страница ${item.page_number}`;
  $("modal-topic").textContent = item.topic || "Без названия";

  const headingsEl = $("modal-headings");
  headingsEl.textContent = item.headings || "";
  headingsEl.style.display = item.headings ? "" : "none";

  const termsList = item.terms_list || [];
  const termsWrap = $("modal-terms");
  termsWrap.innerHTML = termsList
    .map(t => `<button type="button" class="term-tag" data-term="${escapeHtml(t)}" title="Искать по тегу">${escapeHtml(t)}</button>`)
    .join("");
  termsWrap.style.display = termsList.length ? "" : "none";

  $("modal-desc").textContent =
    item.index_status === "error" ? (item.error_message || "Ошибка распознавания") : (item.description || "");

  $("page-modal").classList.add("open");
}

function closePageModal() {
  $("page-modal").classList.remove("open");
  modalPageNumber = null;
}

async function openPageByNumber(pageNumber) {
  if (pageNumber < 1) return;
  try {
    const resp = await fetch(`/api/pages/number/${pageNumber}`);
    if (!resp.ok) {
      const msg = `Страница №${pageNumber} ещё не загружена в базу`;
      if ($("page-modal").classList.contains("open")) {
        $("modal-notice").textContent = msg;
      } else {
        alert(msg);
      }
      return;
    }
    openPageModal(await resp.json(), "");
  } catch {
    alert("Ошибка загрузки соседней страницы.");
  }
}

$("results-container").addEventListener("click", async (e) => {
  const termBtn = e.target.closest("[data-term]");
  if (termBtn) {
    const term = termBtn.dataset.term;
    $("search-input").value = term;
    loadPages(term, "", 1);
    return;
  }

  const openIdBtn = e.target.closest("[data-open-id]");
  if (openIdBtn) {
    const item = itemsById.get(Number(openIdBtn.dataset.openId));
    if (item) openPageModal(item);
    return;
  }

  const openNumBtn = e.target.closest("[data-open-num]");
  if (openNumBtn) {
    await openPageByNumber(Number(openNumBtn.dataset.openNum));
    return;
  }

  const reindexBtn = e.target.closest("[data-reindex-id]");
  if (reindexBtn) {
    const pageId = Number(reindexBtn.dataset.reindexId);
    reindexBtn.disabled = true;
    const origText = reindexBtn.textContent;
    reindexBtn.textContent = "Распознаём...";
    try {
      const resp = await fetch(`/api/pages/${pageId}/reindex`, { method: "POST" });
      if (!resp.ok) alert("Не удалось переиндексировать страницу.");
      await loadPages(currentQuery, currentTag, currentPage);
    } catch {
      alert("Сетевая ошибка при переиндексации.");
      reindexBtn.disabled = false;
      reindexBtn.textContent = origText;
    }
    return;
  }

  const deleteBtn = e.target.closest("[data-delete-id]");
  if (deleteBtn) {
    const pageId = Number(deleteBtn.dataset.deleteId);
    const pageNum = deleteBtn.dataset.pageNum;
    if (!confirm(`Удалить страницу №${pageNum} из конспекта?`)) return;
    deleteBtn.disabled = true;
    try {
      const resp = await fetch(`/api/pages/${pageId}`, { method: "DELETE" });
      if (resp.ok) {
        await loadPages(currentQuery, currentTag, currentPage);
      } else {
        alert("Ошибка при удалении страницы.");
        deleteBtn.disabled = false;
      }
    } catch {
      alert("Сетевая ошибка при удалении.");
      deleteBtn.disabled = false;
    }
  }
});

$("tag-filters").addEventListener("click", (e) => {
  const chip = e.target.closest(".chip");
  if (!chip) return;
  loadPages(currentQuery, chip.dataset.tag || "", 1);
});

$("search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  loadPages($("search-input").value, currentTag, 1);
});

$("reset-btn").addEventListener("click", () => {
  $("search-input").value = "";
  loadPages("", "", 1);
});

$("prev-btn").addEventListener("click", () => {
  if (currentPage > 1) loadPages(currentQuery, currentTag, currentPage - 1);
});

$("next-btn").addEventListener("click", () => {
  loadPages(currentQuery, currentTag, currentPage + 1);
});

$("modal-terms").addEventListener("click", (e) => {
  const termBtn = e.target.closest("[data-term]");
  if (!termBtn) return;
  const term = termBtn.dataset.term;
  closePageModal();
  $("search-input").value = term;
  loadPages(term, "", 1);
});

$("modal-close").addEventListener("click", closePageModal);
$("page-modal").addEventListener("click", (e) => {
  if (e.target.id === "page-modal") closePageModal();
});
$("modal-prev-page").addEventListener("click", () => {
  if (modalPageNumber && modalPageNumber > 1) openPageByNumber(modalPageNumber - 1);
});
$("modal-next-page").addEventListener("click", () => {
  if (modalPageNumber) openPageByNumber(modalPageNumber + 1);
});

document.addEventListener("keydown", (e) => {
  if (!$("page-modal").classList.contains("open")) return;
  if (e.key === "Escape") closePageModal();
  if (e.key === "ArrowLeft" && modalPageNumber > 1) openPageByNumber(modalPageNumber - 1);
  if (e.key === "ArrowRight" && modalPageNumber) openPageByNumber(modalPageNumber + 1);
});

$("upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pageInput = $("page-number");
  const fileInput = $("photo-file");
  const btn = $("upload-btn");
  const statusBox = $("upload-status");

  const pageNumber = pageInput.value;
  const file = fileInput.files[0];
  if (!pageNumber || !file) return;

  btn.disabled = true;
  btn.textContent = "Распознавание...";
  statusBox.className = "status-msg info";
  statusBox.textContent = "Сохраняем фото и отправляем в VLM (обычно 5–15 секунд)...";

  const formData = new FormData();
  formData.append("file", file);

  try {
    const resp = await fetch(`/api/upload?page_number=${encodeURIComponent(pageNumber)}`, {
      method: "POST",
      body: formData,
    });
    const data = await resp.json();

    if (!resp.ok) {
      statusBox.className = "status-msg err";
      statusBox.textContent = data.detail || `Ошибка загрузки (HTTP ${resp.status})`;
      return;
    }

    if (data.index_status === "error") {
      statusBox.className = "status-msg err";
      statusBox.textContent = `Фото сохранено (стр. ${data.page_number}), но VLM вернула ошибку: ${data.error_message}`;
    } else {
      statusBox.className = "status-msg ok";
      statusBox.textContent = `Готово! Страница ${data.page_number} распознана: «${data.topic || "без темы"}».`;
    }

    pageInput.value = String(Number(pageNumber) + 1);
    fileInput.value = "";
    $("search-input").value = "";
    await loadPages("", "", 1);
  } catch {
    statusBox.className = "status-msg err";
    statusBox.textContent = "Сетевая ошибка при отправке файла.";
  } finally {
    btn.disabled = false;
    btn.textContent = "Загрузить";
  }
});

loadHealth();
loadPages("", "", 1);