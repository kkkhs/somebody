"""Sticker directory scanner and vision-model / stub-only labeling helper."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import yaml

from somebody.config import load_providers_config, load_stickers
from somebody.models import ImageAttachment, Sticker
from somebody.prompt.builder import BuiltPrompt
from somebody.providers.base import ProviderRequest
from somebody.providers.chain import create_provider

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


@dataclass(slots=True)
class StickerLabelResult:
    stickers_file: Path
    total_stickers: int
    added_count: int
    labeled_with_vision: int


def _mime_for_path(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".gif":
        return "image/gif"
    if ext == ".webp":
        return "image/webp"
    return "image/png"


async def _describe_image_with_vision(
    provider_name: str | None,
    providers_file: Path | None,
    image_path: Path,
) -> str:
    cfg = load_providers_config(providers_file)
    candidates = [p for p in cfg.providers if p.enabled and p.supports_vision]
    if provider_name:
        candidates = [p for p in cfg.providers if p.name == provider_name]
    if not candidates:
        raise ValueError(
            "No vision-capable provider found in providers config; pass --stub-only or configure a vision provider."
        )
    spec = candidates[0]
    provider = create_provider(spec)
    prompt = BuiltPrompt(
        static_prefix=(
            "你是表情包标注助手。请用一句简短中文（10-25字）描述这张群聊表情包的画面与情绪，"
            "直接输出说明文字，不要带前缀或标点符号以外的多余解释。"
        ),
        dynamic_suffix="请描述这张表情包表达的情绪和适用群聊场景：",
        static_token_estimate=40,
        dynamic_token_estimate=16,
    )
    attachment = ImageAttachment(
        image_key=image_path.name,
        data=image_path.read_bytes(),
        mime_type=_mime_for_path(image_path),
        failed=False,
    )
    resp = await provider.generate(ProviderRequest(prompt=prompt, images=[attachment]))
    return resp.text.strip().splitlines()[0].strip()


def label_stickers(
    data_dir: Path,
    images_dir: Path,
    *,
    providers_file: Path | None = None,
    provider_name: str | None = None,
    stub_only: bool = False,
) -> StickerLabelResult:
    """Scan local sticker images and append/update stickers.yaml with E1..En entries."""
    if not images_dir.is_dir():
        raise FileNotFoundError(f"Sticker images directory not found: {images_dir}")

    data_dir.mkdir(parents=True, exist_ok=True)
    stickers_path = data_dir / "stickers.yaml"
    existing: list[Sticker] = load_stickers(data_dir) if stickers_path.is_file() else []

    existing_paths = {s.local_path for s in existing if s.local_path}
    next_num = 1
    for s in existing:
        try:
            num = int(s.id[1:])
            next_num = max(next_num, num + 1)
        except ValueError:
            pass

    image_files = sorted(
        p for p in images_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_EXTS
    )

    added = 0
    vision_labeled = 0
    updated = list(existing)

    for img_path in image_files:
        rel_str = str(img_path)
        if rel_str in existing_paths or img_path.name in existing_paths:
            continue
        sid = f"E{next_num}"
        next_num += 1
        if stub_only:
            desc = f"TODO: 描述表情包 {img_path.stem} 的画面与情绪"
        else:
            desc = asyncio.run(_describe_image_with_vision(provider_name, providers_file, img_path))
            vision_labeled += 1
        updated.append(
            Sticker(
                id=sid,
                image_key="",
                description=desc,
                local_path=rel_str,
            )
        )
        added += 1

    payload = {
        "stickers": [
            {
                "id": s.id,
                **({"image_key": s.image_key} if (s.image_key or not s.file_key) else {}),
                **({"file_key": s.file_key} if s.file_key else {}),
                **({"msg_type": s.msg_type} if s.msg_type != "auto" else {}),
                "description": s.description,
                **({"local_path": s.local_path} if s.local_path else {}),
            }
            for s in updated
        ]
    }
    stickers_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return StickerLabelResult(
        stickers_file=stickers_path,
        total_stickers=len(updated),
        added_count=added,
        labeled_with_vision=vision_labeled,
    )
