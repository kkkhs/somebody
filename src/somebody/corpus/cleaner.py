"""Step 2 of the corpus pipeline: deterministic full re-cleaning."""

from __future__ import annotations

import html
import re

from somebody.models import RawUtterance, SourcesConfig

CLEAN_RULES_VERSION = "1.0.0"

# HTML export tags (e.g., <p>, </p>, <br/>, <div>, <span>, <a>...)
_HTML_TAG_RE = re.compile(r"</?(?:p|br|div|span|b|i|strong|em|a|font|ul|ol|li|blockquote)\b[^>]*>", re.IGNORECASE)
# Feishu <at user_id="...">name</at> tags
_AT_TAG_RE = re.compile(r"<at\b[^>]*>.*?</at>", re.IGNORECASE | re.DOTALL)
# Unresolved Feishu mention placeholders such as @_user_1, @_all
_UNRESOLVED_AT_PLACEHOLDER_RE = re.compile(r"@_(?:user_\d+|all)\b")
# Plain @username mentions (ASCII or CJK handle directly preceded by start or whitespace)
_PLAIN_AT_MENTION_RE = re.compile(r"(?:^|(?<=\s))@[\w\u4e00-\u9fff.-]{1,32}")
# Zero-width and invisible formatting characters
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u200e\u200f\ufeff\u2060\u00ad]")
# URLs (http/https/ftp/www)
_URL_RE = re.compile(r"(?:https?://|ftp://|www\.[a-zA-Z0-9-]+\.[a-zA-Z]{2,})", re.IGNORECASE)
# Parse-failure / non-text export placeholders that invalidate an entire utterance
_PARSE_FAILURE_PATTERNS = (
    re.compile(r"\[(?:解析失败|无法解析|暂不支持|未知消息|unsupported|parse[_\s-]?error)\]", re.IGNORECASE),
    re.compile(r"^(?:\[(?:图片|文件|语音|视频|表情|卡片|合并转发|撤回消息|image|file|audio|video|sticker|card)\]|\s)+$", re.IGNORECASE),
    re.compile(r"暂不支持查看该消息|请升级.*客户端查看|unsupported\s+message\s+type", re.IGNORECASE),
)
# Normalize whitespace
_MULTI_SPACE_RE = re.compile(r"[ \t\r\n]+")


def clean_utterance(raw: RawUtterance, sources: SourcesConfig | None = None) -> str | None:
    """Clean a single RawUtterance. Returns cleaned text or None if the record must be dropped."""
    cfg = sources or SourcesConfig()

    if raw.message_id and cfg.exclude_message_ids and raw.message_id in cfg.exclude_message_ids:
        return None

    text = raw.text or ""
    if not text:
        return None

    # Drop records containing URLs before stripping tags so <a href="https://..."> is also dropped.
    if _URL_RE.search(text):
        return None

    # Drop records containing parse-failure placeholders.
    for pat in _PARSE_FAILURE_PATTERNS:
        if pat.search(text):
            return None

    # Strip Feishu <at ...>...</at> tags and HTML export tags.
    text = _AT_TAG_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)

    # Re-check URL after HTML unescape.
    if _URL_RE.search(text):
        return None

    # Strip unresolved @_user_x placeholders and @username mentions.
    text = _UNRESOLVED_AT_PLACEHOLDER_RE.sub(" ", text)
    text = _PLAIN_AT_MENTION_RE.sub(" ", text)

    # Strip zero-width characters and collapse whitespace.
    text = _ZERO_WIDTH_RE.sub("", text)
    text = _MULTI_SPACE_RE.sub(" ", text).strip()

    if not text:
        return None

    # Re-check parse-failure placeholders after tag stripping.
    for pat in _PARSE_FAILURE_PATTERNS:
        if pat.search(text):
            return None

    if len(text) < cfg.min_length or len(text) > cfg.max_length:
        return None

    lowered = text.lower()
    for word in cfg.blocked_words:
        if word and word.lower() in lowered:
            return None

    for pattern in cfg.blocked_regexes:
        if pattern and re.search(pattern, text):
            return None

    return text
