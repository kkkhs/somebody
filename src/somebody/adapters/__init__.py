"""IM Adapter abstractions and Feishu/Lark WebSocket implementation."""

from somebody.adapters.base import (
    IMAdapter,
    InMemoryAdapter,
    MessageCallback,
    ProvenanceViolationError,
    ReactionCallback,
    RecordedOutbound,
    contains_feishu_at_syntax,
)
from somebody.adapters.feishu import FeishuAdapter

__all__ = [
    "FeishuAdapter",
    "IMAdapter",
    "InMemoryAdapter",
    "MessageCallback",
    "ProvenanceViolationError",
    "ReactionCallback",
    "RecordedOutbound",
    "contains_feishu_at_syntax",
]
