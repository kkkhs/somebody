"""Configuration loading and environment variable helpers."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

from somebody.models import (
    ContextConfig,
    DedupConfig,
    EchoTriggerConfig,
    FallbackConfig,
    HotReactionTriggerConfig,
    MentionTriggerConfig,
    PersonaConfig,
    ProvidersConfig,
    ProviderSpec,
    SourcesConfig,
    Sticker,
    TriggersConfig,
    TypingDelayConfig,
)

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class ConfigError(ValueError):
    """Raised when configuration files are missing or malformed."""


def load_dotenv_file(path: Path | None = None) -> dict[str, str]:
    """Load key=value pairs from a .env file into os.environ without overwriting existing vars."""
    loaded: dict[str, str] = {}
    env_path = path or Path(".env")
    if not env_path.is_file():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


def expand_env_vars(obj: Any) -> Any:
    """Recursively expand ${VAR} and ${VAR:-default} in YAML-loaded values."""
    if isinstance(obj, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default = match.group(2) if match.group(2) is not None else ""
            val = os.environ.get(var_name)
            return val if val not in (None, "") else default

        return _ENV_PATTERN.sub(_replace, obj)
    if isinstance(obj, list):
        return [expand_env_vars(item) for item in obj]
    if isinstance(obj, dict):
        return {k: expand_env_vars(v) for k, v in obj.items()}
    return obj


def _load_yaml_dict(path: Path, required: bool = True) -> dict[str, Any]:
    if not path.is_file():
        if required:
            raise ConfigError(f"Required configuration file not found: {path}")
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"Expected YAML mapping in {path}, got {type(raw).__name__}")
    return expand_env_vars(raw)


def load_persona_config(data_dir: Path, apply_env_overrides: bool = True) -> PersonaConfig:
    """Load persona.yaml from a data directory."""
    raw = _load_yaml_dict(data_dir / "persona.yaml", required=True)
    name = str(raw.get("name", "")).strip()
    if not name:
        raise ConfigError(f"persona.yaml in {data_dir} must define a non-empty 'name'")

    weights_raw = raw.get("candidate_weights", [6.0, 3.0, 1.0])
    if not isinstance(weights_raw, list) or not weights_raw:
        raise ConfigError("persona.yaml 'candidate_weights' must be a non-empty list of numbers")
    candidate_weights = [float(w) for w in weights_raw]
    if any(w <= 0 for w in candidate_weights):
        raise ConfigError("persona.yaml 'candidate_weights' must contain positive numbers")

    max_burst = int(raw.get("max_burst", 3))
    if max_burst < 1 or max_burst > 5:
        raise ConfigError("persona.yaml 'max_burst' must be between 1 and 5")

    triggers_raw = raw.get("triggers") or {}
    mention_raw = triggers_raw.get("mention") or {}
    echo_raw = triggers_raw.get("echo") or {}
    hot_raw = triggers_raw.get("hot_reaction") or {}

    allowed_chats = [str(c).strip() for c in mention_raw.get("allowed_chat_ids", []) if str(c).strip()]
    allow_dm = bool(mention_raw.get("allow_dm", False))

    if apply_env_overrides:
        env_chats = os.environ.get("SOMEBODY_ALLOWED_CHAT_IDS", "").strip()
        if env_chats:
            allowed_chats = [c.strip() for c in env_chats.split(",") if c.strip()]
        env_dm = os.environ.get("SOMEBODY_ALLOW_DM", "").strip().lower()
        if env_dm in ("true", "1", "yes"):
            allow_dm = True
        elif env_dm in ("false", "0", "no"):
            allow_dm = False

    mention_cfg = MentionTriggerConfig(
        enabled=bool(mention_raw.get("enabled", True)),
        allowed_chat_ids=allowed_chats,
        allow_dm=allow_dm,
        ignored_msg_types=[
            str(t)
            for t in mention_raw.get(
                "ignored_msg_types",
                ["file", "audio", "interactive", "media", "share_chat", "share_user", "sticker", "system"],
            )
        ],
    )
    echo_cfg = EchoTriggerConfig(
        enabled=bool(echo_raw.get("enabled", True)),
        window_size=int(echo_raw.get("window_size", 5)),
        threshold=int(echo_raw.get("threshold", 3)),
    )
    hot_cfg = HotReactionTriggerConfig(
        enabled=bool(hot_raw.get("enabled", True)),
        threshold=int(hot_raw.get("threshold", 10)),
        poll_interval_seconds=float(hot_raw.get("poll_interval_seconds", 30.0)),
        zero_stop_minutes=float(hot_raw.get("zero_stop_minutes", 10.0)),
        max_watch_minutes=float(hot_raw.get("max_watch_minutes", 60.0)),
    )

    dedup_raw = raw.get("dedup") or {}
    dedup_cfg = DedupConfig(
        text_recent_messages=int(dedup_raw.get("text_recent_messages", 30)),
        text_recent_days=float(dedup_raw.get("text_recent_days", 7.0)),
        sticker_recent_messages=int(dedup_raw.get("sticker_recent_messages", 15)),
        sticker_recent_days=float(dedup_raw.get("sticker_recent_days", 2.0)),
        avoid_prompt_max_lines=int(dedup_raw.get("avoid_prompt_max_lines", 400)),
    )

    delay_raw = raw.get("typing_delay") or {}
    delay_cfg = TypingDelayConfig(
        min_seconds=float(delay_raw.get("min_seconds", 0.6)),
        max_seconds=float(delay_raw.get("max_seconds", 2.8)),
        per_char_seconds=float(delay_raw.get("per_char_seconds", 0.08)),
        sticker_pause_min_seconds=float(delay_raw.get("sticker_pause_min_seconds", 0.4)),
        sticker_pause_max_seconds=float(delay_raw.get("sticker_pause_max_seconds", 1.2)),
    )

    ctx_raw = raw.get("context") or {}
    ctx_cfg = ContextConfig(
        max_reply_depth=int(ctx_raw.get("max_reply_depth", 12)),
        cache_ttl_seconds=float(ctx_raw.get("cache_ttl_seconds", 300.0)),
        max_images=int(ctx_raw.get("max_images", 3)),
        image_download_timeout_seconds=float(ctx_raw.get("image_download_timeout_seconds", 10.0)),
    )

    return PersonaConfig(
        name=name,
        description=str(raw.get("description", "")).strip(),
        style=str(raw.get("style", "")).strip(),
        selection_rules=[str(r).strip() for r in raw.get("selection_rules", []) if str(r).strip()],
        candidate_weights=candidate_weights,
        max_burst=max_burst,
        is_demo=bool(raw.get("is_demo", False)),
        triggers=TriggersConfig(mention=mention_cfg, echo=echo_cfg, hot_reaction=hot_cfg),
        dedup=dedup_cfg,
        typing_delay=delay_cfg,
        context=ctx_cfg,
    )


def load_stickers(data_dir: Path) -> list[Sticker]:
    """Load stickers.yaml whitelist from a data directory."""
    path = data_dir / "stickers.yaml"
    if not path.is_file():
        return []
    raw = _load_yaml_dict(path, required=False)
    items = raw.get("stickers", [])
    if not isinstance(items, list):
        raise ConfigError(f"stickers.yaml in {data_dir} must have a 'stickers' list")

    stickers: list[Sticker] = []
    seen_ids: set[str] = set()
    id_re = re.compile(r"^E[1-9][0-9]*$")
    for entry in items:
        if not isinstance(entry, dict):
            raise ConfigError("Each sticker entry must be a mapping")
        sid = str(entry.get("id", "")).strip()
        if not id_re.match(sid):
            raise ConfigError(f"Invalid sticker id '{sid}': expected E1..En")
        if sid in seen_ids:
            raise ConfigError(f"Duplicate sticker id '{sid}' in {path}")
        seen_ids.add(sid)
        description = str(entry.get("description", "")).strip()
        if not description:
            raise ConfigError(f"Sticker '{sid}' must have a non-empty description")
        image_key = str(entry.get("image_key", "") or "").strip()
        file_key = str(entry.get("file_key", "") or "").strip()
        raw_msg_type = str(entry.get("msg_type", "auto") or "auto").strip().lower()
        if raw_msg_type not in ("auto", "image", "sticker"):
            raise ConfigError(
                f"Sticker '{sid}' has invalid msg_type '{raw_msg_type}': expected 'auto', 'image', or 'sticker'"
            )
        local_path = entry.get("local_path")
        stickers.append(
            Sticker(
                id=sid,
                image_key=image_key,
                description=description,
                local_path=str(local_path).strip() if local_path else None,
                file_key=file_key,
                msg_type=raw_msg_type,  # type: ignore[arg-type]
            )
        )
    return stickers


def load_sources_config(path: Path | None) -> SourcesConfig:
    """Load optional sources.yaml collection/exclusion rules."""
    if path is None or not path.is_file():
        return SourcesConfig()
    raw = _load_yaml_dict(path, required=False)
    return SourcesConfig(
        author_ids=[str(x).strip() for x in raw.get("author_ids", []) if str(x).strip()],
        chat_ids=[str(x).strip() for x in raw.get("chat_ids", []) if str(x).strip()],
        exclude_message_ids=[str(x).strip() for x in raw.get("exclude_message_ids", []) if str(x).strip()],
        blocked_words=[str(x).strip() for x in raw.get("blocked_words", []) if str(x).strip()],
        blocked_regexes=[str(x).strip() for x in raw.get("blocked_regexes", []) if str(x).strip()],
        min_length=int(raw.get("min_length", 1)),
        max_length=int(raw.get("max_length", 200)),
    )


def load_providers_config(path: Path | None) -> ProvidersConfig:
    """Load providers.yaml model chain and fallback settings."""
    if path is None or not path.is_file():
        return ProvidersConfig()
    raw = _load_yaml_dict(path, required=False)
    specs: list[ProviderSpec] = []
    for item in raw.get("providers", []) or []:
        if not isinstance(item, dict):
            raise ConfigError("Each provider entry must be a mapping")
        ptype = str(item.get("type", "")).strip()
        if ptype not in ("openai_compat", "gemini", "anthropic", "cli_agent", "mock"):
            raise ConfigError(f"Unsupported provider type: {ptype!r}")
        specs.append(
            ProviderSpec(
                name=str(item.get("name", ptype)).strip(),
                type=ptype,  # type: ignore[arg-type]
                enabled=bool(item.get("enabled", True)),
                model=str(item.get("model", "")).strip(),
                api_key=str(item.get("api_key", "")).strip(),
                base_url=str(item.get("base_url", "")).strip(),
                mode=str(item.get("mode", "api")).strip(),
                command=[str(c) for c in (item.get("command") or [])],
                quota_bucket=str(item.get("quota_bucket", item.get("name", "default"))).strip(),
                timeout_seconds=float(item.get("timeout_seconds", 35.0)),
                max_cooldown_seconds=float(item.get("max_cooldown_seconds", 1800.0)),
                supports_vision=bool(item.get("supports_vision", False)),
                temperature=float(item.get("temperature", 0.7)),
                max_tokens=int(item.get("max_tokens", 512)),
                enable_prompt_cache=bool(item.get("enable_prompt_cache", True)),
                extra_body=dict(item.get("extra_body") or {}),
            )
        )
    fb_raw = raw.get("fallback") or {}
    fallback = FallbackConfig(
        enable_local_lexical=bool(fb_raw.get("enable_local_lexical", True)),
        local_min_score=float(fb_raw.get("local_min_score", 0.08)),
        enable_random_floor=bool(fb_raw.get("enable_random_floor", True)),
    )
    return ProvidersConfig(providers=specs, fallback=fallback)
