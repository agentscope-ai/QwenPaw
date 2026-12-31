# -*- coding: utf-8 -*-
"""Owned iLink clients and tasks; no response buffering or host services."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
import hashlib
from itertools import chain
import json
import logging
from pathlib import Path
import random
import time

import httpx

from qwenpaw.app.channels.utils import (
    file_url_to_local_path,
    materialize_data_url,
    split_text,
)
from qwenpaw.exceptions import ChannelError
from qwenpaw.utils.io_utils import write_text_atomic_async

from .client import ILinkClient, _DEFAULT_BASE_URL, response_codes
from .errors import WeChatDeliveryError
from .messages import WeChatMessageParser

logger = logging.getLogger(__name__)

_REAUTH_HINT = (
    f" (session expired or invalidated, please re-scan the QR code "
    f"in WeChat channel settings to re-authenticate)"
)


class WeChatPlatform:
    def __init__(self, config, on_message, on_state, on_auth_required=None):
        self._config = dict(config)
        self._on_message, self._on_state = on_message, on_state
        self._on_auth_required = on_auth_required
        workspace = Path(config[f"workspace_dir"]).expanduser()
        media = config.get(f"media_dir")
        self._media_dir = Path(
            media or workspace / f"media",
        ).expanduser()
        self._roots = [self._media_dir.resolve(), workspace.resolve()]
        state_dir = workspace / f"wechat"
        self._token_file = Path(
            config.get(f"bot_token_file") or state_dir / f"wechat_bot_token",
        ).expanduser()
        self._context_file = state_dir / f"wechat_context_tokens.json"
        self._contexts = {}
        self._processed = OrderedDict()
        self._text_seen = {}
        self._parser = WeChatMessageParser(self._media_dir)
        self._client = self._poll_client = None
        self._poll_task = self._starting_task = None
        self._stopping = False
        self._typing = {}
        self._typing_users = {}
        self._tickets = {}

    def context_token(self, user):
        return self._contexts.get(user, "")

    def _load_contexts(self):
        try:
            data = json.loads(self._context_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._contexts = {
                    k: v
                    for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, str)
                }
                logger.debug(
                    f"WeChat context cache loaded: "
                    f"entries={len(self._contexts)}",
                )
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            logger.warning(
                f"WeChat context cache unreadable ({type(error).__name__})",
            )

    def _save_contexts(self):
        try:
            self._context_file.parent.mkdir(parents=True, exist_ok=True)
            self._context_file.write_text(
                json.dumps(self._contexts, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("WeChat context cache could not be saved")

    def prepare_local(self):
        """Validate WeChat local configuration without network or disk I/O."""
        base_url = str(self._config.get(f"base_url") or f"").strip()
        if base_url and not base_url.startswith((f"http://", f"https://")):
            raise ValueError(f"WECHAT_BASE_URL_INVALID")

    async def _request_login_code(self):
        delay = 2.0
        while True:
            try:
                data = await self._client.get_bot_qrcode()
            except (httpx.HTTPError, OSError) as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    status = exc.response.status_code
                    if status < 500 and status not in (408, 429):
                        raise
                wait = min(delay * random.uniform(0.85, 1.15), 60.0)
                logger.warning(
                    f"WeChat QR request failed ({type(exc).__name__}), "
                    f"retrying in {wait:.1f}s",
                )
                await self._on_state(f"disconnected")
                await asyncio.sleep(wait)
                await self._on_state(f"connecting")
                delay = min(delay * 2, 60.0)
            else:
                return data

    async def start(self):
        self.prepare_local()
        self._stopping = False
        self._starting_task = asyncio.current_task()
        token = self._config.get("bot_token") or ""
        if not token:
            try:
                token = self._token_file.read_text(encoding="utf-8").strip()
                if token:
                    logger.debug(f"WeChat bot credential loaded from storage")
            except FileNotFoundError:
                pass
            except OSError as error:
                logger.warning(
                    f"WeChat bot credential unreadable "
                    f"({type(error).__name__})",
                )
        self._load_contexts()
        self._client = ILinkClient(
            token,
            self._config.get("base_url") or _DEFAULT_BASE_URL,
        )
        login_pending = False
        try:
            await self._client.start()
            if not token:
                data = await self._request_login_code()
                login_pending = True
                code = data.get("qrcode", "")
                if not code:
                    raise ValueError("QRCODE_UNAVAILABLE")
                scan_url = data.get("qrcode_img_content", "")
                if not scan_url.startswith("http"):
                    scan_url = (
                        f"https://liteapp.weixin.qq.com/q/7GiQu1"
                        f"?qrcode={code}&bot_type=3"
                    )
                logger.info(f"WeChat login requires QR scan")
                if self._on_auth_required is not None:
                    await self._on_auth_required(scan_url)
                # The legacy helper counts poll intervals, not wall time.
                # Keep its wire behavior but bound this owned login lifetime.
                async with asyncio.timeout(300):
                    token, base = await self._client.wait_for_login(code)
                if not token:
                    raise ValueError("QRCODE_CREDENTIALS_MISSING")
                logger.info(f"WeChat QR login succeeded")
                login_pending = False
                self._client.bot_token = token
                self._client.base_url = (base or self._client.base_url).rstrip(
                    "/",
                )
                try:
                    await write_text_atomic_async(self._token_file, token)
                except OSError:
                    logger.warning("WeChat token could not be saved")
                else:
                    logger.debug(f"WeChat bot credential saved")
            self._poll_client = ILinkClient(token, self._client.base_url)
            await self._poll_client.start()
            await self._on_state("connected")
            logger.info(f"WeChat polling started")
            self._poll_task = asyncio.create_task(
                self._poll(),
                name="wechat-poll",
            )
        except (TimeoutError, ChannelError):
            if login_pending:
                logger.warning(f"WeChat QR login expired. Request a new code")
                await self._close_clients()
                await self._on_state(f"failed")
                return
            await self._close_clients()
            raise
        except BaseException as exc:
            if login_pending and isinstance(exc, Exception):
                logger.warning(
                    f"WeChat QR login failed ({type(exc).__name__})",
                )
            await self._close_clients()
            raise
        finally:
            self._starting_task = None

    async def _close_clients(self):
        # Clear each reference only after its close actually succeeds.
        for name in ("_poll_client", "_client"):
            client = getattr(self, name)
            if client is not None:
                await client.stop()
                setattr(self, name, None)

    async def stop(self):
        self._stopping = True
        task = self._starting_task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                logger.debug(f"WeChat polling task cancelled during stop")
            self._poll_task = None
        for handle in tuple(self._typing):
            await self.finish_response(handle)
        await self._close_clients()
        logger.info(f"WeChat channel stopped")

    async def _poll(self):
        cursor = f""
        failures = api_failures = stale_failures = 0
        disconnected = False
        while not self._stopping:
            try:
                data = await self._poll_client.getupdates(cursor)
                if not isinstance(data, dict):
                    raise ValueError(f"Invalid getupdates response")
                ret, errcode = response_codes(data)
                # Only absent codes may be ignored, not malformed values.
                if (f"ret" in data and ret != 0) or (
                    f"errcode" in data and errcode != 0
                ):
                    failures = 0
                    stale = -14 in (ret, errcode)
                    stale_failures = stale_failures + 1 if stale else 0
                    if stale_failures >= 2 and not disconnected:
                        for entry in self._typing_users.values():
                            entry[f"task"].cancel()
                        self._typing_users.clear()
                        self._typing.clear()
                        self._tickets.clear()
                        await self._on_state(f"disconnected")
                        disconnected = True
                    if stale:
                        api_failures = 0
                        delay = 10
                    else:
                        delay = min(3 * 2 ** min(api_failures, 5), 90)
                        api_failures += 1
                    if disconnected and (stale or ret == -1):
                        delay = 3600
                    count = stale_failures or api_failures
                    if stale or count == 1 or count % 10 == 0:
                        hint = _REAUTH_HINT if stale else f""
                        logger.warning(
                            f"WeChat getupdates failed: "
                            f"ret={ret} errcode={errcode}{hint} "
                            f"consecutive={count} retrying in {delay}s",
                        )
                    await asyncio.sleep(delay)
                    continue

                if disconnected:
                    await self._on_state(f"connected")
                    disconnected = False
                if failures or api_failures or stale_failures:
                    logger.info(f"WeChat getupdates recovered")
                failures = api_failures = stale_failures = 0
                new_cursor = data.get(f"get_updates_buf")
                if isinstance(new_cursor, str) and new_cursor:
                    cursor = new_cursor
                for message in data.get(f"msgs") or []:
                    if self._stopping:
                        return
                    try:
                        await self._message(message)
                    except Exception as exc:
                        logger.warning(
                            f"WeChat inbound message failed "
                            f"({type(exc).__name__})",
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                api_failures = stale_failures = 0
                delay = min(5 * 2 ** min(failures, 5), 120)
                logger.warning(
                    f"WeChat polling failed ({type(exc).__name__}); "
                    f"retrying in {delay}s",
                )
                await asyncio.sleep(delay)
                failures += 1

    async def _message(self, message):
        if message.get("message_type", 0) != 1:
            return
        sender = message.get("from_user_id", "")
        context = message.get("context_token", "")
        native_id = context or f"{sender}_{message.get('msg_id', '')}"
        if not sender:
            return
        if native_id in self._processed:
            logger.debug(f"WeChat duplicate message skipped")
            return
        self._processed[native_id] = None
        while len(self._processed) > 2000:
            self._processed.popitem(last=False)
        text = "".join(
            (part.get("text_item") or {}).get("text", "")
            for part in message.get("item_list") or []
            if part.get("type") == 1
        ).strip()
        now = time.monotonic()
        self._text_seen = {
            key: expiry
            for key, expiry in self._text_seen.items()
            if expiry > now
        }
        if text:
            text_key = (sender, hashlib.md5(text.encode()).hexdigest()[:16])
            if text_key in self._text_seen:
                logger.debug(
                    f"WeChat duplicate message content skipped: "
                    f"chars={len(text)}",
                )
                return
            self._text_seen[text_key] = now + 30
        parts = await self._parser.parse(message, self._poll_client)
        if not parts:
            return
        group = message.get("group_id", "")
        if context:
            self._contexts[sender] = context
            self._save_contexts()
        session = f"wechat:group:{group}" if group else f"wechat:{sender}"
        logger.debug(
            f"WeChat inbound message: group={bool(group)} parts={len(parts)}",
        )
        await self._on_message(
            {
                "event_id": hashlib.sha256(native_id.encode()).hexdigest(),
                "sender_id": sender,
                "acl_sender_id": sender,
                "session_id": session,
                "user_id": session if group else sender,
                "content_parts": parts,
                "meta": {
                    "wechat_from_user_id": sender,
                    "wechat_to_user_id": message.get("to_user_id", ""),
                    "wechat_context_token": context,
                    "wechat_group_id": group,
                    "is_group": bool(group),
                },
            },
        )

    def start_typing(self, handle, user, context):
        if handle in self._typing or not user or not context or self._stopping:
            return
        self._typing[handle] = user
        entry = self._typing_users.get(user)
        if entry is None:
            logger.debug(f"WeChat starting typing indicator")
            entry = {
                "handles": set(),
                "ticket": "",
                "task": asyncio.create_task(
                    self._type(user, context),
                    name="wechat-typing",
                ),
            }
            self._typing_users[user] = entry
        entry["handles"].add(handle)

    async def _type(self, user, context):
        ticket = ""
        try:
            cached = self._tickets.get(user)
            if cached and cached[1] > time.monotonic():
                ticket = cached[0]
                logger.debug(f"WeChat using cached typing ticket")
            else:
                logger.debug(f"WeChat requesting typing ticket via getconfig")
                data = await self._client.getconfig(user, context)
                ticket = (data.get("typing_ticket") or "").strip()
                ret, errcode = response_codes(data)
                rejected = ret not in (None, 0) or errcode not in (None, 0)
                level = (
                    logging.WARNING if rejected or not ticket else logging.INFO
                )
                logger.log(
                    level,
                    f"WeChat getconfig response: ret={ret} errcode={errcode} "
                    f"has_ticket={bool(ticket)}",
                )
                if rejected:
                    return
                if ticket:
                    self._tickets[user] = (ticket, time.monotonic() + 86400)
            if ticket:
                entry = self._typing_users[user]
                entry[f"ticket"] = ticket
                logger.debug(f"WeChat typing refresh started")
                while not self._stopping:
                    if not await self._send_typing(user, ticket, status=1):
                        entry[f"ticket"] = f""
                        return
                    await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                f"WeChat typing indicator failed ({type(exc).__name__})",
            )

    async def _send_typing(self, user, ticket, status):
        data = await self._client.sendtyping(user, ticket, status=status)
        ret, errcode = response_codes(data)
        if ret not in (None, 0) or errcode not in (None, 0):
            cached = self._tickets.get(user)
            if cached and cached[0] == ticket:
                del self._tickets[user]
            return False
        return True

    async def finish_response(self, handle):
        user = self._typing.pop(handle, None)
        if user is None:
            return
        entry = self._typing_users[user]
        entry[f"handles"].discard(handle)
        if entry[f"handles"]:
            return
        # Release local state before best-effort network cleanup.
        del self._typing_users[user]
        task = entry[f"task"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if (
            entry[f"ticket"]
            and self._client is not None
            and user not in self._typing_users
        ):
            try:
                if await self._send_typing(user, entry[f"ticket"], status=2):
                    logger.debug(f"WeChat typing refresh stopped")
            except Exception as exc:
                logger.warning(
                    f"WeChat typing stop failed ({type(exc).__name__})",
                )

    @asynccontextmanager
    async def _local_media(self, value, filename_hint=None):
        async with materialize_data_url(
            value,
            self._media_dir,
            filename_hint=filename_hint,
        ) as materialized:
            if materialized is None:
                raise WeChatDeliveryError("MEDIA_PATH_INVALID")
            local_path = Path(
                file_url_to_local_path(materialized.path) or materialized.path,
            ).expanduser()
            path = local_path.resolve()
            if (
                not any(path.is_relative_to(root) for root in self._roots)
                or not path.is_file()
            ):
                logger.warning(f"WeChat local media file unavailable")
                raise WeChatDeliveryError("MEDIA_PATH_INVALID")
            yield path, materialized.filename or local_path.name

    async def send_parts(self, route, parts):
        user, context = route["wechat_from_user_id"], route.get(
            "wechat_context_token",
        ) or self.context_token(route["wechat_from_user_id"])
        if not user or not context:
            logger.warning(
                f"WeChat outbound route incomplete: "
                f"has_target={bool(user)} has_context={bool(context)}",
            )
            raise WeChatDeliveryError("CONTEXT_TOKEN_MISSING")
        sent = False
        try:
            text_types = ("text", "refusal")
            ordered = chain(
                (p for p in parts if p.get("type") not in text_types),
                (p for p in parts if p.get("type") in text_types),
            )
            for part in ordered:
                kind = part.get("type")
                if kind in ("text", "refusal"):
                    text = part.get("text") or part.get("refusal") or ""
                    for index, chunk in enumerate(split_text(text)):
                        try:
                            response = await self._client.send_text(
                                user,
                                chunk,
                                context,
                            )
                        except (
                            httpx.ConnectError,
                            httpx.ConnectTimeout,
                        ) as exc:
                            logger.warning(
                                "iLink text connection failed: chunk=%s "
                                "prior_effect=%s error_type=%s",
                                index + 1,
                                sent,
                                type(exc).__name__,
                            )
                            raise WeChatDeliveryError(
                                "PLATFORM_CONNECT_FAILED",
                                side_effect_possible=sent,
                            ) from exc
                        self._check_result(response, sent, kind)
                        sent = True
                elif kind in ("image", "file", "video", "audio"):
                    value = part.get(
                        "data" if kind == "audio" else kind + "_url",
                    )
                    if not isinstance(value, str) or not value:
                        logger.warning(
                            f"WeChat {kind} send has no media locator",
                        )
                        raise WeChatDeliveryError(
                            "MEDIA_PATH_INVALID",
                            side_effect_possible=sent,
                        )
                    if kind == "audio" and value.startswith("data:"):
                        logger.warning(f"WeChat inline audio is unsupported")
                        raise WeChatDeliveryError(
                            "MEDIA_UNSUPPORTED",
                            side_effect_possible=sent,
                        )
                    async with self._local_media(
                        value,
                        part.get("filename"),
                    ) as (path, filename):
                        if kind == "image":
                            response = await self._client.send_image(
                                user,
                                str(path),
                                context,
                            )
                        elif kind == "video":
                            response = await self._client.send_video(
                                user,
                                str(path),
                                context,
                            )
                        else:
                            response = await self._client.send_file(
                                user,
                                str(path),
                                filename,
                                context,
                            )
                    self._check_result(response, sent, kind)
                    sent = True
                else:
                    logger.warning(f"WeChat unsupported outbound content")
                    raise WeChatDeliveryError(
                        "CONTENT_UNSUPPORTED",
                        side_effect_possible=sent,
                    )
        except WeChatDeliveryError as exc:
            exc.side_effect_possible |= sent
            raise
        except Exception as exc:
            logger.debug(
                f"WeChat send result unknown ({type(exc).__name__}): "
                f"partly_sent={sent}",
            )
            raise WeChatDeliveryError(
                "PLATFORM_RESULT_UNKNOWN",
                side_effect_possible=True,
            ) from exc
        if not sent:
            raise WeChatDeliveryError("CONTENT_EMPTY")

    @staticmethod
    def _check_result(response, sent, kind=f"message"):
        if not isinstance(response, dict) or not (
            {"ret", "errcode"} & response.keys()
        ):
            # iLink sendmessage answers HTTP 200 with only message_id.
            # ret/errcode, when present, stay the status and are checked
            # below, including when a message_id is also in the body.
            if isinstance(response, dict) and response.get("message_id"):
                return
            logger.warning(f"WeChat {kind} send response missing status")
            raise WeChatDeliveryError(
                "PLATFORM_RESULT_UNKNOWN",
                side_effect_possible=True,
            )
        if any(
            type(response[key]) is not int
            for key in ("ret", "errcode")
            if key in response
        ):
            logger.warning(f"WeChat {kind} send response has invalid status")
            raise WeChatDeliveryError(
                "PLATFORM_RESULT_UNKNOWN",
                side_effect_possible=True,
            )
        ret, errcode = response_codes(response)
        if ret not in (None, 0) or errcode not in (None, 0):
            hint = _REAUTH_HINT if -14 in (ret, errcode) else f""
            logger.warning(
                f"WeChat {kind} send failed: ret={ret} errcode={errcode}"
                f"{hint}",
            )
        if ret == -2:
            raise WeChatDeliveryError(
                "CONTEXT_TOKEN_INVALID",
                side_effect_possible=sent,
            )
        if response.get("ret", 0) != 0 or response.get("errcode", 0) != 0:
            raise WeChatDeliveryError(
                "PLATFORM_SEND_FAILED",
                side_effect_possible=sent,
            )
