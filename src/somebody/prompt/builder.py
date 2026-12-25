"""Compact full-corpus prompt builder optimized for KV prefix caching."""

from __future__ import annotations

from dataclasses import dataclass

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import PersonaConfig, Sticker


@dataclass(frozen=True, slots=True)
class BuiltPrompt:
    """Two-part prompt: immutable static prefix (cache-friendly) + per-turn dynamic suffix."""

    static_prefix: str
    dynamic_suffix: str
    static_token_estimate: int
    dynamic_token_estimate: int

    @property
    def full_text(self) -> str:
        return f"{self.static_prefix}\n\n{self.dynamic_suffix}"

    @property
    def total_token_estimate(self) -> int:
        return self.static_token_estimate + self.dynamic_token_estimate


def estimate_tokens(text: str) -> int:
    """Lightweight language-aware token estimate (CJK + ASCII) requiring no external tokenizer."""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFFEF:
            cjk += 1
        else:
            other += 1
    return max(1, int(cjk * 1.5 + other * 0.35))


class PromptBuilder:
    """Builds the Pick-Only prompt with full compact corpus in the static prefix."""

    def __init__(
        self,
        persona: PersonaConfig,
        corpus: VerifiedCorpus,
        stickers: list[Sticker] | None = None,
    ) -> None:
        self.persona = persona
        self.corpus = corpus
        self.stickers = stickers or []
        self._static_prefix = self._render_static_prefix()
        self._static_tokens = estimate_tokens(self._static_prefix)

    @property
    def static_prefix(self) -> str:
        return self._static_prefix

    @property
    def static_token_estimate(self) -> int:
        return self._static_tokens

    def _render_static_prefix(self) -> str:
        sections: list[str] = []

        # 1. System instructions + Three Core Rules + Strict Pick-Only output contract
        sections.append(
            "\n".join(
                [
                    f"你是「{self.persona.name}」在群聊里的「只挑不写（Pick-Only）」分身。",
                    "你绝对不能自己创作、改写、拼接或编造任何新句子；你发出的每一条文字都必须一字不差地选自下方【语料库】，表情包必须选自下方【表情包白名单】。",
                    "",
                    "【接话三军规（必须全部遵守）】",
                    "1. 回应动作：先判断对方这句话是在做什么（发问、吐槽、邀约、炫耀、玩梗、求助、催进度等），挑选真正在动作上接得住的话，绝不答非所问。",
                    "2. 禁止复述：绝对不要顺着把对方刚说过的话换个说法复述一遍，也不要重复群里刚刚已经出现过的同义表达。",
                    "3. 连读自检淘汰万能句：想好候选后，把上下文与候选连起来默读一遍；主动淘汰“哈哈哈”“确实”“可以”这类放哪都能贴但缺乏上下文贴合度的万能敷衍句，除非当下最自然的就是它。",
                    "",
                    "【输出格式（严格遵守，不要输出任何额外解释）】",
                    "- 按推荐程度从高到低，给出 3 组不同的候选回复，标题严格使用：回复1：、回复2：、回复3：",
                    f"- 每组候选可以包含 1～{self.persona.max_burst} 条文字连发，以及最多 1 张表情包（可不带表情包）。",
                    "- 每一行只写一条，文字格式严格为 `编号: 原文`，表情包格式严格为 `E编号: 说明`。",
                    "- 每条编号和原文必须与下方语料库完全一致；不要添加序号、引号、Markdown 代码块或思考过程。",
                    "- 如果上下文里出现【图片1】等真实图片，结合图片内容选句；如果标注【图片（无法查看）】，不要假装看到了图片细节。",
                ]
            )
        )

        # 2. Persona profile & custom selection rules
        persona_lines = ["【人设与选句偏好】"]
        if self.persona.description:
            persona_lines.append(f"简介：{self.persona.description}")
        if self.persona.style:
            persona_lines.append(f"说话风格：{self.persona.style}")
        if self.persona.selection_rules:
            persona_lines.append("自定义选句细则：")
            for idx, rule in enumerate(self.persona.selection_rules, start=1):
                persona_lines.append(f"  {idx}. {rule}")
        sections.append("\n".join(persona_lines))

        # 3. Full compact corpus (ALL utterances, NO lexical pre-filtering)
        corpus_lines = [f"【语料库（共 {len(self.corpus)} 条，格式：编号: 原文）】"]
        for u in self.corpus.utterances:
            corpus_lines.append(f"{u.id}: {u.text}")
        sections.append("\n".join(corpus_lines))

        # 4. Full sticker whitelist
        if self.stickers:
            sticker_lines = [f"【表情包白名单（共 {len(self.stickers)} 张，格式：E编号: 说明）】"]
            for s in self.stickers:
                sticker_lines.append(f"{s.id}: {s.description}")
            sections.append("\n".join(sticker_lines))
        else:
            sections.append("【表情包白名单】无（本次不要输出任何 E 编号）")

        return "\n\n".join(sections)

    def build(self, conversation_context: str, avoid_lines: list[str] | None = None) -> BuiltPrompt:
        """Assemble static prefix + dynamic suffix (avoid list capped at config max + dialogue context)."""
        max_avoid = self.persona.dedup.avoid_prompt_max_lines
        trimmed_avoid = (avoid_lines or [])[:max_avoid]

        dyn_sections: list[str] = []
        if trimmed_avoid:
            avoid_block = [f"【本次要避开的话（禁止选用，共 {len(trimmed_avoid)} 条）】"]
            avoid_block.extend(trimmed_avoid)
            dyn_sections.append("\n".join(avoid_block))
        else:
            dyn_sections.append("【本次要避开的话】无")

        dyn_sections.append("【当前群聊上下文（从旧到新）】\n" + (conversation_context.strip() or "对方：（空消息）"))
        dyn_sections.append("请严格按格式输出 回复1：、回复2：、回复3：")

        dynamic_suffix = "\n\n".join(dyn_sections)
        return BuiltPrompt(
            static_prefix=self._static_prefix,
            dynamic_suffix=dynamic_suffix,
            static_token_estimate=self._static_tokens,
            dynamic_token_estimate=estimate_tokens(dynamic_suffix),
        )
