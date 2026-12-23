"""kernel inbox 适配器：ChannelEnvelope → KernelRunner（M1 进程内直连形态）。

链路（§5.4 in 路径）::

    envelope → RunnerInbox.__call__(employee_id, envelope)
        → KernelRunner.run(employee_id, content, channel=..., chat_id=...,
                           user_id=envelope.sender, session_id=...)
        → （inbox 内统一留痕 message_in/message_out + 模型/工具事件）

G5b 附件输出：本轮工具产出的项目文件通过工具观测收集，解析为本地绝对
路径后挂到 ``RunResult.attachments``，由渠道出站发送（企微 upload_media）。
只发成品：技能（``skill.exec``）/办公（``office.write_*``）有产出时，
``project.write_file`` 的暂存脚本/中间文本不发到聊天；本轮只有它产出时
才作为成品发送。

G5b 流式：渠道传入的 ``stream`` sink 接在模型 delta 观测上，边生成边推送；
最终文本由 sink 收尾，渠道层据此避免重复发送。

容器拆分说明：§1.1 目标拓扑中 cangqing-channel 与 cangqing-kernel 是
独立容器（channel 容器经内部协议调用 kernel）。M1 降级环境为直连进程，
本适配器进程内直连 KernelRunner（同一 Database / 同一入口
``python -m cangqing_product.runtime.services``）；M2 拆容器时替换为 HTTP 客户端实现，
:class:`cangqing_product.runtime.channels.base.KernelInbox` 协议不变（架构扩展非重构）。
"""

from __future__ import annotations

import logging
import mimetypes
import os
import time
from types import SimpleNamespace
from typing import Any

from cangqing_product.runtime.channels.base import ChannelEnvelope, KernelInbox
from cangqing_product.runtime.kernel.runner.confirm import (
    classify_confirmation,
    confirmation_prompt,
)
from cangqing_product.runtime.kernel.runner.executor import KernelRunner

logger = logging.getLogger("cangqing_product.runtime.channels.inbox")

#: 返回 ``{"path": ...}`` 的文件产出工具（写入项目工作区）。
_FILE_RESULT_TOOLS = {
    "project.write_file",
    "office.write_docx",
    "office.write_xlsx",
    "office.write_pptx",
}

#: 工作区文本编辑：多为给技能准备输入/暂存脚本。本轮已有技能/办公成品时
#: 不把这类文件发到聊天；若本轮只有它产出，则它本身就是成品。
_STAGING_TOOLS = {"project.write_file"}


def _tool_file_paths(tool: Any, result: Any) -> list[str]:
    """从一次工具结果里取出本轮产出的项目相对路径。"""
    if not isinstance(result, dict):
        return []
    if tool == "skill.exec":
        items = result.get("files")
        if not isinstance(items, list):
            return []
        return [
            str(item.get("path"))
            for item in items
            if isinstance(item, dict) and item.get("path")
        ]
    if tool in _FILE_RESULT_TOOLS and result.get("path"):
        return [str(result["path"])]
    return []


def _max_attachments() -> int:
    try:
        return max(1, min(int(os.environ.get("CQ_CHANNEL_ATTACH_MAX", "5")), 20))
    except ValueError:
        return 5


def _max_attachment_bytes() -> int:
    try:
        mb = max(1, min(int(os.environ.get("CQ_CHANNEL_FILE_MAX_MB", "50")), 200))
    except ValueError:
        mb = 50
    return mb * 1024 * 1024


def _project_store(runner: Any) -> Any | None:
    """runner 绑定的项目存储（无 db/租户时返回 None，附件机制降级为空）。"""
    db = getattr(runner, "db", None)
    if db is None:
        return None
    from cangqing_product.runtime.kernel.projects import ProjectStore

    return ProjectStore(db, tenant_id=getattr(runner, "tenant_id", None))


