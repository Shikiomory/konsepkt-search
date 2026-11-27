import difflib
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from konspekt_search.settings import DATABASE_PATH

HAS_ALNUM = re.compile(r"\w")
CYRILLIC_WORD = re.compile(r"[а-яёА-ЯЁ]{2,}")
MATH_OPS = re.compile(r"\s*(<=|>=|!=|->|[=<>+*/])\s*")
SPACED_OPS = re.compile(r"(<=|>=|!=|->|[=<>+])")
MATH_MINUS = re.compile(r"(?<![а-яёА-ЯЁ])\s*-\s*(?![а-яёА-ЯЁ])")
BINARY_MINUS = re.compile(r"(?<=[a-zA-Z0-9_)'\]|])-(?=[a-zA-Z0-9_('\[|])")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    page_number INTEGER NOT NULL,
    photo_path  TEXT    NOT NULL,
    topic       TEXT    NOT NULL DEFAULT '',
    terms       TEXT    NOT NULL DEFAULT '',
    headings    TEXT    NOT NULL DEFAULT '',
    description TEXT    NOT NULL DEFAULT '',
    search_text TEXT    NOT NULL DEFAULT '',
    index_status TEXT   NOT NULL DEFAULT 'pending' CHECK (index_status IN ('pending','indexed','error')),
    error_message TEXT,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_pages_page_number ON pages(page_number);

CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    topic,
    headings,
    terms,
    description,
    content='pages',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
    INSERT INTO pages_fts(rowid, topic, headings, terms, description)
    VALUES (new.id, new.topic, new.headings, new.terms, new.description);
END;

CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
    INSERT INTO pages_fts(pages_fts, rowid, topic, headings, terms, description)
    VALUES('delete', old.id, old.topic, old.headings, old.terms, old.description);
END;

CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
    INSERT INTO pages_fts(pages_fts, rowid, topic, headings, terms, description)
    VALUES('delete', old.id, old.topic, old.headings, old.terms, old.description);
    INSERT INTO pages_fts(rowid, topic, headings, terms, description)
    VALUES (new.id, new.topic, new.headings, new.terms, new.description);
END;
"""


@dataclass
class PageRecord:
    id: int = 0
    page_number: int = 0
    photo_path: str = ""
    topic: str = ""
    terms: str = ""
    headings: str = ""
    description: str = ""
    search_text: str = ""
    index_status: str = "pending"
    error_message: str | None = None
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def to_search_text(self) -> str:
        parts = [self.topic, self.terms, self.headings, self.description]
        return " ".join(p for p in parts if p)


def normalize_query(text: str) -> str:
    text = text.replace('"', "")
    text = re.sub(
        r"\(([^()]+)\)",
        lambda m: m.group(0) if CYRILLIC_WORD.search(m.group(1)) else f"({m.group(1).replace(' ', '')})",
        text,
    )
    text = MATH_OPS.sub(r"\1", text)
    return MATH_MINUS.sub("-", text)


def extract_tokens(user_input: str) -> list[str]:
    seen = set()
    parts = []

    norm = normalize_query(user_input)
    norm = re.sub(r"\b([а-яёА-ЯЁa-zA-Z]{3,})\s+(\d+)\b", "\\1\x00\\2", norm)

    for raw in norm.split():
        tok = raw.replace("\x00", " ").strip(".,;:!?").rstrip("+-*/=><!")
        if len(tok) < 3 or not HAS_ALNUM.search(tok):
            continue
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            parts.append(tok)
    return parts


def fts_term(token: str) -> str:
    spaced = SPACED_OPS.sub(r" \1 ", token)
    spaced = BINARY_MINUS.sub(" - ", spaced)
    spaced = re.sub(r",\s*", ", ", spaced).strip()
    if spaced != token:
        return f'("{token}" OR "{spaced}")'
    return f'"{token}"'


def safe_fts_query(user_input: str, operator: str = "AND") -> str:
    parts = extract_tokens(user_input)
    if not parts:
        return ""
    return f" {operator} ".join(f'"{t}"' for t in parts)


def migrate_fts(conn: sqlite3.Connection) -> bool:
    cols = [row[1] for row in conn.execute("PRAGMA table_info(pages_fts)").fetchall()]
    if cols and cols != ["topic", "headings", "terms", "description"]:
        conn.executescript(
            """
            DROP TRIGGER IF EXISTS pages_ai;
            DROP TRIGGER IF EXISTS pages_ad;
            DROP TRIGGER IF EXISTS pages_au;
            DROP TABLE IF EXISTS pages_fts;
            """
        )
        return True
    return False


def init_db(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or str(Path(DATABASE_PATH).resolve())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    migrated = migrate_fts(conn)
    conn.executescript(SCHEMA_SQL)
    if migrated:
        conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('rebuild');")
    conn.commit()
    return conn


def insert_page(conn: sqlite3.Connection, page: PageRecord) -> int:
    page.search_text = page.to_search_text()
    cur = conn.execute(
        """INSERT INTO pages (page_number, photo_path, topic, terms, headings,
                             description, search_text, index_status, error_message)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            page.page_number,
            page.photo_path,
            page.topic,
            page.terms,
            page.headings,
            page.description,
            page.search_text,
            page.index_status,
            page.error_message,
        ),
    )
    conn.commit()
    return cur.lastrowid


