"""Step 1 of the corpus pipeline: multi-format raw utterance importers."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any

from somebody.models import RawUtterance

SUPPORTED_FORMATS = ("auto", "txt", "jsonl", "csv", "sqlite", "feishu-json")


def detect_format(path: Path) -> str:
    """Auto-detect input format from file extension and content header."""
    suffix = path.suffix.lower()
    if suffix in (".sqlite", ".db", ".sqlite3"):
        return "sqlite"
    if suffix == ".csv":
        return "csv"
    if suffix in (".jsonl", ".ndjson"):
        return "jsonl"
    if suffix == ".json":
        return "feishu-json"
    if suffix == ".txt":
        return "txt"

    # Sniff first non-empty bytes
    head = path.read_bytes()[:32]
    if head.startswith(b"SQLite format 3"):
        return "sqlite"
    text_head = head.decode("utf-8", errors="ignore").lstrip()
    if text_head.startswith("{") or text_head.startswith("["):
        return "feishu-json"
    return "txt"


def _extract_feishu_body_text(msg_type: str, raw_content: Any) -> str | None:
    """Extract plain text from Feishu message body.content (text or post)."""
    if msg_type not in ("text", "post", ""):
        return None
    if isinstance(raw_content, str):
        stripped = raw_content.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return stripped if msg_type in ("text", "") else None
    elif isinstance(raw_content, dict):
        parsed = raw_content
    else:
        return None

    if not isinstance(parsed, dict):
        return None

    if "text" in parsed and isinstance(parsed["text"], str):
        return parsed["text"]

    # Feishu rich-text post format: {"zh_cn": {"title": ..., "content": [[...]]}} or {"content": [[...]]}
    blocks: list[str] = []
    post_obj = parsed
    if "content" not in post_obj:
        for lang_val in post_obj.values():
            if isinstance(lang_val, dict) and "content" in lang_val:
                post_obj = lang_val
                break
    title = post_obj.get("title")
    if isinstance(title, str) and title.strip():
        blocks.append(title.strip())
    content_rows = post_obj.get("content")
    if isinstance(content_rows, list):
        for row in content_rows:
            if not isinstance(row, list):
                continue
            row_parts: list[str] = []
            for elem in row:
                if not isinstance(elem, dict):
                    continue
                tag = elem.get("tag")
                if tag == "text" and isinstance(elem.get("text"), str):
                    row_parts.append(elem["text"])
                elif tag == "a" and isinstance(elem.get("href"), str):
                    # Preserve URL so cleaner can drop URL-bearing utterances reliably
                    row_parts.append(elem["href"])
                elif tag == "at":
                    user_name = elem.get("user_name") or elem.get("user_id") or ""
                    if user_name:
                        row_parts.append(f"@{user_name}")
            if row_parts:
                blocks.append("".join(row_parts))
    return " ".join(blocks) if blocks else None


def _import_txt(path: Path) -> list[RawUtterance]:
    records: list[RawUtterance] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(RawUtterance(text=line))
    return records


_DEFAULT_TEXT_FIELDS = ("text", "reply", "content", "message")
_DEFAULT_SQLITE_TEXT_FIELDS = ("text", "reply", "content", "body", "message")


def _extract_mapping_text(mapping: dict[str, Any], text_field: str | None = None) -> str:
    if text_field:
        val = mapping.get(text_field)
        return val if isinstance(val, str) else ""
    for field_name in _DEFAULT_TEXT_FIELDS:
        val = mapping.get(field_name)
        if isinstance(val, str) and val:
            return val
    return ""


def _import_jsonl(path: Path, text_field: str | None = None) -> list[RawUtterance]:
    records: list[RawUtterance] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        if not isinstance(obj, dict):
            continue
        text = _extract_mapping_text(obj, text_field=text_field)
        if not text:
            continue
        author_id = obj.get("author_id") or obj.get("sender_id") or obj.get("user_id")
        chat_id = obj.get("chat_id")
        message_id = obj.get("message_id") or obj.get("id")
        timestamp = obj.get("timestamp") or obj.get("create_time") or obj.get("created_at") or obj.get("at")
        weight = int(obj.get("count", obj.get("weight", 1)) or 1)
        records.append(
            RawUtterance(
                text=text,
                author_id=str(author_id) if author_id not in (None, "") else None,
                chat_id=str(chat_id) if chat_id not in (None, "") else None,
                message_id=str(message_id) if message_id not in (None, "") else None,
                timestamp=str(timestamp) if timestamp not in (None, "") else None,
                weight=max(1, weight),
            )
        )
    return records


def _import_csv(path: Path, text_field: str | None = None) -> list[RawUtterance]:
    records: list[RawUtterance] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            text = _extract_mapping_text(row, text_field=text_field)
            if not text:
                continue
            author_id = row.get("author_id") or row.get("sender_id") or row.get("user_id")
            chat_id = row.get("chat_id")
            message_id = row.get("message_id") or row.get("id")
            timestamp = row.get("timestamp") or row.get("create_time") or row.get("created_at") or row.get("at")
            records.append(
                RawUtterance(
                    text=text,
                    author_id=author_id.strip() if author_id and author_id.strip() else None,
                    chat_id=chat_id.strip() if chat_id and chat_id.strip() else None,
                    message_id=message_id.strip() if message_id and message_id.strip() else None,
                    timestamp=timestamp.strip() if timestamp and timestamp.strip() else None,
                )
            )
    return records


def _import_sqlite(path: Path, text_field: str | None = None) -> list[RawUtterance]:
    uri = f"file:{path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        table = None
        for candidate in ("messages", "utterances"):
            if candidate in tables:
                table = candidate
                break
        if table is None:
            raise ValueError(
                f"SQLite file {path} has neither 'messages' nor 'utterances' table (found: {sorted(tables)})"
            )
        cols = {
            row[1]
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()  # noqa: S608
        }
        if text_field:
            text_col = text_field if text_field in cols else None
            if text_col is None:
                raise ValueError(f"Table '{table}' in {path} lacks specified text field '{text_field}'")
        else:
            text_col = next((c for c in _DEFAULT_SQLITE_TEXT_FIELDS if c in cols), None)
            if text_col is None:
                raise ValueError(f"Table '{table}' in {path} lacks a text/reply/content column")
        author_col = next((c for c in ("author_id", "sender_id", "user_id") if c in cols), None)
        chat_col = "chat_id" if "chat_id" in cols else None
        msg_col = next((c for c in ("message_id", "id") if c in cols), None)
        ts_col = next((c for c in ("timestamp", "create_time", "created_at") if c in cols), None)

        records: list[RawUtterance] = []
        for row in conn.execute(f"SELECT * FROM {table}").fetchall():  # noqa: S608
            text = row[text_col]
            if not isinstance(text, str) or not text:
                continue
            author_val = row[author_col] if author_col else None
            chat_val = row[chat_col] if chat_col else None
            msg_val = row[msg_col] if msg_col else None
            ts_val = row[ts_col] if ts_col else None
            records.append(
                RawUtterance(
                    text=text,
                    author_id=str(author_val) if author_val not in (None, "") else None,
                    chat_id=str(chat_val) if chat_val not in (None, "") else None,
                    message_id=str(msg_val) if msg_val not in (None, "") else None,
                    timestamp=str(ts_val) if ts_val not in (None, "") else None,
                )
            )
        return records
    finally:
        conn.close()


def _import_feishu_json(path: Path) -> list[RawUtterance]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items: list[dict[str, Any]]
    if isinstance(payload, list):
        items = [x for x in payload if isinstance(x, dict)]
    elif isinstance(payload, dict):
        if isinstance(payload.get("items"), list):
            items = [x for x in payload["items"] if isinstance(x, dict)]
        elif isinstance(payload.get("data"), dict) and isinstance(payload["data"].get("items"), list):
            items = [x for x in payload["data"]["items"] if isinstance(x, dict)]
        elif isinstance(payload.get("messages"), list):
            items = [x for x in payload["messages"] if isinstance(x, dict)]
        else:
            raise ValueError(f"Unrecognized Feishu JSON export shape in {path}")
    else:
        raise ValueError(f"Unrecognized JSON root type in {path}")

    records: list[RawUtterance] = []
    for item in items:
        sender = item.get("sender") if isinstance(item.get("sender"), dict) else {}
        sender_type = str(sender.get("sender_type", "user")).lower()
        if sender_type not in ("user", ""):
            continue
        author_id = (
            sender.get("id")
            or (sender.get("sender_id") or {}).get("open_id")
            or (sender.get("sender_id") or {}).get("user_id")
            or item.get("author_id")
            or item.get("sender_id")
        )
        msg_type = str(item.get("msg_type", "text")).lower()
        body = item.get("body") if isinstance(item.get("body"), dict) else {}
        raw_content = body.get("content") if "content" in body else item.get("content") or item.get("text")
        text = _extract_feishu_body_text(msg_type, raw_content)
        if not text:
            continue
        chat_id = item.get("chat_id")
        message_id = item.get("message_id")
        timestamp = item.get("create_time") or item.get("timestamp")
        records.append(
            RawUtterance(
                text=text,
                author_id=str(author_id) if author_id not in (None, "") else None,
                chat_id=str(chat_id) if chat_id not in (None, "") else None,
                message_id=str(message_id) if message_id not in (None, "") else None,
                timestamp=str(timestamp) if timestamp not in (None, "") else None,
            )
        )
    return records


def import_raw_utterances(
    input_path: Path,
    fmt: str = "auto",
    author_ids: list[str] | None = None,
    chat_ids: list[str] | None = None,
    text_field: str | None = None,
) -> list[RawUtterance]:
    """Import raw utterances from supported formats, filtering strictly by author_ids when given."""
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported format {fmt!r}; expected one of {SUPPORTED_FORMATS}")
    resolved_fmt = detect_format(input_path) if fmt == "auto" else fmt

    if resolved_fmt == "txt":
        records = _import_txt(input_path)
    elif resolved_fmt == "jsonl":
        records = _import_jsonl(input_path, text_field=text_field)
    elif resolved_fmt == "csv":
        records = _import_csv(input_path, text_field=text_field)
    elif resolved_fmt == "sqlite":
        records = _import_sqlite(input_path, text_field=text_field)
    elif resolved_fmt == "feishu-json":
        records = _import_feishu_json(input_path)
    else:
        raise ValueError(f"Unsupported format: {resolved_fmt}")

    author_set = {a.strip() for a in (author_ids or []) if a.strip()}
    chat_set = {c.strip() for c in (chat_ids or []) if c.strip()}

    # Plain-text files carry no author column; attribute lines to the declared author if provided.
    if resolved_fmt == "txt" and author_set:
        default_author = sorted(author_set)[0]
        for rec in records:
            if rec.author_id is None:
                rec.author_id = default_author

    filtered: list[RawUtterance] = []
    for rec in records:
        # Strict privacy: for multi-author sources, ONLY save target author utterances.
        if author_set and rec.author_id not in author_set:
            continue
        if chat_set and rec.chat_id and rec.chat_id not in chat_set:
            continue
        filtered.append(rec)
    return filtered