class RunnerInbox:
    """ChannelEnvelope → KernelRunner.run 的 inbox 实现（M1 形态）。

    留痕归属：message_in / message_out 及全程模型/工具事件均由
    KernelRunner 产生（任务 3 已实现），本适配器零留痕——渠道侧
    不产生重复事件（无双写路径，§2.3）。
    """

    def __init__(self, runner: KernelRunner, identity_store: Any | None = None) -> None:
        self.runner = runner
        #: 可选 UserIdentityStore；None 时保持旧行为（sender 直接作为 user_id）
        self.identity_store = identity_store

    async def __call__(
        self,
        employee_id: str,
        envelope: ChannelEnvelope,
        *,
        session_id: str | None = None,
        stream: Any | None = None,
        change_context: Any | None = None,
    ) -> Any:
        user_id = envelope.sender
        if self.identity_store is not None and envelope.channel != "web":
            # 外部渠道：external id → app_user.id；未绑定得到稳定匿名 id。
            user_id = self.identity_store.resolve_external(
                envelope.channel, envelope.sender
            )
        account_id = str(envelope.raw.get("account_id") or "").strip() or None
        if envelope.channel != "web" and account_id:
            denied = self._authorize_account(
                employee_id, envelope, account_id, user_id, session_id,
            )
            if denied is not None:
                return denied
        raw_text = envelope.content.strip()
        text = raw_text
        if envelope.attachments:
            # G5a：先只把附件元数据/本地路径告诉模型；多模态模型接入后可
            # 改为直接传结构化附件，不改变渠道层的信封契约。
            lines = []
            for item in envelope.attachments:
                lines.append(
                    f"- {item.name or '未命名附件'}"
                    f"（{item.mime_type or '未知类型'}，{item.size} 字节）："
                    f"{item.ref or '未保存（下载失败）'}"
                )
            hint = "[用户发送了附件]\n" + "\n".join(lines)
            text = f"{text}\n\n{hint}".strip() if text else hint
        # 外部渠道会话与苍擎会话共用工作区：创建时绑定渠道账号配置的工作区，
        # 未配置时回落到用户默认工作区；绑定后共享工具/文件/技能。
        project_id = str(envelope.raw.get("project_id") or "").strip() or None
        # 渠道来源账号与单聊/群聊标记（docs/85 P2.5）：落 session 表供
        # 「按账号成员可见」过滤；web 渠道由 /channels/web/message 自己落库。
        account_id = str(envelope.raw.get("account_id") or "").strip() or None
        chat_type = str(envelope.raw.get("chat_type") or "").strip() or None
        if envelope.channel != "web" and not project_id:
            try:
                from cangqing_product.runtime.kernel import channel_sessions

                inbox_db = getattr(self.runner, "db", None)
                if inbox_db is not None:
                    inbox_tenant = (
                        getattr(inbox_db, "tenant_id", None)
                        or getattr(self.runner, "tenant_id", None)
                        or "default"
                    )
                    project_id = channel_sessions.project_for_channel_session(
                        inbox_db, inbox_tenant,
                        user_id=user_id, account_id=account_id or "",
                    )
            except Exception:  # noqa: BLE001 - 工作区解析失败不阻断对话
                project_id = None
        chat_type_value = str(chat_type or "")
        sender_name = self._sender_display_name(envelope)
        session_title = self._session_title(envelope, chat_type_value, sender_name)
        user_meta = self._user_message_meta(
            envelope, account_id=account_id,
            chat_type=chat_type_value, sender_name=sender_name,
        )
        delivered: list[str] = []
        staged: list[str] = []

        async def observe_tool(event: dict[str, Any]) -> None:
            if event.get("phase") != "finished":
                return
            tool = event.get("tool")
            bucket = staged if tool in _STAGING_TOOLS else delivered
            for rel in _tool_file_paths(tool, event.get("result")):
                if rel not in bucket:
                    bucket.append(rel)

        external = envelope.channel != "web"
        # 外部渠道：提前定位/创建会话，用户消息立即落库；助手回复按流式增量
        # 更新同一条 session_message，控制台 per-session SSE 可实时看到。
        session_store = None
        resolved_session_id = session_id
        writer: _TurnMessageWriter | None = None
        pending: list[dict[str, Any]] = []
        if external:
            session_store, resolved_session_id = self._resolve_session(
                employee_id, envelope, user_id, project_id, account_id, chat_type,
            )
        if session_store is not None and resolved_session_id:
            writer = _TurnMessageWriter(
                session_store, resolved_session_id, channel=envelope.channel,
            )
            writer.persist_user(
                content=raw_text, meta=user_meta, session_title=session_title,
            )
            pending = await self._pending_interrupts(resolved_session_id)

        try:
            if pending:
                decision = classify_confirmation(raw_text)
                if decision is None:
                    # 有待确认操作但用户发了别的内容：提示先确认或取消，不触发新模型轮次。
                    reminder = confirmation_prompt(pending, reminder=True)
                    if writer is not None:
                        from cangqing_product.runtime.kernel.runner.confirm import (
                            confirmation_details,
                        )

                        heading, lines = confirmation_details(pending)
                        writer.finish(reminder, meta={
                            "kind": "confirmation_request",
                            "confirmation": {"heading": heading, "lines": lines},
                        })
                    return SimpleNamespace(
                        employee_id=employee_id,
                        session_id=resolved_session_id,
                        status="interrupted",
                        final_text=reminder,
                        interrupts=pending,
                        event_ids=[],
                        event_count=0,
                        meta={"reason": "confirmation_pending"},
                        attachments=[],
                    )
                self._emit_resume_message_in(
                    resolved_session_id or "", employee_id, user_id, envelope, raw_text,
                )
                model_observer = _model_observer(stream, writer)
                result = await self._resume_confirmation(
                    resolved_session_id or "", decision, envelope, user_id,
                    tool_observer=observe_tool, model_observer=model_observer,
                )
            else:
                model_observer = _model_observer(stream, writer)
                run_kwargs: dict[str, Any] = {
                    "channel": envelope.channel,
                    "chat_id": envelope.chat_id,
                    "user_id": user_id,
                    "project_id": project_id,
                    "tool_observer": observe_tool,
                    "model_observer": model_observer,
                    "attachments": [item.model_dump() for item in envelope.attachments] or None,
                    "message_type": envelope.msg_type,
                    "account_id": account_id,
                    "chat_type": chat_type,
                }
                if resolved_session_id:
                    run_kwargs["session_id"] = resolved_session_id
                if change_context is not None:
                    run_kwargs["change_context"] = change_context
                result = await self.runner.run(employee_id, text, **run_kwargs)
        except BaseException:
            if writer is not None:
                writer.finish(None)
            raise

        # 外部渠道写操作被人工确认拦截：把中断载荷转成确认提示发回渠道会话。
        prompt = self._interrupt_prompt(result) if external else None
        if prompt:
            try:
                result.final_text = prompt
            except Exception:  # noqa: BLE001 - 不可写结果对象时仍按原结果返回
                pass
        if writer is not None:
            prompt_meta = None
            if prompt:
                from cangqing_product.runtime.kernel.runner.confirm import (
                    confirmation_details,
                )

                heading, lines = confirmation_details(
                    list(getattr(result, "interrupts", None) or [])
                )
                prompt_meta = {
                    "kind": "confirmation_request",
                    "confirmation": {"heading": heading, "lines": lines},
                }
            writer.finish(
                prompt if prompt else getattr(result, "final_text", None),
                meta=prompt_meta,
            )
        elif external:
            # 无 db/会话存储（或旧测试替身）：沿用原一次性落库路径。
            self._persist_turn(
                envelope.channel, result, text,
                meta=user_meta, display_text=raw_text, session_title=session_title,
            )
        # 只发用户要的成品：有技能/办公产出时忽略暂存脚本；否则暂存文件即成品。
        attachments = self._attachments(project_id, delivered or staged)
        if attachments:
            try:
                result.attachments = attachments
            except Exception:  # noqa: BLE001 - 结果对象不可写时附件机制降级为空
                pass
        return result

    async def _pending_interrupts(self, session_id: str) -> list[dict[str, Any]]:
        """读取会话当前挂起的人工确认中断（runner 不支持/异常返回空）。"""
        fn = getattr(self.runner, "pending_interrupts", None)
        if fn is None or not session_id:
            return []
        try:
            value = fn(session_id)
            if hasattr(value, "__await__"):
                value = await value
            return [item for item in (value or []) if isinstance(item, dict)]
        except Exception:  # noqa: BLE001 - 查询失败按无挂起处理
            logger.debug("读取渠道会话挂起确认失败: session=%s", session_id, exc_info=True)
            return []

    def _resolve_session(
        self,
        employee_id: str,
        envelope: ChannelEnvelope,
        user_id: str,
        project_id: str | None,
        account_id: str | None,
        chat_type: str | None,
    ) -> tuple[Any | None, str | None]:
        """外部渠道提前解析/创建会话（与 KernelRunner 内部键完全一致）。"""
        db = getattr(self.runner, "db", None)
        if db is None:
            return None, None
        try:
            store = _project_store(self.runner)
            if store is None:
                return None, None
            tenant = (
                getattr(self.runner, "tenant_id", None)
                or getattr(db, "tenant_id", None)
                or "default"
            )
            rows = db.query(
                "SELECT 1 FROM employee WHERE id = ? AND tenant_id = ? AND status = ?",
                (employee_id, tenant, "active"),
            )
            if not rows:
                return None, None
            from cangqing_product.runtime.kernel.runner.sessions import (
                get_or_create_session,
            )

            session_id = get_or_create_session(
                db, employee_id, envelope.channel, envelope.chat_id, user_id,
                project_id=project_id, tenant_id=tenant,
                account_id=account_id, chat_type=chat_type,
            )
            return store, session_id
        except Exception:  # noqa: BLE001 - 预解析失败回退 runner 内部建会话
            logger.warning(
                "渠道会话预解析失败: channel=%s chat=%s",
                envelope.channel, envelope.chat_id, exc_info=True,
            )
            return None, None

    async def _resume_confirmation(
        self,
        session_id: str,
        decision: str,
        envelope: ChannelEnvelope,
        user_id: str,
        *,
        tool_observer: Any | None,
        model_observer: Any | None,
    ) -> Any:
        """按渠道内文本确认/取消续跑会话当前中断。"""
        resume_value = "确认" if decision == "confirm" else "取消"
        resume = getattr(self.runner, "resume", None)
        if resume is None:
            text = "已确认，但当前执行器不支持中断恢复，请稍后重试。"
            return SimpleNamespace(
                employee_id="",
                session_id=session_id,
                status="failed",
                final_text=text,
                interrupts=[],
                event_ids=[],
                event_count=0,
                meta={},
                attachments=[],
            )
        kwargs: dict[str, Any] = {
            "channel": envelope.channel,
            "user_id": user_id,
        }
        try:
            import inspect

            params = inspect.signature(resume).parameters
            if "tool_observer" in params:
                kwargs["tool_observer"] = tool_observer
            if "model_observer" in params:
                kwargs["model_observer"] = model_observer
        except (TypeError, ValueError):
            kwargs["tool_observer"] = tool_observer
            kwargs["model_observer"] = model_observer
        return await resume(session_id, resume_value, **kwargs)

    def _emit_resume_message_in(
        self,
        session_id: str,
        employee_id: str,
        user_id: str,
        envelope: ChannelEnvelope,
        text: str,
    ) -> None:
        """渠道内确认回复的系统留痕（resume 不像 run 那样自动写 message_in）。"""
        db = getattr(self.runner, "db", None)
        if db is None or not session_id:
            return
        try:
            from cangqing_product.runtime.audit.event_types import AuditEventType
            from cangqing_product.runtime.kernel.runner.audit import (
                AuditRecorder,
                _preview,
            )

            AuditRecorder(db).emit(
                employee_id=employee_id,
                event_type=AuditEventType.MESSAGE_IN.value,
                actor=f"human:{user_id}",
                session_id=session_id,
                channel=envelope.channel,
                payload={
                    "text_preview": _preview(text),
                    "channel": envelope.channel,
                    "chat_id": envelope.chat_id,
                    "user_id": user_id,
                    "msg_type": envelope.msg_type,
                    "confirmation": True,
                },
                redactions=["text_full"],
            )
        except Exception:  # noqa: BLE001 - 留痕失败不影响确认续跑
            logger.warning(
                "渠道确认消息留痕失败: session=%s", session_id, exc_info=True,
            )

    @staticmethod
    def _interrupt_prompt(result: Any) -> str | None:
        if str(getattr(result, "status", "") or "") != "interrupted":
            return None
        interrupts = list(getattr(result, "interrupts", None) or [])
        if not interrupts:
            return None
        return confirmation_prompt(interrupts)

    def _authorize_account(
        self,
        employee_id: str,
        envelope: ChannelEnvelope,
        account_id: str,
        user_id: str,
        session_id: str | None,
    ) -> Any | None:
        """入站账号鉴权：未授权/未绑定返回统一提示语结果，不进入智能体。"""
        db = getattr(self.runner, "db", None)
        if db is None:
            return None
        tenant = getattr(self.runner, "tenant_id", None) or getattr(
            db, "tenant_id", None
        )
        try:
            tenant_db = (
                db if str(getattr(db, "tenant_id", "")) == str(tenant or "")
                else db.for_tenant(tenant)
            )
            from cangqing_product.runtime.channels.accounts import (
                DEFAULT_UNAUTH_REPLY,
                ChannelAccountStore,
            )

            store = ChannelAccountStore(tenant_db)
            account, access = store.inbound_access(account_id, user_id)
        except Exception:  # noqa: BLE001 - 鉴权存储不可用时按拒绝处理（安全默认）
            logger.warning(
                "渠道入站鉴权失败，按未授权拒绝: account=%s", account_id,
                exc_info=True,
            )
            account, access = None, None
            from cangqing_product.runtime.channels.accounts import (
                DEFAULT_UNAUTH_REPLY,
            )
        if access is not None and account is not None:
            return None
        reply = str((account or {}).get("unauth_reply") or "").strip()
        if not reply:
            reply = DEFAULT_UNAUTH_REPLY
        self._record_permission_denied(
            db, employee_id, envelope, account_id, user_id, session_id, account,
        )
        from types import SimpleNamespace

        return SimpleNamespace(
            employee_id=employee_id,
            session_id=None,
            status="permission_denied",
            final_text=reply,
            interrupts=[],
            event_ids=[],
            event_count=0,
            meta={"reason": "channel_account_unauthorized", "account_id": account_id},
            attachments=[],
        )

    def _record_permission_denied(
        self,
        db: Any,
        employee_id: str,
        envelope: ChannelEnvelope,
        account_id: str,
        user_id: str,
        session_id: str | None,
        account: dict[str, Any] | None,
    ) -> None:
        try:
            from cangqing_product.runtime.kernel.runner.audit import AuditRecorder

            AuditRecorder(db).emit(
                employee_id=employee_id,
                event_type="permission_denied",
                actor="system",
                session_id=session_id,
                channel=envelope.channel,
                payload={
                    "reason": "channel_account_unauthorized",
                    "account_id": account_id,
                    "sender": envelope.sender,
                    "resolved_user": user_id,
                    "scope": (account or {}).get("scope") or "",
                },
            )
        except Exception:  # noqa: BLE001 - 审计失败不影响拒绝回复
            logger.warning(
                "渠道入站未授权留痕失败: channel=%s account=%s",
                envelope.channel, account_id, exc_info=True,
            )

    def _sender_display_name(self, envelope: ChannelEnvelope) -> str:
        raw_name = str(envelope.raw.get("sender_name") or "").strip()
        if raw_name:
            return raw_name
        db = getattr(self.runner, "db", None)
        if db is not None:
            tenant = (
                getattr(self.runner, "tenant_id", None)
                or getattr(db, "tenant_id", None)
                or "default"
            )
            try:
                rows = db.query(
                    "SELECT COALESCE(display_name, '') FROM channel_identity "
                    "WHERE tenant_id = ? AND channel = ? AND external_user_id = ?",
                    (tenant, envelope.channel, envelope.sender),
                )
                if rows and str(rows[0][0] or "").strip():
                    return str(rows[0][0]).strip()
            except Exception:  # noqa: BLE001 - 旧库/测试无身份表时回退外部 id
                pass
        return str(envelope.sender or "").strip()

    @staticmethod
    def _session_title(
        envelope: ChannelEnvelope, chat_type: str, sender_name: str,
    ) -> str:
        if chat_type == "group":
            return str(
                envelope.raw.get("chat_name")
                or envelope.raw.get("group_name")
                or ""
            ).strip()
        return sender_name

    def _user_message_meta(
        self, envelope: ChannelEnvelope, *,
        account_id: str | None, chat_type: str, sender_name: str,
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "entry": "channel",
            "channel": envelope.channel,
            "chat_type": chat_type,
            "sender_id": str(envelope.sender or ""),
            "sender_name": sender_name,
            "account_id": str(account_id or ""),
            "message_type": str(envelope.msg_type or "text"),
        }
        attachments = [
            {
                "name": str(item.name or ""),
                "mime_type": str(item.mime_type or ""),
                "size": int(item.size or 0),
            }
            for item in envelope.attachments
        ]
        if attachments:
            meta["attachments"] = attachments
        return meta

    def _persist_turn(
        self, channel: str, result: Any, user_text: str, *,
        meta: dict[str, Any] | None = None,
        display_text: str | None = None,
        session_title: str = "",
    ) -> None:
        """渠道会话消息落库（docs/85 P2.5 + P2 展示元数据）：用户消息 + 最终回复。

        - 只落外部渠道（``channel != "web"``）；web 会话由
          ``/channels/web/message`` 自己持久化，避免双写；
        - 需要 ``result.session_id``（本轮会话不存在时不落）；
        - ``meta`` 记录发送者/群聊/附件等展示元数据；``display_text`` 为
          去掉附件提示后的用户可见文本（默认沿用 ``user_text``）；
        - 落库失败只告警，不影响本轮结果与出站回复。
        """
        session_id = getattr(result, "session_id", None)
        if channel == "web" or not session_id:
            return
        final_text = str(getattr(result, "final_text", None) or "").strip()
        user_content = user_text if display_text is None else display_text
        has_attachments = bool((meta or {}).get("attachments"))
        if not user_content and not final_text and not has_attachments:
            return
        try:
            store = _project_store(self.runner)
        except Exception:  # noqa: BLE001 - 存储不可用时消息持久化降级为空
            return
        if store is None:
            return
        try:
            if user_content or has_attachments:
                store.append_message(
                    str(session_id), "user", user_content, meta=meta,
                )
            if final_text:
                store.append_message(
                    str(session_id), "assistant", final_text,
                    meta={"entry": "channel", "channel": channel},
                )
            if session_title:
                store.ensure_session_title(str(session_id), session_title)
        except Exception:  # noqa: BLE001 - 消息持久化失败不改变本轮结果
            logger.warning("渠道会话消息落库失败: channel=%s session=%s",
                           channel, session_id, exc_info=True)

    def _attachments(self, project_id: str | None, paths: list[str]) -> list[dict[str, Any]]:
        """项目相对路径 → 出站附件（本地绝对路径，供渠道上传）。"""
        if not project_id or not paths:
            return []
        try:
            store = _project_store(self.runner)
        except Exception:  # noqa: BLE001 - 存储不可用时不影响对话
            return []
        if store is None:
            return []
        limit = _max_attachments()
        max_bytes = _max_attachment_bytes()
        out: list[dict[str, Any]] = []
        for rel in paths:
            if len(out) >= limit:
                break
            try:
                path = store.file_path(project_id, rel)
                size = path.stat().st_size
            except Exception:  # noqa: BLE001 - 单个文件解析失败跳过
                continue
            if size <= 0 or size > max_bytes:
                continue
            out.append(
                {
                    "name": path.name,
                    "size": size,
                    "mime_type": mimetypes.guess_type(path.name)[0]
                    or "application/octet-stream",
                    "ref": str(path),
                }
            )
        return out