def update_card(
    conn: sqlite3.Connection,
    page_id: int,
    *,
    topic: str | None = None,
    terms: str | None = None,
    headings: str | None = None,
    description: str | None = None,
    index_status: str = "indexed",
    error_message: str | None = None,
) -> None:
    existing = get_page(conn, page_id)
    if not existing:
        raise ValueError(f"Page {page_id} not found")

    if topic is not None:
        existing.topic = topic
    if terms is not None:
        existing.terms = terms
    if headings is not None:
        existing.headings = headings
    if description is not None:
        existing.description = description
    existing.index_status = index_status
    existing.error_message = error_message

    conn.execute(
        """UPDATE pages SET topic=?, terms=?, headings=?, description=?,
                            search_text=?, index_status=?, error_message=?
           WHERE id=?""",
        (
            existing.topic,
            existing.terms,
            existing.headings,
            existing.description,
            existing.to_search_text(),
            existing.index_status,
            existing.error_message,
            page_id,
        ),
    )
    conn.commit()


def get_page(conn: sqlite3.Connection, page_id: int) -> PageRecord | None:
    row = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    return PageRecord(**dict(row)) if row else None


def get_page_by_number(conn: sqlite3.Connection, page_number: int) -> PageRecord | None:
    row = conn.execute("SELECT * FROM pages WHERE page_number=?", (page_number,)).fetchone()
    return PageRecord(**dict(row)) if row else None


def get_previous_indexed_page(conn: sqlite3.Connection, page_number: int) -> PageRecord | None:
    row = conn.execute(
        """SELECT * FROM pages
           WHERE page_number < ? AND index_status = 'indexed'
           ORDER BY page_number DESC
           LIMIT 1""",
        (page_number,),
    ).fetchone()
    return PageRecord(**dict(row)) if row else None


def count_fts(conn: sqlite3.Connection, match_expr: str) -> int:
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM pages_fts WHERE pages_fts MATCH ?",
            (match_expr,),
        ).fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def resolve_fts_match(conn: sqlite3.Connection, query: str) -> str:
    tokens = extract_tokens(query)
    if not tokens:
        return ""

    strict = " AND ".join(fts_term(t) for t in tokens)
    if count_fts(conn, strict) > 0:
        return strict

    split_tokens = []
    for tok in tokens:
        if MATH_OPS.search(tok) or ("-" in tok and "(" in tok):
            sides = [s for s in re.split(r"(?:<=|>=|!=|->|[=<>+*/-])", tok) if len(s) >= 3]
            split_tokens.extend(sides or [tok])
        elif " " in tok:
            sub = [p for p in tok.split() if len(p) >= 3]
            split_tokens.extend(sub or [tok])
        elif "-" in tok and "(" not in tok:
            sub = [p for p in tok.split("-") if len(p) >= 3]
            split_tokens.extend(sub or [tok])
        else:
            split_tokens.append(tok)

    if split_tokens != tokens:
        split_and = " AND ".join(fts_term(t) for t in split_tokens)
        if count_fts(conn, split_and) > 0:
            return split_and

    if len(split_tokens) > 1:
        return " OR ".join(fts_term(t) for t in split_tokens)

    return strict


