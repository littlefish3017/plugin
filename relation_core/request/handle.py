from astrbot.api import logger

from ..compat import AiocqhttpMessageEvent, CQHttp
from ..config import PluginConfig
from ..forward import ForwardTool
from ..utils import get_reply_text
from .decision import RequestDecision
from .model import BaseRequest, FriendRequest, GroupRequest


class RequestHandle:
    def __init__(self, config: PluginConfig):
        self.cfg = config

    async def handle_cmd(
        self,
        event: AiocqhttpMessageEvent,
        approve: bool,
        extra: str = "",
        block: bool = False,
    ):
        """处理好友申请或群邀请"""
        sender_id = event.get_sender_id()
        if not self.cfg.is_manage_user(sender_id):
            yield event.plain_result("你没权限")
            return
        text = get_reply_text(event)
        req = BaseRequest.from_display_text(text)
        if not req:
            yield event.plain_result("无法解析申请信息，请确保引用的是正确的申请消息")
            return
        async for msg in self._handle_req(
            event,
            req,
            approve=approve,
            extra=extra,
            block=block,
        ):
            yield msg

    async def handle_raw(self, event: AiocqhttpMessageEvent):
        raw = getattr(event.message_obj, "raw_message", None)
        if not isinstance(raw, dict) or raw.get("post_type") != "request":
            return
        req = await BaseRequest.from_raw(event.bot, raw)
        if not req:
            return
        async for msg in self._handle_req(event, req):
            yield msg

    async def handle_friend_request_message(self, event: AiocqhttpMessageEvent) -> None:
        """有些协议端把好友验证当成普通私聊投递（不带 request flag）。

        用“请求添加你为好友”识别出来，再用 get_stranger_info 拿到的 uid 当
        flag 调 set_friend_add_request；SnowLuma/NapCat 都支持用 uid 处理。
        """
        text = (getattr(event, "message_str", "") or "").strip()
        if not text or len(text) > 80 or "请求添加你为好友" not in text:
            return
        plain = text.replace(" ", "")
        if plain not in {"请求添加你为好友", "请求添加你为好友。", "请求添加你为好友!", "请求添加你为好友！"}:
            return
        user_id = str(event.get_sender_id() or "")
        if not user_id.isdigit():
            return

        cfg = self.cfg.request
        approve: bool | None = None
        blocked = False
        if cfg.auto_reject_friend:
            approve = False
        elif user_id in cfg.user_blacklist:
            approve = False
            blocked = True
        elif cfg.auto_agree_friend:
            approve = True

        # 不管自动规则是否开启，都不要让这条系统提示被 LLM 当成正常聊天回复。
        event.stop_event()
        if approve is None:
            return

        try:
            friends = await event.bot.get_friend_list()
            if isinstance(friends, dict):
                friends = friends.get("friends") or friends.get("data") or []
            if any(str(f.get("user_id")) == user_id for f in friends if isinstance(f, dict)):
                return
        except Exception as e:  # noqa: BLE001
            logger.debug(f"好友验证私聊：读取好友列表失败: {e}")

        flag = ""
        try:
            info = await event.bot.get_stranger_info(user_id=int(user_id))
            if isinstance(info, dict):
                flag = str(info.get("uid") or "").strip()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"好友验证私聊：获取申请人信息失败: {e}")
        # SnowLuma 的 set_friend_add_request 支持用 QQ 号当 flag（内部会解析成 uid）；
        # 有些协议端（如 NapCat）也接受用户 QQ 号。拿不到 uid 就退回 QQ 号。
        flag = flag or user_id

        try:
            await event.bot.set_friend_add_request(flag=flag, approve=approve)
            logger.info(
                f"好友验证私聊：已{'同意' if approve else '拒绝'}好友申请 {user_id}（flag={flag}）"
            )
        except Exception as e:  # noqa: BLE001
            logger.error(f"好友验证私聊审批失败: {e}")
            return

        if blocked:
            try:
                self.cfg.add_block_user(user_id)
            except Exception:  # noqa: BLE001
                pass

    async def _handle_req(
        self,
        event: AiocqhttpMessageEvent,
        req: BaseRequest,
        approve: bool | None = None,
        extra: str = "",
        block: bool = False,
    ):
        decision = RequestDecision(event.bot, req, self.cfg)
        result = await decision.decide(approve=approve, extra=extra, block=block)

        if result.approve is not None:
            await self._do_approve(event.bot, req, result.approve)

        if result.event_reply:
            yield event.plain_result(result.event_reply)

        if result.user_reply:
            await self._send_user_reply(event, req, result.user_reply)

        if result.admin_reply and approve is None:
            await ForwardTool.send_admin(event, self.cfg, result.admin_reply)

        if result.block_group is False and isinstance(req, GroupRequest):
            self.cfg.remove_black_group(req.group_id)
        elif result.block_group and isinstance(req, GroupRequest):
            self.cfg.add_black_group(req.group_id)

        if result.block_user is False and isinstance(req, FriendRequest):
            self.cfg.remove_block_user(req.user_id)
        elif result.block_user and isinstance(req, FriendRequest):
            self.cfg.add_block_user(req.user_id)

    async def _do_approve(self, client: CQHttp, req: BaseRequest, approve: bool):
        try:
            if isinstance(req, FriendRequest):
                await client.set_friend_add_request(flag=req.flag, approve=approve)
            if isinstance(req, GroupRequest):
                await client.set_group_add_request(
                    flag=req.flag, sub_type="invite", approve=approve
                )
        except Exception as e:
            logger.error(f"审批失败: {e}")

    async def _send_user_reply(
        self,
        event: AiocqhttpMessageEvent,
        req: BaseRequest,
        text: str,
    ):
        async def _try(coro):
            try:
                await coro
                return True
            except Exception as e:
                logger.warning(f"消息发送失败: {e}")
                return False

        if isinstance(req, FriendRequest):
            if await _try(
                event.bot.send_private_msg(user_id=int(req.user_id), message=text)
            ):
                return
            await _try(event.send(event.plain_result(text)))

        elif isinstance(req, GroupRequest):
            if await _try(
                event.bot.send_private_msg(user_id=int(req.inviter_id), message=text)
            ):
                return
            await _try(event.send(event.plain_result(text)))