class _TurnMessageWriter:
    """渠道轮次会话消息落库：用户消息先落，助手回复按流式增量更新同一条消息。

    控制台 per-session SSE 轮询 ``session_message``；助手占位消息带
    ``meta.streaming=true``，收尾时更新为最终正文并去掉该标记，前端据此
    实时刷新并判断本轮结束。落库失败只告警，不影响模型执行与渠道出站。
    """

    def __init__(self, store: Any, session_id: str, *, channel: str) -> None:
        self.store = store
        self.session_id = session_id
        self.channel = channel
        self.message_id = ""
        self.content = ""
        self._flushed = ""
        self._last_flush = 0.0

    def persist_user(
        self, *, content: str, meta: dict[str, Any] | None = None,
        session_title: str = "",
    ) -> None:
        try:
            if content or (meta or {}).get("attachments"):
                self.store.append_message(self.session_id, "user", content, meta=meta)
            if session_title:
                self.store.ensure_session_title(self.session_id, session_title)
        except Exception:  # noqa: BLE001
            logger.warning(
                "渠道用户消息落库失败: channel=%s session=%s",
                self.channel, self.session_id, exc_info=True,
            )

    def turn(self) -> None:
        """新一轮模型调用：重置增量缓冲，避免把过程文本拼进最终回答。"""
        self.content = ""

    def push(self, delta: str) -> None:
        if not delta:
            return
        self.content += delta
        now = time.monotonic()
        if self.message_id and now - self._last_flush < _persist_interval_seconds():
            return
        self._flush(now)

    def _flush(self, now: float) -> None:
        text = self.content
        if not self.message_id and not text.strip():
            return
        try:
            if not self.message_id:
                mid = self.store.append_message(
                    self.session_id, "assistant", text,
                    meta={
                        "entry": "channel", "channel": self.channel, "streaming": True,
                    },
                )
                self.message_id = str(mid or "")
            elif text != self._flushed:
                self.store.update_message(self.session_id, self.message_id, text)
            self._flushed = text
            self._last_flush = now
        except Exception:  # noqa: BLE001
            logger.warning(
                "渠道助手消息流式落库失败: channel=%s session=%s",
                self.channel, self.session_id, exc_info=True,
            )

    def finish(self, final_text: Any, *, meta: dict[str, Any] | None = None) -> None:
        text = str(final_text or "")
        message_meta = {"entry": "channel", "channel": self.channel}
        if meta:
            message_meta.update(meta)
        try:
            if self.message_id:
                if not text:
                    text = self.content or self._flushed
                self.store.update_message(
                    self.session_id, self.message_id, text, meta=message_meta,
                )
                if text:
                    self._flushed = text
            elif text:
                mid = self.store.append_message(
                    self.session_id, "assistant", text, meta=message_meta,
                )
                self.message_id = str(mid or "")
                self._flushed = text
        except Exception:  # noqa: BLE001
            logger.warning(
                "渠道助手消息收尾落库失败: channel=%s session=%s",
                self.channel, self.session_id, exc_info=True,
            )


def _persist_interval_seconds() -> float:
    try:
        ms = int(os.environ.get("CQ_CHANNEL_STREAM_PERSIST_INTERVAL_MS", "100"))
    except ValueError:
        ms = 100
    return max(0, min(ms, 5000)) / 1000.0


def _model_observer(stream: Any, writer: Any | None = None) -> Any:
    """把模型 delta 观测转发给渠道流式 sink 与会话消息落库（失败不影响模型流）。"""

    async def observe(event: dict[str, Any]) -> None:
        try:
            if event.get("phase") == "start":
                for target in (stream, writer):
                    turn = getattr(target, "turn", None)
                    if turn is not None:
                        observed = turn()
                        if hasattr(observed, "__await__"):
                            await observed
                return
            text = str(event.get("text") or "")
            if not text:
                return
            for target in (stream, writer):
                push = getattr(target, "push", None)
                if push is not None:
                    observed = push(text)
                    if hasattr(observed, "__await__"):
                        await observed
        except Exception:  # noqa: BLE001 - 流式推送失败不打断模型调用
            pass

    return observe