def build_tag_expr(tag: str) -> str:
    if not tag.strip():
        return ""
    alts = []
    for raw_alt in tag.split("|"):
        tokens = extract_tokens(raw_alt)
        if not tokens:
            continue
        if len(tokens) == 1:
            alts.append(fts_term(tokens[0]))
        else:
            alts.append("(" + " AND ".join(fts_term(t) for t in tokens) + ")")
    if not alts:
        return ""
    return alts[0] if len(alts) == 1 else "(" + " OR ".join(alts) + ")"


def build_match_expr(conn: sqlite3.Connection, query: str, tag: str) -> str:
    q_expr = resolve_fts_match(conn, query) if query.strip() else ""
    tag_expr = build_tag_expr(tag)
    if q_expr and tag_expr:
        return f"({q_expr}) AND {tag_expr}"
    return q_expr or tag_expr


def search_pages(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 20,
    offset: int = 0,
    tag: str = "",
) -> list[PageRecord]:
    if not query.strip() and not tag.strip():
        return []
    match_expr = build_match_expr(conn, query, tag)
    if not match_expr:
        return []
    try:
        rows = conn.execute(
            """SELECT p.* FROM pages p
               JOIN pages_fts fts ON p.id = fts.rowid
               WHERE pages_fts MATCH ?
               ORDER BY bm25(pages_fts, 10.0, 6.0, 4.0, 1.0), p.page_number ASC
               LIMIT ? OFFSET ?""",
            (match_expr, limit, offset),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [PageRecord(**dict(r)) for r in rows]


def suggest_query(conn: sqlite3.Connection, query: str) -> str | None:
    tokens = extract_tokens(query)
    if not tokens:
        return None

    rows = conn.execute(
        "SELECT topic, headings, terms FROM pages WHERE index_status = 'indexed'"
    ).fetchall()
    vocab = set()
    for row in rows:
        for val in (row["topic"], row["headings"], row["terms"]):
            for word in re.findall(r"[а-яёa-z0-9]{3,}", val.lower()):
                vocab.add(word)

    if not vocab:
        return None

    vocab_list = sorted(vocab)
    corrected = []
    changed = False
    for tok in tokens:
        word, sep, num = tok.partition(" ")
        low = word.lower()
        if low in vocab or any(ch in tok for ch in "()^'=+-*/<>|"):
            corrected.append(tok)
            continue
        matches = difflib.get_close_matches(low, vocab_list, n=1, cutoff=0.75)
        if matches:
            corrected.append(f"{matches[0]}{sep}{num}")
            changed = True
        else:
            corrected.append(tok)

    return " ".join(corrected) if changed else None


def list_pages(conn: sqlite3.Connection, limit: int = 20, offset: int = 0) -> list[PageRecord]:
    rows = conn.execute(
        "SELECT * FROM pages ORDER BY page_number LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    return [PageRecord(**dict(r)) for r in rows]


def delete_page(conn: sqlite3.Connection, page_id: int) -> bool:
    cur = conn.execute("DELETE FROM pages WHERE id=?", (page_id,))
    conn.commit()
    return cur.rowcount > 0


def count_pages(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]


def count_search_pages(conn: sqlite3.Connection, query: str, tag: str = "") -> int:
    if not query.strip() and not tag.strip():
        return 0
    match_expr = build_match_expr(conn, query, tag)
    if not match_expr:
        return 0
    return count_fts(conn, match_expr)


def close_db(conn: sqlite3.Connection) -> None:
    conn.close()