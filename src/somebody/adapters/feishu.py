"""Official Feishu/Lark WebSocket long-connection adapter with dual-thread receive/work isolation."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any

import lark_oapi as lark
import lark_oapi.ws.client as lark_ws_client
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    GetMessageRequest,
    GetMessageResourceRequest,
    ListMessageReactionRequest,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

from somebody.adapters.base import IMAdapter, MessageCallback, ReactionCallback
from somebody.models import IncomingMessage

logger = logging.getLogger(__name__)


def _parse_feishu_text_and_images(msg_type: str, raw_content: str) -> tuple[str, list[str]]:
    """Parse Feishu text/post/image JSON content into (plain_text, image_keys)."""
    if not raw_content:
        return "", []
    try:
        data = json.loads(raw_content)
    except json.JSONDecodeError:
        return raw_content if msg_type == "text" else "", []
    if not isinstance(data, dict):
        return "", []

    if msg_type == "text":
        return str(data.get("text") or ""), []

    if msg_type == "image":
        key = str(data.get("image_key") or "").strip()
        return "", ([key] if key else [])

    if msg_type == "post":
        post_obj = data
        if "content" not in post_obj:
            for v in post_obj.values():
                if isinstance(v, dict) and "content" in v:
                    post_obj = v
                    break
        texts: list[str] = []
        img_keys: list[str] = []
        title = post_obj.get("title")
        if isinstance(title, str) and title.strip():
            texts.append(title.strip())
        rows = post_obj.get("content")
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, list):
                    continue
                row_txt: list[str] = []
                for elem in row:
                    if not isinstance(elem, dict):
                        continue
                    tag = elem.get("tag")
                    if tag == "text" and isinstance(elem.get("text"), str):
                        row_txt.append(elem["text"])
                    elif tag == "img" and isinstance(elem.get("image_key"), str):
                        img_keys.append(elem["image_key"])
                if row_txt:
                    texts.append("".join(row_txt))
        return "\n".join(texts), img_keys

    return "", []


def _detect_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _resolve_feishu_domain(domain: str) -> str:
    raw = (domain or "").strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw.rstrip("/")
    if raw.lower() == "lark":
        return lark.LARK_DOMAIN
    return lark.FEISHU_DOMAIN


def _noop_event(_data: Any) -> None:
    return None


class FeishuAdapter(IMAdapter):
    """Feishu/Lark WebSocket adapter isolating the receiver thread from the async worker loop."""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        *,
        domain: str = "feishu",
        bot_open_id: str = "",
        bot_name: str = "",
    ) -> None:
        super().__init__()
        if not app_id or not app_secret:
            raise ValueError("FeishuAdapter requires non-empty app_id and app_secret")
        self.app_id = app_id
        self.app_secret = app_secret
        self.bot_open_id = bot_open_id
        self.bot_name = bot_name
        self._domain_url = _resolve_feishu_domain(domain)
        self._api_client = (
            lark.Client.builder()
            .app_id(app_id)
            .app_secret(app_secret)
            .domain(self._domain_url)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        self._worker_loop: asyncio.AbstractEventLoop | None = None
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._receiver_thread: threading.Thread | None = None
        self._on_message: MessageCallback | None = None
        self._on_reaction: ReactionCallback | None = None
        self._stop_event = threading.Event()
        self._active_tasks: set[asyncio.Task[Any]] = set()

    def _dispatch_to_worker(self, coro: Any) -> None:
        """Thread-safe instant handoff from receiver thread to worker asyncio loop (ms ACK)."""
        loop = self._worker_loop
        if loop is None or loop.is_closed():
            coro.close()
            return

        def _schedule() -> None:
            task = loop.create_task(coro)
            self._active_tasks.add(task)
            task.add_done_callback(self._active_tasks.discard)

        loop.call_soon_threadsafe(_schedule)

    def _is_mention_of_bot(self, mentions: list[dict[str, Any]]) -> bool:
        bot_name_lower = self.bot_name.strip().lower()
        for m in mentions:
            if self.bot_open_id and m.get("open_id") == self.bot_open_id:
                return True
            if bot_name_lower and str(m.get("name") or "").strip().lower() == bot_name_lower:
                return True
            # Feishu app mentions often carry tenant_key or empty open_id when only bot is mentioned
            if m.get("id_type") == "app_id" and m.get("id") == self.app_id:
                return True
        return False

    def _handle_ws_message_event(self, data: Any) -> None:
        """Runs inside the receiver thread: parse minimally & dispatch immediately so ACK returns in <1ms."""
        if self._stop_event.is_set() or self._on_message is None:
            return
        try:
            event = data.event
            msg = event.message
            sender = event.sender
            raw_content = getattr(msg, "content", "") or ""
            msg_type = str(getattr(msg, "message_type", "text") or "text")
            text, image_keys = _parse_feishu_text_and_images(msg_type, raw_content)

            mentions_out: list[dict[str, Any]] = []
            for m in getattr(msg, "mentions", None) or []:
                m_id = getattr(m, "id", None)
                mentions_out.append(
                    {
                        "key": getattr(m, "key", "") or "",
                        "name": getattr(m, "name", "") or "",
                        "open_id": getattr(m_id, "open_id", "") if m_id else "",
                        "user_id": getattr(m_id, "user_id", "") if m_id else "",
                    }
                )

            sender_id_obj = getattr(sender, "sender_id", None)
            sender_open_id = getattr(sender_id_obj, "open_id", "") if sender_id_obj else ""
            sender_type_raw = str(getattr(sender, "sender_type", "user") or "user").lower()
            sender_type = "user" if sender_type_raw == "user" else ("app" if sender_type_raw == "app" else "bot")
            is_self = bool(self.bot_open_id and sender_open_id == self.bot_open_id)

            chat_type_raw = str(getattr(msg, "chat_type", "group") or "group").lower()
            chat_type = "p2p" if chat_type_raw == "p2p" else "group"
            create_time_ms = int(getattr(msg, "create_time", 0) or 0)
            created_at = create_time_ms / 1000.0 if create_time_ms > 0 else time.time()

            incoming = IncomingMessage(
                message_id=str(getattr(msg, "message_id", "") or ""),
                chat_id=str(getattr(msg, "chat_id", "") or ""),
                chat_type=chat_type,  # type: ignore[arg-type]
                sender_id=str(sender_open_id),
                sender_type=sender_type,  # type: ignore[arg-type]
                is_self=is_self,
                msg_type=msg_type,
                text=text,
                raw_content=raw_content,
                mentions=mentions_out,
                is_mention_bot=self._is_mention_of_bot(mentions_out),
                parent_id=getattr(msg, "parent_id", None) or None,
                root_id=getattr(msg, "root_id", None) or None,
                thread_id=getattr(msg, "thread_id", None) or None,
                image_keys=image_keys,
                created_at=created_at,
            )
            self._dispatch_to_worker(self._on_message(incoming))
        except Exception:
            logger.exception("Error parsing incoming Feishu message event")

    def _handle_ws_reaction_event(self, data: Any) -> None:
        """Runs inside the receiver thread: hand reaction-created event to worker loop immediately."""
        if self._stop_event.is_set() or self._on_reaction is None:
            return
        try:
            event = data.event
            message_id = str(getattr(event, "message_id", "") or "")
            chat_id = str(getattr(event, "chat_id", "") or "")
            rt = getattr(event, "reaction_type", None)
            emoji = str(getattr(rt, "emoji_type", "") or "") if rt else ""
            if message_id:
                self._dispatch_to_worker(self._on_reaction(message_id, chat_id, emoji))
        except Exception:
            logger.exception("Error parsing incoming Feishu reaction event")

    def _run_ws_receiver_thread(self) -> None:
        ws_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(ws_loop)
        self._ws_loop = ws_loop
        # Bind lark_oapi.ws.client's module loop to this dedicated receiver thread's loop
        lark_ws_client.loop = ws_loop

        event_handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._handle_ws_message_event)
            .register_p2_im_message_reaction_created_v1(self._handle_ws_reaction_event)
            .register_p2_im_message_reaction_deleted_v1(_noop_event)
            .register_p2_im_message_recalled_v1(_noop_event)
            .register_p2_im_message_message_read_v1(_noop_event)
            .register_p2_im_chat_member_bot_added_v1(_noop_event)
            .register_p2_im_chat_member_bot_deleted_v1(_noop_event)
            .register_p2_customized_event("im.message.updated_v1", _noop_event)
            .build()
        )
        ws_client = lark.ws.Client(
            app_id=self.app_id,
            app_secret=self.app_secret,
            event_handler=event_handler,
            domain=self._domain_url,
            log_level=lark.LogLevel.INFO,
            auto_reconnect=True,
        )
        try:
            ws_client.start()
        except Exception:
            if not self._stop_event.is_set():
                logger.exception("Feishu WebSocket receiver loop terminated unexpectedly")
        finally:
            try:
                ws_loop.close()
            except Exception:
                pass

    async def start(
        self,
        on_message: MessageCallback,
        on_reaction: ReactionCallback | None = None,
    ) -> None:
        self._worker_loop = asyncio.get_running_loop()
        self._on_message = on_message
        self._on_reaction = on_reaction
        self._stop_event.clear()
        self._receiver_thread = threading.Thread(
            target=self._run_ws_receiver_thread,
            name="feishu-ws-receiver",
            daemon=True,
        )
        self._receiver_thread.start()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._ws_loop is not None and not self._ws_loop.is_closed():
            self._ws_loop.call_soon_threadsafe(self._ws_loop.stop)
        if self._receiver_thread is not None and self._receiver_thread.is_alive():
            self._receiver_thread.join(timeout=3.0)

    def _send_message_sync(
        self,
        chat_id: str,
        msg_type: str,
        content_json: str,
        reply_to_message_id: str | None,
        reply_in_thread: bool,
    ) -> str:
        if reply_to_message_id:
            body = (
                ReplyMessageRequestBody.builder()
                .msg_type(msg_type)
                .content(content_json)
                .reply_in_thread(reply_in_thread)
                .build()
            )
            req = (
                ReplyMessageRequest.builder()
                .message_id(reply_to_message_id)
                .request_body(body)
                .build()
            )
            resp = self._api_client.im.v1.message.reply(req)
        else:
            body = (
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type(msg_type)
                .content(content_json)
                .build()
            )
            req = (
                CreateMessageRequest.builder()
                .receive_id_type("chat_id")
                .request_body(body)
                .build()
            )
            resp = self._api_client.im.v1.message.create(req)

        if not resp.success():
            raise RuntimeError(f"Feishu send failed: code={resp.code} msg={resp.msg}")
        return str(getattr(resp.data, "message_id", "") or "")

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        reply_to_message_id: str | None = None,
        reply_in_thread: bool = False,
        is_echo: bool = False,
    ) -> str:
        # Final pre-send corpus lock provenance check (or <at> check for echo)
        self.assert_text_send_allowed(text, is_echo=is_echo)
        payload = json.dumps({"text": text}, ensure_ascii=False)
        return await asyncio.to_thread(
            self._send_message_sync,
            chat_id,
            "text",
            payload,
            reply_to_message_id,
            reply_in_thread,
        )

    async def send_sticker(
        self,
        chat_id: str,
        sticker_id: str,
        *,
        reply_to_message_id: str | None = None,
        reply_in_thread: bool = False,
    ) -> str:
        # Final pre-send sticker whitelist + non-empty image_key/file_key check
        sticker = self.assert_sticker_send_allowed(sticker_id, require_image_key=True)
        msg_type = sticker.resolved_msg_type
        key = sticker.resolved_key
        if msg_type == "sticker":
            payload = json.dumps({"file_key": key}, ensure_ascii=False)
        else:
            payload = json.dumps({"image_key": key}, ensure_ascii=False)
        return await asyncio.to_thread(
            self._send_message_sync,
            chat_id,
            msg_type,
            payload,
            reply_to_message_id,
            reply_in_thread,
        )

    def _get_message_sync(self, message_id: str) -> IncomingMessage | None:
        req = GetMessageRequest.builder().message_id(message_id).build()
        resp = self._api_client.im.v1.message.get(req)
        if not resp.success() or not resp.data or not resp.data.items:
            return None
        item = resp.data.items[0]
        body = getattr(item, "body", None)
        raw_content = str(getattr(body, "content", "") or "") if body else ""
        msg_type = str(getattr(item, "msg_type", "text") or "text")
        text, image_keys = _parse_feishu_text_and_images(msg_type, raw_content)
        sender = getattr(item, "sender", None)
        sender_id = str(getattr(sender, "id", "") or "") if sender else ""
        sender_type_raw = str(getattr(sender, "sender_type", "user") or "user").lower() if sender else "user"
        sender_type = "user" if sender_type_raw == "user" else ("app" if sender_type_raw == "app" else "bot")
        is_self = bool(
            (self.bot_open_id and sender_id == self.bot_open_id)
            or (sender_type == "app" and sender_id == self.app_id)
        )
        create_time_ms = int(getattr(item, "create_time", 0) or 0)
        return IncomingMessage(
            message_id=str(getattr(item, "message_id", message_id)),
            chat_id=str(getattr(item, "chat_id", "") or ""),
            chat_type="group",
            sender_id=sender_id,
            sender_type=sender_type,  # type: ignore[arg-type]
            is_self=is_self,
            msg_type=msg_type,
            text=text,
            raw_content=raw_content,
            parent_id=getattr(item, "parent_id", None) or None,
            root_id=getattr(item, "root_id", None) or None,
            thread_id=getattr(item, "thread_id", None) or None,
            image_keys=image_keys,
            created_at=create_time_ms / 1000.0 if create_time_ms > 0 else time.time(),
        )

    async def get_message(self, message_id: str) -> IncomingMessage | None:
        return await asyncio.to_thread(self._get_message_sync, message_id)

    def _count_reactions_sync(self, message_id: str) -> int:
        total = 0
        page_token: str | None = None
        while True:
            builder = ListMessageReactionRequest.builder().message_id(message_id).page_size(50)
            if page_token:
                builder = builder.page_token(page_token)
            resp = self._api_client.im.v1.message_reaction.list(builder.build())
            if not resp.success() or not resp.data:
                return total
            items = resp.data.items or []
            total += len(items)
            if not resp.data.has_more or not resp.data.page_token:
                break
            page_token = resp.data.page_token
        return total

    async def count_reactions(self, message_id: str) -> int:
        return await asyncio.to_thread(self._count_reactions_sync, message_id)

    def _download_image_sync(self, message_id: str, image_key: str) -> tuple[bytes, str] | None:
        req = (
            GetMessageResourceRequest.builder()
            .message_id(message_id)
            .file_key(image_key)
            .type("image")
            .build()
        )
        resp = self._api_client.im.v1.message_resource.get(req)
        if not resp.success() or resp.file is None:
            return None
        raw = resp.file.read()
        if not raw:
            return None
        return raw, _detect_mime(raw)

    async def download_image(self, message_id: str, image_key: str) -> tuple[bytes, str] | None:
        return await asyncio.to_thread(self._download_image_sync, message_id, image_key)
