"""Core data models for somebody."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class Utterance:
    """A single deduplicated utterance in the verified corpus."""

    id: int
    text: str
    count: int = 1


@dataclass(slots=True)
class RawUtterance:
    """An imported raw utterance prior to full re-cleaning and deduplication."""

    text: str
    author_id: str | None = None
    chat_id: str | None = None
    message_id: str | None = None
    timestamp: str | None = None
    weight: int = 1


@dataclass(frozen=True, slots=True)
class Sticker:
    """A whitelisted sticker entry from stickers.yaml.

    Supports both uploaded Feishu images (`msg_type="image"`, `image_key="img_..."`)
    and native/custom Feishu stickers (`msg_type="sticker"`, `file_key="..."`).
    When `msg_type="auto"`, keys starting with `"img_"` are sent as images and all
    other keys (or explicit `file_key` entries) are sent as stickers.
    """

    id: str
    image_key: str = ""
    description: str = ""
    local_path: str | None = None
    file_key: str = ""
    msg_type: Literal["auto", "image", "sticker"] = "auto"

    @property
    def resolved_msg_type(self) -> Literal["image", "sticker"]:
        if self.msg_type in ("image", "sticker"):
            return self.msg_type
        fk = (self.file_key or "").strip()
        ik = (self.image_key or "").strip()
        if fk and not ik:
            return "sticker"
        if ik:
            return "image" if ik.startswith("img_") else "sticker"
        return "image"

    @property
    def resolved_key(self) -> str:
        if self.resolved_msg_type == "sticker":
            return (self.file_key or self.image_key or "").strip()
        return (self.image_key or self.file_key or "").strip()

    @property
    def has_live_key(self) -> bool:
        return bool(self.resolved_key)


@dataclass(slots=True)
class MentionTriggerConfig:
    enabled: bool = True
    allowed_chat_ids: list[str] = field(default_factory=list)
    allow_dm: bool = False
    ignored_msg_types: list[str] = field(
        default_factory=lambda: [
            "file",
            "audio",
            "interactive",
            "media",
            "share_chat",
            "share_user",
            "sticker",
            "system",
        ]
    )


@dataclass(slots=True)
class EchoTriggerConfig:
    enabled: bool = True
    window_size: int = 5
    threshold: int = 3


@dataclass(slots=True)
class HotReactionTriggerConfig:
    enabled: bool = True
    threshold: int = 10
    poll_interval_seconds: float = 30.0
    zero_stop_minutes: float = 10.0
    max_watch_minutes: float = 60.0


@dataclass(slots=True)
class TriggersConfig:
    mention: MentionTriggerConfig = field(default_factory=MentionTriggerConfig)
    echo: EchoTriggerConfig = field(default_factory=EchoTriggerConfig)
    hot_reaction: HotReactionTriggerConfig = field(default_factory=HotReactionTriggerConfig)


@dataclass(slots=True)
class DedupConfig:
    text_recent_messages: int = 30
    text_recent_days: float = 7.0
    sticker_recent_messages: int = 15
    sticker_recent_days: float = 2.0
    avoid_prompt_max_lines: int = 400


@dataclass(slots=True)
class TypingDelayConfig:
    min_seconds: float = 0.6
    max_seconds: float = 2.8
    per_char_seconds: float = 0.08
    sticker_pause_min_seconds: float = 0.4
    sticker_pause_max_seconds: float = 1.2


@dataclass(slots=True)
class ContextConfig:
    max_reply_depth: int = 12
    cache_ttl_seconds: float = 300.0
    max_images: int = 3
    image_download_timeout_seconds: float = 10.0


@dataclass(slots=True)
class PersonaConfig:
    name: str
    description: str = ""
    style: str = ""
    selection_rules: list[str] = field(default_factory=list)
    candidate_weights: list[float] = field(default_factory=lambda: [6.0, 3.0, 1.0])
    max_burst: int = 3
    is_demo: bool = False
    triggers: TriggersConfig = field(default_factory=TriggersConfig)
    dedup: DedupConfig = field(default_factory=DedupConfig)
    typing_delay: TypingDelayConfig = field(default_factory=TypingDelayConfig)
    context: ContextConfig = field(default_factory=ContextConfig)


@dataclass(slots=True)
class SourcesConfig:
    author_ids: list[str] = field(default_factory=list)
    chat_ids: list[str] = field(default_factory=list)
    exclude_message_ids: list[str] = field(default_factory=list)
    blocked_words: list[str] = field(default_factory=list)
    blocked_regexes: list[str] = field(default_factory=list)
    min_length: int = 1
    max_length: int = 200


@dataclass(frozen=True, slots=True)
class CorpusManifest:
    version: int
    generated_at: str
    record_count: int
    author_ids: tuple[str, ...]
    chat_ids: tuple[str, ...]
    clean_rules_version: str
    corpus_sha256: str


@dataclass(frozen=True, slots=True)
class CorpusLock:
    version: int
    locked_at: str
    record_count: int
    author_ids: tuple[str, ...]
    chat_ids: tuple[str, ...]
    corpus_sha256: str
    manifest_sha256: str


@dataclass(slots=True)
class ProviderSpec:
    name: str
    type: Literal["openai_compat", "gemini", "anthropic", "cli_agent", "mock"]
    enabled: bool = True
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    mode: str = "api"
    command: list[str] = field(default_factory=list)
    quota_bucket: str = "default"
    timeout_seconds: float = 35.0
    max_cooldown_seconds: float = 1800.0
    supports_vision: bool = False
    temperature: float = 0.7
    max_tokens: int = 512
    enable_prompt_cache: bool = True
    extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FallbackConfig:
    enable_local_lexical: bool = True
    local_min_score: float = 0.08
    enable_random_floor: bool = True


@dataclass(slots=True)
class ProvidersConfig:
    providers: list[ProviderSpec] = field(default_factory=list)
    fallback: FallbackConfig = field(default_factory=FallbackConfig)


@dataclass(slots=True)
class ImageAttachment:
    image_key: str
    data: bytes | None = None
    mime_type: str = "image/png"
    failed: bool = False


@dataclass(slots=True)
class IncomingMessage:
    message_id: str
    chat_id: str
    chat_type: Literal["group", "p2p"]
    sender_id: str
    sender_type: Literal["user", "bot", "app"]
    is_self: bool = False
    msg_type: str = "text"
    text: str = ""
    raw_content: str = ""
    mentions: list[dict[str, Any]] = field(default_factory=list)
    is_mention_bot: bool = False
    parent_id: str | None = None
    root_id: str | None = None
    thread_id: str | None = None
    image_keys: list[str] = field(default_factory=list)
    created_at: float = 0.0


@dataclass(frozen=True, slots=True)
class ReplyItem:
    kind: Literal["text", "sticker"]
    id: str
    text: str = ""
    sticker: Sticker | None = None
    rescued_by_text: bool = False


@dataclass(slots=True)
class ReplyCandidate:
    rank: int
    items: list[ReplyItem] = field(default_factory=list)
    truncated: bool = False
    dropped_lines: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SelectionTrace:
    trigger_type: str
    provider_name: str
    provider_tier: int
    raw_output: str
    parsed_candidates: list[ReplyCandidate] = field(default_factory=list)
    surviving_candidates: list[ReplyCandidate] = field(default_factory=list)
    filtered_reasons: list[str] = field(default_factory=list)
    selected_candidate: ReplyCandidate | None = None
    selected_items: list[ReplyItem] = field(default_factory=list)
    used_prefix_rescue: bool = False
    prompt_token_estimate: int = 0
    static_prefix_token_estimate: int = 0
    dynamic_suffix_token_estimate: int = 0
    latency_ms: float = 0.0
    fallback_events: list[str] = field(default_factory=list)
