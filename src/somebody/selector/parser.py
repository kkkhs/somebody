"""Candidate parser with ID + text double-check verification, text rescue, and bad-line truncation."""

from __future__ import annotations

import re
import unicodedata

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import ReplyCandidate, ReplyItem, Sticker

# Candidate header: 回复1： / 回复 2: / **回复3：** / 候选1：
_CANDIDATE_HEADER_RE = re.compile(
    r"^\s*(?:[#>*\-\s]*)(?:\*{1,2})?(?:回复|候选)\s*([1-3])\s*(?:\*{1,2})?\s*[:：]\s*(.*)$"
)
# Item line: optional bullet, then numeric ID or E-sticker ID, colon, text
_ITEM_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*{1,2})?([Ee][1-9][0-9]*|[1-9][0-9]*)\s*(?:\*{1,2})?\s*[:：]\s*(.+?)\s*$"
)
_PUNCT_AND_SPACE_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def normalize_for_compare(text: str) -> str:
    """Normalize text for fuzzy double-check: NFKC full/half-width, lowercase, strip punctuation & spaces."""
    nfkc = unicodedata.normalize("NFKC", text or "").lower()
    return _PUNCT_AND_SPACE_RE.sub("", nfkc)


def _levenshtein_bounded(a: str, b: str, max_dist: int = 2) -> int:
    """Compute Levenshtein edit distance early-exiting when exceeding max_dist."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if la == 0:
        return lb
    if lb == 0:
        return la

    prev = list(range(lb + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i] + [0] * lb
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[lb]


def texts_substantially_match(corpus_text: str, model_text: str) -> bool:
    """Check whether model_text substantially matches corpus_text.

    Tolerates full/half-width differences, punctuation differences, minor 1-2 char typos,
    or prefix truncation (e.g. model truncated a longer sentence with '...').
    """
    c_norm = normalize_for_compare(corpus_text)
    m_norm = normalize_for_compare(model_text)
    if not c_norm or not m_norm:
        return False
    if c_norm == m_norm:
        return True

    # Minor 1-2 char typo tolerance (tighter on very short utterances to avoid false positives)
    allowed_dist = 1 if min(len(c_norm), len(m_norm)) <= 3 else 2
    if _levenshtein_bounded(c_norm, m_norm, max_dist=allowed_dist) <= allowed_dist:
        return True

    # Prefix truncation tolerance (e.g. model output truncated suffix with ellipsis)
    min_prefix_len = max(3, int(len(c_norm) * 0.5))
    if len(m_norm) >= min_prefix_len and c_norm.startswith(m_norm):
        return True

    return False


class CandidateParser:
    """Parses model output into double-checked ReplyCandidates strictly bound to VerifiedCorpus & Stickers."""

    def __init__(
        self,
        corpus: VerifiedCorpus,
        stickers: list[Sticker] | None = None,
        max_burst: int = 3,
    ) -> None:
        self.corpus = corpus
        self.stickers_by_id: dict[str, Sticker] = {s.id.upper(): s for s in (stickers or [])}
        self.max_burst = max_burst
        # Precompute normalized lookup for fast text rescue
        self._norm_to_ids: dict[str, list[int]] = {}
        self._id_to_norm: dict[int, str] = {}
        for u in corpus.utterances:
            norm = normalize_for_compare(u.text)
            self._id_to_norm[u.id] = norm
            if norm:
                self._norm_to_ids.setdefault(norm, []).append(u.id)

    def _rescue_by_text(self, model_text: str) -> int | None:
        """Attempt to locate the real corpus utterance ID when the model misquoted the numeric ID."""
        m_norm = normalize_for_compare(model_text)
        if not m_norm:
            return None

        # Exact normalized match first
        exact_ids = self._norm_to_ids.get(m_norm)
        if exact_ids:
            return exact_ids[0]

        # Bounded fuzzy match (pick smallest edit distance, or prefix match)
        best_id: int | None = None
        best_score: tuple[int, int] = (999, 999)
        for u in self.corpus.utterances:
            c_norm = self._id_to_norm.get(u.id, "")
            if not c_norm:
                continue
            allowed_dist = 1 if min(len(c_norm), len(m_norm)) <= 3 else 2
            dist = _levenshtein_bounded(c_norm, m_norm, max_dist=allowed_dist)
            if dist <= allowed_dist:
                score = (dist, abs(len(c_norm) - len(m_norm)))
                if score < best_score:
                    best_score = score
                    best_id = u.id
            else:
                min_prefix_len = max(4, int(len(c_norm) * 0.6))
                if len(m_norm) >= min_prefix_len and c_norm.startswith(m_norm):
                    score = (3, len(c_norm) - len(m_norm))
                    if score < best_score:
                        best_score = score
                        best_id = u.id
        return best_id

    def parse(self, raw_output: str) -> list[ReplyCandidate]:
        """Parse 回复1：/回复2：/回复3： sections and apply strict double-check & truncation rules."""
        blocks: dict[int, list[str]] = {}
        current_rank: int | None = None

        for raw_line in (raw_output or "").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("```"):
                continue
            header_match = _CANDIDATE_HEADER_RE.match(line)
            if header_match:
                current_rank = int(header_match.group(1))
                blocks.setdefault(current_rank, [])
                remainder = header_match.group(2).strip()
                if remainder:
                    blocks[current_rank].append(remainder)
                continue
            if current_rank is not None:
                blocks[current_rank].append(line)

        # Fallback: if model omitted 回复1： headers completely but returned valid `id: text` lines, treat as rank 1
        if not blocks:
            fallback_lines = [ln.strip() for ln in (raw_output or "").splitlines() if _ITEM_LINE_RE.match(ln.strip())]
            if fallback_lines:
                blocks[1] = fallback_lines

        candidates: list[ReplyCandidate] = []
        for rank in sorted(blocks.keys()):
            cand = self._verify_candidate_lines(rank, blocks[rank])
            if cand.items:
                candidates.append(cand)
        return candidates

    def _verify_candidate_lines(self, rank: int, lines: list[str]) -> ReplyCandidate:
        items: list[ReplyItem] = []
        dropped: list[str] = []
        truncated = False
        text_count = 0
        sticker_count = 0

        for line in lines:
            m = _ITEM_LINE_RE.match(line)
            if not m:
                # Non-conforming line invalidates the remainder of this candidate
                dropped.append(line)
                truncated = True
                break

            raw_id = m.group(1).upper()
            raw_text = m.group(2).strip()

            if raw_id.startswith("E"):
                sticker = self.stickers_by_id.get(raw_id)
                if sticker is None or sticker_count >= 1:
                    dropped.append(line)
                    truncated = True
                    break
                items.append(
                    ReplyItem(
                        kind="sticker",
                        id=sticker.id,
                        text=sticker.description,
                        sticker=sticker,
                    )
                )
                sticker_count += 1
                continue

            # Text utterance double-check
            if text_count >= self.max_burst:
                # Respect configured burst limit without invalidating earlier valid lines
                break

            uid = int(raw_id)
            utterance = self.corpus.get(uid)
            if utterance is not None and texts_substantially_match(utterance.text, raw_text):
                # Rule 1: ID + text agree (modulo minor typos/punctuation/prefix) -> adopt EXACT corpus text
                items.append(ReplyItem(kind="text", id=str(utterance.id), text=utterance.text, rescued_by_text=False))
                text_count += 1
                continue

            # Rule 2: ID mismatched -> attempt rescue by verbatim/fuzzy text lookup
            rescued_id = self._rescue_by_text(raw_text)
            if rescued_id is not None:
                rescued_u = self.corpus.get(rescued_id)
                assert rescued_u is not None
                items.append(ReplyItem(kind="text", id=str(rescued_u.id), text=rescued_u.text, rescued_by_text=True))
                text_count += 1
                continue

            # Rule 3: Neither matches -> drop this line AND truncate candidate before this line
            dropped.append(line)
            truncated = True
            break

        return ReplyCandidate(rank=rank, items=items, truncated=truncated, dropped_lines=dropped)
