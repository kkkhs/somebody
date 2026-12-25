"""Structured JSONL audit logger and operational statistics aggregator."""

from __future__ import annotations

import json
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from somebody.models import ReplyItem, SelectionTrace


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (p / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


class AuditLogger:
    """Appends structured JSONL audit events for observability, stats, and startup dedup replay."""

    def __init__(self, audit_path: Path | None) -> None:
        self.audit_path = audit_path
        if self.audit_path is not None:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)

    def write_event(self, event: str, payload: dict[str, Any]) -> None:
        if self.audit_path is None:
            return
        record = {"timestamp": time.time(), "event": event, **payload}
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def log_reply_sent(
        self,
        *,
        chat_id: str,
        trigger_message_id: str,
        trace: SelectionTrace,
        sent_items: list[ReplyItem],
    ) -> None:
        parsed_count = len(trace.parsed_candidates)
        surviving_count = len(trace.surviving_candidates)
        filtered_count = max(0, parsed_count - surviving_count)
        self.write_event(
            "reply_sent",
            {
                "chat_id": chat_id,
                "trigger_message_id": trigger_message_id,
                "trigger_type": trace.trigger_type,
                "provider_name": trace.provider_name,
                "provider_tier": trace.provider_tier,
                "latency_ms": round(trace.latency_ms, 2),
                "prompt_tokens": trace.prompt_token_estimate,
                "parsed_candidates": parsed_count,
                "surviving_candidates": surviving_count,
                "filtered_candidates": filtered_count,
                "selected_rank": trace.selected_candidate.rank if trace.selected_candidate else 0,
                "used_prefix_rescue": trace.used_prefix_rescue,
                "fallback_events": list(trace.fallback_events),
                "sent_items": [
                    {"kind": it.kind, "id": it.id, "text": it.text}
                    for it in sent_items
                ],
            },
        )

    def log_echo_sent(self, *, chat_id: str, trigger_message_id: str, text: str) -> None:
        self.write_event(
            "echo_sent",
            {
                "chat_id": chat_id,
                "trigger_message_id": trigger_message_id,
                "trigger_type": "echo",
                "provider_name": "echo",
                "provider_tier": 0,
                "latency_ms": 0.0,
                "echo_text": text,
            },
        )


@dataclass(slots=True)
class AuditStats:
    total_events: int = 0
    reply_events: int = 0
    echo_events: int = 0
    trigger_distribution: dict[str, int] = field(default_factory=dict)
    latency_p50_ms: float = 0.0
    latency_p90_ms: float = 0.0
    provider_hits: dict[str, int] = field(default_factory=dict)
    fallback_rate: float = 0.0
    candidate_filter_rate: float = 0.0
    rank_distribution: dict[int, int] = field(default_factory=dict)
    recent_records: list[dict[str, Any]] = field(default_factory=list)


def compute_audit_stats(audit_path: Path, recent_limit: int = 10) -> AuditStats:
    """Parse audit.jsonl and aggregate trigger, latency, provider, fallback, filter, and rank stats."""
    if not audit_path.is_file():
        return AuditStats()

    triggers: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    ranks: Counter[int] = Counter()
    latencies: list[float] = []
    total_parsed = 0
    total_filtered = 0
    fallback_hits = 0
    reply_events = 0
    echo_events = 0
    records: list[dict[str, Any]] = []

    for line in audit_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            rec = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        records.append(rec)
        event = rec.get("event")
        if event == "reply_sent":
            reply_events += 1
            trig = str(rec.get("trigger_type") or "unknown")
            triggers[trig] += 1
            pname = str(rec.get("provider_name") or "unknown")
            providers[pname] += 1
            tier = int(rec.get("provider_tier") or 0)
            if tier > 1 or pname in ("local_lexical", "random_floor"):
                fallback_hits += 1
            lat = float(rec.get("latency_ms") or 0.0)
            latencies.append(lat)
            parsed = int(rec.get("parsed_candidates") or 0)
            filtered = int(rec.get("filtered_candidates") or 0)
            total_parsed += parsed
            total_filtered += filtered
            rank = int(rec.get("selected_rank") or 0)
            if rank > 0:
                ranks[rank] += 1
        elif event == "echo_sent":
            echo_events += 1
            triggers["echo"] += 1

    return AuditStats(
        total_events=len(records),
        reply_events=reply_events,
        echo_events=echo_events,
        trigger_distribution=dict(triggers),
        latency_p50_ms=round(_percentile(latencies, 50.0), 2),
        latency_p90_ms=round(_percentile(latencies, 90.0), 2),
        provider_hits=dict(providers),
        fallback_rate=round(fallback_hits / reply_events, 4) if reply_events else 0.0,
        candidate_filter_rate=round(total_filtered / total_parsed, 4) if total_parsed else 0.0,
        rank_distribution=dict(sorted(ranks.items())),
        recent_records=records[-recent_limit:],
    )
