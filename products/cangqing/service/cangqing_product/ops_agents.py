"""运营端 · 内部智能体运营接口（复用苍擎员工/技能领域能力）。

前端只调用 ``/api/ops/agents*``；本模块先校验运营会话（``cq_ops_session``）
与运营权限码（``ops.agent.read`` / ``ops.agent.manage``），再以受控内部身份
转发到既有 kernel 组件（``console_api`` 的员工/技能实现），复用场景包上传
导入、提示词（official 区）修改、能力卡、上岗/下岗、技能 CRUD/启停/版本
回滚/测试/导入等标准逻辑，不复制第二套实现。

平台运营身份使用固定产品租户（``CQ_PRODUCT_TENANT``，默认 ``default``），
内部转发身份固定为租户管理员角色（``admin``），只在本进程内受控调用。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import uuid
import zipfile
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
from urllib.parse import quote, unquote

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from cangqing_product.ops import (
    _audit,
    _current_session,
    _forbidden,
    _ops_db,
    _password_change_required,
    _role_permissions,
    _storage_unavailable,
)


def _quote(value: str) -> str:
    return quote(str(value), safe="")


def create_ops_agents_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
    tenant_key: str | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    tenant = tenant_key or os.environ.get("CQ_PRODUCT_TENANT") or "default"
    router = APIRouter()

    def _require_ops(request: Request, permission: str):
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return None, error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return None, _password_change_required()
                _role_name, permissions = _role_permissions(db, account["role_id"])
                if permission not in permissions:
                    return None, _forbidden(f"缺少权限码：{permission}")
                return account, None
        except Exception:  # noqa: BLE001
            return None, _storage_unavailable()

    async def _forward(
        request: Request,
        method: str,
        upstream_path: str,
        *,
        permission: str,
        action: str,
        target_type: str = "ops_agent",
        target_id: str = "",
    ) -> Response:
        account, error = _require_ops(request, permission)
        if error is not None:
            return error
        assert account is not None

        headers: dict[str, str] = {
            "x-cq-user": account["username"],
            "x-cq-role": "admin",
            "x-cq-tenant-id": tenant,
        }
        if request.headers.get("idempotency-key"):
            headers["idempotency-key"] = str(request.headers["idempotency-key"])
        has_body = method not in ("GET", "HEAD", "OPTIONS")
        if has_body:
            content_type = request.headers.get("content-type")
            if content_type:
                headers["content-type"] = content_type
        body = await request.body() if has_body else None

        try:
            async with httpx.AsyncClient(
                base_url=base_url.rstrip("/"),
                transport=kernel_transport,
                timeout=60.0,
                trust_env=False,
            ) as client:
                # 合并上游路径自带的查询串与本次请求查询参数；httpx 的 params=
                # 会整段替换 URL 中的查询串，导致 ?employee_id= 被丢弃。
                query = str(request.query_params)
                target_path = (
                    f"{upstream_path}{'&' if '?' in upstream_path else '?'}{query}"
                    if query
                    else upstream_path
                )
                upstream = await client.request(
                    method,
                    target_path,
                    headers=headers,
                    content=body,
                )
        except httpx.HTTPError:
            return JSONResponse(
                {"detail": "内部能力服务暂不可用"}, status_code=502
            )

        response = Response(
            content=upstream.content, status_code=upstream.status_code
        )
        for header_name in ("content-type", "content-disposition", "cache-control"):
            header_value = upstream.headers.get(header_name)
            if header_value:
                response.headers[header_name] = header_value

        ok = upstream.status_code < 400
        try:
            with _ops_db() as db:
                _audit(
                    db,
                    request,
                    account_id=account["account_id"],
                    account_name=account["username"],
                    action=action,
                    target_type=target_type,
                    target_id=target_id,
                    after={
                        "method": method,
                        "path": upstream_path,
                        "status": upstream.status_code,
                    },
                    reason=unquote(str(request.headers.get("x-ops-reason", "")))[:500],
                    result="success" if ok else "failed",
                    error_summary="" if ok else f"http_{upstream.status_code}",
                )
        except Exception:  # noqa: BLE001 - 审计失败不阻断已返回的真实上游结果
            pass
        return response

    def _ensure_agent_knowledge_scope(employee_id: str, display_name: str = '') -> None:
        """将智能体登记到唯一的 O5 原生场景与专属知识库。"""
        _ensure_native_agent_knowledge_scope(employee_id, display_name)

    def _ensure_native_agent_knowledge_scene() -> str:
        """确保 O5 原生领域中始终只有一个固定智能体场景。"""
        from cangqing_product import knowledge_scenes

        now = datetime.now(timezone.utc).isoformat()
        with _ops_db() as db:
            rows = db.query(
                'SELECT id FROM knowledge_scene WHERE tenant_id=? AND scene_key=? LIMIT 1',
                (tenant, 'agent-knowledge'),
            )
            if rows:
                scene_id = str(rows[0][0])
            else:
                scene = knowledge_scenes.create_scene(
                    db,
                    tenant,
                    'system:agent-knowledge-sync',
                    {
                        'scene_key': 'agent-knowledge',
                        'name': '智能体场景',
                        'description': '全平台智能体共用的固定知识场景；每个智能体自动拥有独立知识库。',
                        'scene_type': 'education',
                        'metadata_schema': {'fields': []},
                        'retrieval_config': {},
                    },
                )
                scene_id = str(scene['id'])
            db.execute(
                "UPDATE knowledge_scene SET status='active',updated_by=?,updated_at=? WHERE tenant_id=? AND id=?",
                ('system:agent-knowledge-sync', now, tenant, scene_id),
            )
            return scene_id

    def _ensure_native_agent_knowledge_scope(employee_id: str, display_name: str = '') -> None:
        """在 O5 原生知识域创建固定场景、智能体专属知识库和身份绑定。

        该逻辑位于产品运营层；不修改 Core/Kernel。旧员工知识库继续保留，
        Agent 使用显式 hybrid 模式兼容既有场景包知识与新 O5 文档。
        """
        employee_id = str(employee_id or '').strip()
        if not employee_id:
            return
        from cangqing_product import knowledge_runtime, knowledge_scenes

        now = datetime.now(timezone.utc).isoformat()
        scene_key = 'agent-knowledge'
        with _ops_db() as db:
            scene_rows = db.query(
                'SELECT id FROM knowledge_scene WHERE tenant_id=? AND scene_key=? LIMIT 1',
                (tenant, scene_key),
            )
            if scene_rows:
                scene_id = str(scene_rows[0][0])
            else:
                scene = knowledge_scenes.create_scene(
                    db,
                    tenant,
                    'system:agent-knowledge-sync',
                    {
                        'scene_key': scene_key,
                        'name': '智能体场景',
                        'description': '全平台智能体共用的固定知识场景；每个智能体自动拥有独立知识库。',
                        'scene_type': 'education',
                        'metadata_schema': {'fields': []},
                        'retrieval_config': {},
                    },
                )
                scene_id = str(scene['id'])
            db.execute(
                "UPDATE knowledge_scene SET status='active',updated_by=?,updated_at=? WHERE tenant_id=? AND id=?",
                ('system:agent-knowledge-sync', now, tenant, scene_id),
            )

            base_key = 'agent-' + hashlib.sha256(employee_id.encode('utf-8')).hexdigest()[:24]
            base_rows = db.query(
                'SELECT id FROM knowledge_base WHERE tenant_id=? AND scene_id=? AND base_key=? LIMIT 1',
                (tenant, scene_id, base_key),
            )
            agent_name = str(display_name or employee_id).strip()[:100]
            if base_rows:
                base_id = str(base_rows[0][0])
                db.execute(
                    'UPDATE knowledge_base SET name=?,description=?,status=\'active\',updated_by=?,updated_at=? WHERE tenant_id=? AND scene_id=? AND id=?',
                    (agent_name, '智能体场景包知识与该智能体专属教育知识资产', 'system:agent-knowledge-sync', now, tenant, scene_id, base_id),
                )
            else:
                base = knowledge_scenes.create_base(
                    db,
                    tenant,
                    'system:agent-knowledge-sync',
                    scene_id,
                    {
                        'base_key': base_key,
                        'name': agent_name,
                        'description': '智能体场景包知识与该智能体专属教育知识资产',
                        'base_type': 'document',
                    },
                )
                base_id = str(base['id'])

            binding = db.query(
                'SELECT id,retrieval_profile FROM knowledge_scene_agent_binding WHERE tenant_id=? AND scene_id=? AND employee_id=? LIMIT 1',
                (tenant, scene_id, employee_id),
            )
            profile_data = {}
            if binding:
                try:
                    profile_data = json.loads(binding[0][1] or '{}')
                except (TypeError, ValueError):
                    profile_data = {}
            if not isinstance(profile_data, dict):
                profile_data = {}
            profile_data.update({
                'knowledge_base_ids': [base_id],
                'asset_auth': {
                    'types': ['document', 'standard', 'image', 'question', 'exam_paper', 'knowledge_point', 'graph'],
                    'export_enabled': True,
                },
            })
            profile = json.dumps(profile_data, ensure_ascii=False)
            if binding:
                db.execute(
                    "UPDATE knowledge_scene_agent_binding SET status='active',access_mode='read',retrieval_profile=?,revoked_at=NULL,revoked_by=NULL WHERE tenant_id=? AND id=?",
                    (profile, tenant, str(binding[0][0])),
                )
            else:
                db.execute(
                    'INSERT INTO knowledge_scene_agent_binding(id,tenant_id,scene_id,employee_id,access_mode,status,retrieval_profile,created_by,created_at) VALUES(?,?,?,?,?,\'active\',?,?,?)',
                    (knowledge_scenes.new_id(), tenant, scene_id, employee_id, 'read', profile, 'system:agent-knowledge-sync', now),
                )
            employee_exists = db.query(
                'SELECT 1 FROM employee WHERE tenant_id=? AND id=? LIMIT 1',
                (tenant, employee_id),
            )
            if employee_exists:
                access_mode = 'scene' if profile_data.get('pack_import_complete') else 'hybrid'
                knowledge_runtime.set_employee_access_mode(db, tenant, employee_id, access_mode)

    def _build_demo_pack_archive() -> bytes | None:
        pack_dir = Path(__file__).resolve().parents[4] / 'examples' / 'packs' / 'general-assistant'
        if not pack_dir.is_dir():
            return None
        buffer = io.BytesIO()
        try:
            with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
                for file_path in sorted(pack_dir.rglob('*')):
                    if file_path.is_file():
                        archive.write(file_path, file_path.relative_to(pack_dir).as_posix())
            return buffer.getvalue()
        except OSError:
            return None

    def _extract_uploaded_pack(content_type: str, body: bytes) -> tuple[str, bytes] | None:
        """从运营上传的 multipart 请求体中提取场景包原始 ZIP，不消费转发请求体。"""
        if not body or 'multipart/form-data' not in str(content_type or '').lower():
            return None
        try:
            message = BytesParser(policy=email_policy).parsebytes(
                f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode('latin-1') + body
            )
            for part in message.iter_parts():
                if part.get_content_disposition() != 'form-data':
                    continue
                if part.get_param('name', header='content-disposition') != 'file':
                    continue
                raw = part.get_payload(decode=True) or b''
                return str(part.get_filename() or 'agent-pack.zip'), raw
        except (ValueError, TypeError, UnicodeError):
            return None
        return None

    def _ingest_pack_attachments_to_o5(
        employee_id: str, archive_name: str, archive_bytes: bytes, actor: str,
    ) -> dict[str, int]:
        """把场景包 library 中非文本附件导入该智能体 O5 专属库；md/txt 仍由既有 Kernel 入库。"""
        result = {'documents': 0, 'images': 0, 'skipped': 0, 'failed': 0, 'document_failed': 0}
        document_ids: list[str] = []
        if not archive_bytes or not zipfile.is_zipfile(io.BytesIO(archive_bytes)):
            return result
        from cangqing_product import knowledge_assets, knowledge_images, knowledge_runtime, knowledge_scene_documents

        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
                entries = archive.infolist()
                if len(entries) > 10000 or sum(max(0, int(item.file_size)) for item in entries) > 500 * 1024 * 1024:
                    return {'documents': 0, 'images': 0, 'skipped': len(entries), 'failed': 1}
                manifest_info = next(
                    (item for item in entries if not item.is_dir() and PurePosixPath(item.filename.replace('\\', '/')).name == 'pack.yaml'),
                    None,
                )
                if manifest_info is None:
                    return result
                import yaml
                manifest = yaml.safe_load(archive.read(manifest_info)) or {}
                knowledge = manifest.get('knowledge') if isinstance(manifest, dict) else {}
                if not isinstance(knowledge, dict):
                    knowledge = {}
                library_value = str(knowledge.get('library') or '').strip()
                if not library_value:
                    return result
                library_path = PurePosixPath(library_value.replace('\\', '/'))
                pack_root = PurePosixPath(manifest_info.filename.replace('\\', '/')).parent
                if library_path.is_absolute() or '..' in library_path.parts:
                    return {'documents': 0, 'images': 0, 'skipped': 0, 'failed': 1}
                prefix = (pack_root / library_path).as_posix().rstrip('/') + '/'
                selected = []
                for item in entries:
                    name = PurePosixPath(item.filename.replace('\\', '/')).as_posix()
                    if item.is_dir() or not name.startswith(prefix):
                        continue
                    relative = name[len(prefix):]
                    relative_path = PurePosixPath(relative)
                    if not relative or relative_path.is_absolute() or '..' in relative_path.parts:
                        result['skipped'] += 1
                        continue
                    if item.file_size > 200 * 1024 * 1024:
                        result['skipped'] += 1
                        continue
                    selected.append((item, relative_path))
                if not selected:
                    return result

                scene_key = 'agent-knowledge'
                base_key = 'agent-' + hashlib.sha256(employee_id.encode('utf-8')).hexdigest()[:24]
                with _ops_db() as db:
                    scene_rows = db.query(
                        'SELECT id FROM knowledge_scene WHERE tenant_id=? AND scene_key=? LIMIT 1',
                        (tenant, scene_key),
                    )
                    if not scene_rows:
                        return {'documents': 0, 'images': 0, 'skipped': len(selected), 'failed': 1}
                    scene_id = str(scene_rows[0][0])
                    base_rows = db.query(
                        'SELECT id FROM knowledge_base WHERE tenant_id=? AND scene_id=? AND base_key=? LIMIT 1',
                        (tenant, scene_id, base_key),
                    )
                    if not base_rows:
                        return {'documents': 0, 'images': 0, 'skipped': len(selected), 'failed': 1}
                    base_id = str(base_rows[0][0])

                    def ensure_directory(name: str, parent_id: str = '') -> str:
                        rows = db.query(
                            'SELECT id FROM knowledge_directory WHERE tenant_id=? AND scene_id=? AND knowledge_base_id=? AND parent_id=? AND name=? LIMIT 1',
                            (tenant, scene_id, base_id, parent_id, name),
                        )
                        if rows:
                            return str(rows[0][0])
                        created = knowledge_assets.create_directory(
                            db, tenant, scene_id, actor,
                            {'name': name, 'parent_id': parent_id, 'node_type': 'custom'},
                            base_id,
                        )
                        return str(created['id'])

                    root_id = ensure_directory('智能体标准知识')
                    for item, relative_path in selected:
                        suffix = relative_path.suffix.lower()
                        try:
                            raw = archive.read(item)
                            if not raw:
                                result['skipped'] += 1
                                continue
                            parent_id = root_id
                            for segment in relative_path.parts[:-1]:
                                parent_id = ensure_directory(segment, parent_id)
                            file_name = relative_path.name
                            if suffix in ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'):
                                image = knowledge_images.create_image_from_upload(
                                    db, tenant, scene_id, actor,
                                    raw=raw,
                                    file_name=file_name,
                                    body={
                                        'knowledge_base_id': base_id,
                                        'title': PurePosixPath(file_name).stem,
                                        'image_type': 'unclassified',
                                        'tags': ['scenario_pack'],
                                    },
                                )
                                asset_id = str(image.get('asset_id') or '')
                                if asset_id:
                                    knowledge_assets.link_asset_to_directory(
                                        db, tenant, scene_id, parent_id, asset_id, actor, base_id,
                                    )
                                    result['images'] += 1
                                else:
                                    result['failed'] += 1
                            elif suffix in ('.md', '.txt', '.markdown', '.pdf', '.docx', '.xlsx', '.csv', '.json', '.yaml', '.yml', '.log'):
                                digest = hashlib.sha256(raw).hexdigest()
                                idempotency_key = 'pack-' + hashlib.sha256(
                                    f'{employee_id}:{relative_path.as_posix()}:{digest}'.encode('utf-8')
                                ).hexdigest()
                                uploaded = knowledge_scene_documents.upload_document(
                                    db, tenant, actor, scene_id, base_id,
                                    file_name=file_name,
                                    raw=raw,
                                    source='import',
                                    duplicate_mode='new_document',
                                    idempotency_key=idempotency_key,
                                )
                                document_id = str(uploaded.get('document_id') or '')
                                if document_id and document_id not in document_ids:
                                    document_ids.append(document_id)
                                asset = knowledge_assets.sync_document_asset(
                                    db, tenant, scene_id, document_id, actor=actor,
                                ) if document_id else None
                                asset_id = str((asset or {}).get('id') or '')
                                if asset_id:
                                    knowledge_assets.link_asset_to_directory(
                                        db, tenant, scene_id, parent_id, asset_id, actor, base_id,
                                    )
                                    result['documents'] += 1
                                else:
                                    result['failed'] += 1
                            else:
                                result['skipped'] += 1
                        except Exception:
                            result['failed'] += 1
                            if suffix in ('.md', '.txt', '.markdown', '.pdf', '.docx', '.xlsx', '.csv', '.json', '.yaml', '.yml', '.log'):
                                result['document_failed'] += 1

                    binding_rows = db.query(
                        'SELECT id,retrieval_profile FROM knowledge_scene_agent_binding WHERE tenant_id=? AND scene_id=? AND employee_id=? AND status=\'active\' LIMIT 1',
                        (tenant, scene_id, employee_id),
                    )
                    if binding_rows:
                        try:
                            profile_data = json.loads(binding_rows[0][1] or '{}')
                        except (TypeError, ValueError):
                            profile_data = {}
                        if not isinstance(profile_data, dict):
                            profile_data = {}
                        profile_data['pack_import_document_ids'] = document_ids
                        profile_data['pack_import_method'] = 'zip'
                        profile_data['pack_import_summary'] = dict(result)
                        profile_data['pack_import_document_failed'] = result['document_failed'] > 0
                        complete = not document_ids and result['document_failed'] == 0 and result['skipped'] == 0
                        if document_ids and result['document_failed'] == 0:
                            placeholders = ','.join('?' for _ in document_ids)
                            statuses = db.query(
                                f'SELECT id,status FROM knowledge_scene_document WHERE tenant_id=? AND scene_id=? AND knowledge_base_id=? AND id IN ({placeholders})',
                                (tenant, scene_id, base_id, *document_ids),
                            )
                            complete = len(statuses) == len(document_ids) and all(str(row[1]) == 'ready' for row in statuses)
                        profile_data['pack_import_complete'] = bool(complete)
                        profile_data['pack_import_pending'] = bool(document_ids) and not complete
                        db.execute(
                            'UPDATE knowledge_scene_agent_binding SET retrieval_profile=? WHERE tenant_id=? AND id=?',
                            (json.dumps(profile_data, ensure_ascii=False), tenant, str(binding_rows[0][0])),
                        )
                        employee_exists = db.query(
                            'SELECT 1 FROM employee WHERE tenant_id=? AND id=? LIMIT 1',
                            (tenant, employee_id),
                        )
                        if employee_exists:
                            knowledge_runtime.set_employee_access_mode(
                                db, tenant, employee_id, 'scene' if complete else 'hybrid',
                            )
                return result
        except Exception:
            return {'documents': 0, 'images': 0, 'skipped': 0, 'failed': 1}

    async def _migrate_legacy_pack_documents_to_o5(
        client: httpx.AsyncClient, employee_id: str, actor: str,
        pack_documents: list[dict[str, Any]], headers: dict[str, str],
    ) -> None:
        """把历史已导入的 pack Markdown/TXT 从 legacy KnowledgeStore 迁移到 O5。"""
        from cangqing_product import knowledge_assets, knowledge_runtime, knowledge_scene_documents

        with _ops_db() as db:
            scene_rows = db.query(
                "SELECT id FROM knowledge_scene WHERE tenant_id=? AND scene_key='agent-knowledge' LIMIT 1",
                (tenant,),
            )
            if not scene_rows:
                return
            scene_id = str(scene_rows[0][0])
            base_key = 'agent-' + hashlib.sha256(employee_id.encode('utf-8')).hexdigest()[:24]
            base_rows = db.query(
                'SELECT id FROM knowledge_base WHERE tenant_id=? AND scene_id=? AND base_key=? LIMIT 1',
                (tenant, scene_id, base_key),
            )
            binding_rows = db.query(
                'SELECT id,retrieval_profile FROM knowledge_scene_agent_binding WHERE tenant_id=? AND scene_id=? AND employee_id=? AND status=\'active\' LIMIT 1',
                (tenant, scene_id, employee_id),
            )
            if not base_rows or not binding_rows:
                return
            base_id = str(base_rows[0][0])
            try:
                profile_data = json.loads(binding_rows[0][1] or '{}')
            except (TypeError, ValueError):
                profile_data = {}
            if not isinstance(profile_data, dict):
                profile_data = {}
            if profile_data.get('pack_import_method') == 'zip' or profile_data.get('pack_import_complete') or (profile_data.get('pack_import_pending') and not profile_data.get('pack_import_document_failed')):
                return

            directory_rows = db.query(
                'SELECT id FROM knowledge_directory WHERE tenant_id=? AND scene_id=? AND knowledge_base_id=? AND parent_id=? AND name=? LIMIT 1',
                (tenant, scene_id, base_id, '', '智能体标准知识'),
            )
            if directory_rows:
                directory_id = str(directory_rows[0][0])
            else:
                directory = knowledge_assets.create_directory(
                    db, tenant, scene_id, actor,
                    {'name': '智能体标准知识', 'parent_id': '', 'node_type': 'custom'},
                    base_id,
                )
                directory_id = str(directory['id'])

            document_ids: list[str] = []
            skipped = 0
            failed = 0
            for legacy_doc in pack_documents:
                legacy_id = str(legacy_doc.get('id') or '')
                if not legacy_id:
                    skipped += 1
                    continue
                try:
                    detail_response = await client.get(
                        f'/knowledge/documents/{_quote(legacy_id)}',
                        params={'employee_id': employee_id},
                        headers=headers,
                    )
                    if detail_response.status_code >= 400:
                        failed += 1
                        continue
                    detail = detail_response.json()
                    content = str(detail.get('content') or '') if isinstance(detail, dict) else ''
                    file_name = str((detail or {}).get('filename') or legacy_doc.get('filename') or '场景包知识.md')
                    if not content.strip():
                        skipped += 1
                        continue
                    raw = content.encode('utf-8')
                    digest = hashlib.sha256(raw).hexdigest()
                    idempotency_key = 'legacy-pack-' + hashlib.sha256(
                        f'{employee_id}:{legacy_id}:{digest}'.encode('utf-8')
                    ).hexdigest()
                    uploaded = knowledge_scene_documents.upload_document(
                        db, tenant, actor, scene_id, base_id,
                        file_name=file_name,
                        raw=raw,
                        source='import',
                        duplicate_mode='new_document',
                        idempotency_key=idempotency_key,
                    )
                    document_id = str(uploaded.get('document_id') or '')
                    if not document_id:
                        failed += 1
                        continue
                    document_ids.append(document_id)
                    asset = knowledge_assets.sync_document_asset(
                        db, tenant, scene_id, document_id, actor=actor,
                    )
                    asset_id = str((asset or {}).get('id') or '')
                    if not asset_id:
                        failed += 1
                        continue
                    knowledge_assets.link_asset_to_directory(
                        db, tenant, scene_id, directory_id, asset_id, actor, base_id,
                    )
                except Exception:
                    failed += 1

            complete = bool(document_ids) and failed == 0 and skipped == 0
            if document_ids and failed == 0:
                placeholders = ','.join('?' for _ in document_ids)
                statuses = db.query(
                    f'SELECT id,status FROM knowledge_scene_document WHERE tenant_id=? AND scene_id=? AND knowledge_base_id=? AND id IN ({placeholders})',
                    (tenant, scene_id, base_id, *document_ids),
                )
                complete = len(statuses) == len(document_ids) and all(str(row[1]) == 'ready' for row in statuses)
            profile_data.update({
                'pack_import_document_ids': document_ids,
                'pack_import_method': 'legacy',
                'pack_import_summary': {
                    'documents': len(document_ids), 'images': 0, 'skipped': skipped, 'failed': failed,
                    'document_failed': failed,
                },
                'pack_import_document_failed': failed > 0,
                'pack_import_complete': bool(complete),
                'pack_import_pending': bool(document_ids) and not complete,
            })
            db.execute(
                'UPDATE knowledge_scene_agent_binding SET retrieval_profile=? WHERE tenant_id=? AND id=?',
                (json.dumps(profile_data, ensure_ascii=False), tenant, str(binding_rows[0][0])),
            )
            employee_exists = db.query(
                'SELECT 1 FROM employee WHERE tenant_id=? AND id=? LIMIT 1',
                (tenant, employee_id),
            )
            if employee_exists:
                knowledge_runtime.set_employee_access_mode(
                    db, tenant, employee_id, 'scene' if complete else 'hybrid',
                )

    async def _ensure_pack_knowledge_folder(employee_id: str, actor: str) -> None:
        """在产品层把场景包来源文档归入固定的智能体标准知识目录。"""
        employee_id = str(employee_id or '').strip()
        if not employee_id:
            return
        headers = {
            'x-cq-user': actor,
            'x-cq-role': 'admin',
            'x-cq-tenant-id': tenant,
        }
        try:
            async with httpx.AsyncClient(
                base_url=base_url.rstrip('/'), transport=kernel_transport,
                timeout=60.0, trust_env=False,
            ) as client:
                response = await client.get(
                    '/knowledge/documents', params={'employee_id': employee_id, 'page': 1, 'page_size': 100}, headers=headers
                )
                if response.status_code >= 400:
                    return
                payload = response.json()
                documents = list(payload.get('items', [])) if isinstance(payload, dict) else []
                total = int(payload.get('total') or len(documents)) if isinstance(payload, dict) else len(documents)
                for page in range(2, (total + 99) // 100 + 1):
                    page_response = await client.get(
                        '/knowledge/documents',
                        params={'employee_id': employee_id, 'page': page, 'page_size': 100},
                        headers=headers,
                    )
                    if page_response.status_code >= 400:
                        break
                    page_payload = page_response.json()
                    page_items = page_payload.get('items', []) if isinstance(page_payload, dict) else []
                    if not isinstance(page_items, list) or not page_items:
                        break
                    documents.extend(page_items)
                pack_documents = [
                    item for item in documents
                    if isinstance(item, dict) and str(item.get('source') or '').lower() in {'pack', 'scene_pack', 'agent_pack'}
                ]
                if not pack_documents:
                    return
                folder_response = await client.get(
                    '/knowledge/folders', params={'employee_id': employee_id}, headers=headers
                )
                if folder_response.status_code >= 400:
                    return
                folders_payload = folder_response.json()
                folders = folders_payload.get('items', []) if isinstance(folders_payload, dict) else []
                folder = next((item for item in folders if isinstance(item, dict) and item.get('name') == '智能体标准知识'), None)
                if folder is None:
                    created = await client.post(
                        '/knowledge/folders',
                        json={'employee_id': employee_id, 'name': '智能体标准知识', 'parent_id': None},
                        headers=headers,
                    )
                    if created.status_code >= 400:
                        return
                    created_payload = created.json()
                    folder = created_payload.get('folder') if isinstance(created_payload, dict) else None
                folder_id = str((folder or {}).get('id') or '')
                if not folder_id:
                    return
                for document in pack_documents:
                    doc_id = str(document.get('id') or '')
                    if not doc_id or str(document.get('folder_id') or '') == folder_id:
                        continue
                    await client.post(
                        f'/knowledge/documents/{_quote(doc_id)}/move',
                        json={'employee_id': employee_id, 'folder_id': folder_id},
                        headers=headers,
                    )
                await _migrate_legacy_pack_documents_to_o5(
                    client, employee_id, actor, pack_documents, headers,
                )
        except (httpx.HTTPError, ValueError, TypeError):
            return

    def _ensure_agent_metadata_from_response(response: Response) -> None:
        if response.status_code >= 400:
            return
        try:
            payload = json.loads(response.body or b'{}')
            items = payload.get('items') if isinstance(payload, dict) else None
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        employee_id = str(item.get('employee_id') or '')
                        _ensure_agent_knowledge_scope(employee_id, str(item.get('display_name') or item.get('name') or ''))
                return
            employee = payload.get('employee') if isinstance(payload, dict) else None
            if isinstance(employee, dict):
                _ensure_agent_knowledge_scope(str(employee.get('employee_id') or ''), str(employee.get('display_name') or employee.get('name') or ''))
        except (ValueError, TypeError, KeyError):
            return

    @router.post("/api/ops/knowledge/sync-agents")
    async def sync_knowledge_agents(request: Request) -> Response:
        response = await _forward(
            request,
            "GET",
            "/employees",
            permission="ops.knowledge.manage",
            action="ops.knowledge.agent_sync",
            target_type="ops_knowledge",
        )
        if response.status_code >= 400:
            return response
        _ensure_native_agent_knowledge_scene()
        _ensure_agent_metadata_from_response(response)
        account, _error = _require_ops(request, "ops.knowledge.manage")
        actor = str(account["username"]) if account is not None else "ops-agent-sync"
        try:
            payload = json.loads(response.body or b"{}")
            items = payload.get("items", []) if isinstance(payload, dict) else []
            synced = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                employee_id = str(item.get("employee_id") or "")
                if not employee_id:
                    continue
                await _ensure_pack_knowledge_folder(employee_id, actor)
                synced += 1
            return JSONResponse({"synced": synced, "scene_name": "智能体场景"})
        except (ValueError, TypeError):
            return JSONResponse({"detail": "智能体场景同步响应格式异常"}, status_code=502)

    # O5：知识场景只读智能体清单，使用知识权限，不要求拥有智能体配置权限。
    @router.get("/api/ops/knowledge/agents")
    async def list_knowledge_agents(request: Request) -> Response:
        response = await _forward(
            request,
            "GET",
            "/employees",
            permission="ops.knowledge.read",
            action="ops.knowledge.agent_list",
            target_type="ops_knowledge",
        )
        return response

    # ------------------------------------------------------- 智能体（员工）
    @router.get("/api/ops/agents")
    async def list_agents(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/employees",
            permission="ops.agent.read",
            action="ops.agent.list",
            target_type="ops_agent",
        )

    @router.post("/api/ops/agents")
    async def create_agent(request: Request) -> Response:
        response = await _forward(
            request,
            "POST",
            "/employees",
            permission="ops.agent.manage",
            action="ops.agent.create",
            target_type="ops_agent",
        )
        _ensure_agent_metadata_from_response(response)
        return response

    @router.post("/api/ops/agents/import")
    async def import_agent(request: Request) -> Response:
        _account, access_error = _require_ops(request, 'ops.agent.manage')
        if access_error is not None:
            return access_error
        request_body = await request.body()
        uploaded_pack = _extract_uploaded_pack(request.headers.get('content-type', ''), request_body)
        response = await _forward(
            request,
            "POST",
            "/employees/import",
            permission="ops.agent.manage",
            action="ops.agent.import_pack",
            target_type="ops_agent",
        )
        _ensure_agent_metadata_from_response(response)
        if response.status_code < 400:
            account, _error = _require_ops(request, 'ops.agent.manage')
            actor = str(account['username']) if account is not None else 'ops-agent-import'
            try:
                payload = json.loads(response.body or b'{}')
                employee = payload.get('employee', {}) if isinstance(payload, dict) else {}
                employee_id = str(employee.get('employee_id') or '')
                summary = None
                if uploaded_pack and employee_id:
                    summary = _ingest_pack_attachments_to_o5(employee_id, uploaded_pack[0], uploaded_pack[1], actor)
                await _ensure_pack_knowledge_folder(employee_id, actor)
                if summary is not None:
                    payload['knowledge_import'] = summary
                    response = JSONResponse(payload, status_code=response.status_code)
            except (ValueError, TypeError):
                pass
        return response

    @router.post("/api/ops/agents/import-demo")
    async def import_demo_agent(request: Request) -> Response:
        response = await _forward(
            request,
            "POST",
            "/employees/import-demo",
            permission="ops.agent.manage",
            action="ops.agent.import_demo",
            target_type="ops_agent",
        )
        _ensure_agent_metadata_from_response(response)
        if response.status_code < 400:
            account, _error = _require_ops(request, 'ops.agent.manage')
            actor = str(account['username']) if account is not None else 'ops-agent-import'
            try:
                payload = json.loads(response.body or b'{}')
                employee = payload.get('employee', {}) if isinstance(payload, dict) else {}
                employee_id = str(employee.get('employee_id') or '')
                demo_archive = _build_demo_pack_archive()
                summary = None
                if demo_archive and employee_id:
                    summary = _ingest_pack_attachments_to_o5(
                        employee_id, 'general-assistant.zip', demo_archive, actor,
                    )
                await _ensure_pack_knowledge_folder(employee_id, actor)
                if summary is not None and isinstance(payload, dict):
                    payload['knowledge_import'] = summary
                    response = JSONResponse(payload, status_code=response.status_code)
            except (ValueError, TypeError):
                pass
        return response

    @router.get("/api/ops/agents/{employee_id}/knowledge-sources")
    async def get_agent_knowledge_sources(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/knowledge/sources?employee_id={_quote(employee_id)}",
            permission="ops.agent.read",
            action="ops.agent.knowledge_sources",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}/knowledge-overview")
    async def get_agent_knowledge_overview(request: Request, employee_id: str) -> Response:
        folders_response = await _forward(
            request,
            "GET",
            f"/knowledge/folders?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.read",
            action="ops.knowledge.agent_knowledge_folders",
            target_id=employee_id,
        )
        if folders_response.status_code >= 400:
            return folders_response
        documents_response = await _forward(
            request,
            "GET",
            f"/knowledge/documents?employee_id={_quote(employee_id)}&page=1&page_size=100",
            permission="ops.knowledge.read",
            action="ops.knowledge.agent_knowledge_documents",
            target_id=employee_id,
        )
        if documents_response.status_code >= 400:
            return documents_response
        try:
            return JSONResponse({
                "folders": json.loads(folders_response.body or b"{}"),
                "documents": json.loads(documents_response.body or b"{}"),
            })
        except (ValueError, TypeError):
            return JSONResponse({"detail": "知识库响应格式异常"}, status_code=502)

    # O5：运营端按智能体员工作用域管理场景包附带知识文件。
    # 所有入口均停留在产品层代理，不修改 Core/Kernel 共享实现。
    @router.get("/api/ops/agents/{employee_id}/knowledge/documents")
    async def list_agent_knowledge_documents(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "GET",
            f"/knowledge/documents?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.read",
            action="ops.knowledge.documents_list",
            target_type="ops_knowledge_document",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}/knowledge/documents/{doc_id}")
    async def get_agent_knowledge_document(request: Request, employee_id: str, doc_id: str) -> Response:
        return await _forward(
            request, "GET",
            f"/knowledge/documents/{_quote(doc_id)}?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.read",
            action="ops.knowledge.document_detail",
            target_type="ops_knowledge_document",
            target_id=doc_id,
        )

    @router.get("/api/ops/agents/{employee_id}/knowledge/documents/{doc_id}/download")
    async def download_agent_knowledge_document(request: Request, employee_id: str, doc_id: str) -> Response:
        return await _forward(
            request, "GET",
            f"/knowledge/documents/{_quote(doc_id)}/download?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.read",
            action="ops.knowledge.document_download",
            target_type="ops_knowledge_document",
            target_id=doc_id,
        )

    @router.post("/api/ops/agents/{employee_id}/knowledge/upload")
    async def upload_agent_knowledge_document(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "POST",
            "/knowledge/upload",
            permission="ops.knowledge.manage",
            action="ops.knowledge.document_upload",
            target_type="ops_knowledge_document",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/knowledge/folders")
    async def create_agent_knowledge_folder(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "POST",
            "/knowledge/folders",
            permission="ops.knowledge.manage",
            action="ops.knowledge.folder_create",
            target_type="ops_knowledge_folder",
            target_id=employee_id,
        )

    @router.delete("/api/ops/agents/{employee_id}/knowledge/folders/{folder_id}")
    async def delete_agent_knowledge_folder(request: Request, employee_id: str, folder_id: str) -> Response:
        return await _forward(
            request, "DELETE",
            f"/knowledge/folders/{_quote(folder_id)}?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.manage",
            action="ops.knowledge.folder_delete",
            target_type="ops_knowledge_folder",
            target_id=folder_id,
        )

    @router.post("/api/ops/agents/{employee_id}/knowledge/documents/{doc_id}/move")
    async def move_agent_knowledge_document(request: Request, employee_id: str, doc_id: str) -> Response:
        return await _forward(
            request, "POST",
            f"/knowledge/documents/{_quote(doc_id)}/move",
            permission="ops.knowledge.manage",
            action="ops.knowledge.document_move",
            target_type="ops_knowledge_document",
            target_id=doc_id,
        )

    @router.delete("/api/ops/agents/{employee_id}/knowledge/documents/{doc_id}")
    async def delete_agent_knowledge_document(request: Request, employee_id: str, doc_id: str) -> Response:
        return await _forward(
            request, "DELETE",
            f"/knowledge/documents/{_quote(doc_id)}?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.manage",
            action="ops.knowledge.document_delete",
            target_type="ops_knowledge_document",
            target_id=doc_id,
        )

    @router.post("/api/ops/agents/{employee_id}/knowledge/rebuild")
    async def rebuild_agent_knowledge(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "POST",
            "/knowledge/rebuild",
            permission="ops.knowledge.manage",
            action="ops.knowledge.rebuild",
            target_type="ops_knowledge",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}/knowledge/retrieval")
    async def get_agent_knowledge_retrieval(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "GET",
            "/knowledge/retrieval",
            permission="ops.knowledge.read",
            action="ops.knowledge.retrieval_read",
            target_type="ops_knowledge",
            target_id=employee_id,
        )

    @router.put("/api/ops/agents/{employee_id}/knowledge/retrieval")
    async def update_agent_knowledge_retrieval(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "PUT",
            "/knowledge/retrieval",
            permission="ops.knowledge.manage",
            action="ops.knowledge.retrieval_update",
            target_type="ops_knowledge",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/knowledge/retrieval/test")
    async def test_agent_knowledge_retrieval(request: Request, employee_id: str) -> Response:
        return await _forward(
            request, "POST",
            "/knowledge/retrieval/test",
            permission="ops.knowledge.read",
            action="ops.knowledge.retrieval_test",
            target_type="ops_knowledge",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}")
    async def get_agent(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}",
            permission="ops.agent.read",
            action="ops.agent.detail",
            target_id=employee_id,
        )

    @router.patch("/api/ops/agents/{employee_id}")
    async def update_agent_capability(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "PATCH",
            f"/employees/{_quote(employee_id)}",
            permission="ops.agent.manage",
            action="ops.agent.capability_update",
            target_id=employee_id,
        )

    @router.put("/api/ops/agents/{employee_id}/prompt")
    async def update_agent_prompt(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/prompt",
            permission="ops.agent.manage",
            action="ops.agent.prompt_update",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/status")
    async def update_agent_status(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/status",
            permission="ops.agent.manage",
            action="ops.agent.status_update",
            target_id=employee_id,
        )

    # ------------------------------------------------------------ 技能配置
    @router.get("/api/ops/agents/{employee_id}/skills")
    async def list_skills(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills",
            permission="ops.agent.read",
            action="ops.agent.skill_list",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills")
    async def create_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills",
            permission="ops.agent.manage",
            action="ops.agent.skill_create",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/import")
    async def import_skills(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/import",
            permission="ops.agent.manage",
            action="ops.agent.skill_import",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/install-office")
    async def install_office_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/install-office",
            permission="ops.agent.manage",
            action="ops.agent.skill_install_office",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/generate")
    async def generate_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/generate",
            permission="ops.agent.manage",
            action="ops.agent.skill_generate",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/generations")
    async def list_skill_generations(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/generations",
            permission="ops.agent.read",
            action="ops.agent.skill_generations",
            target_id=employee_id,
        )

    @router.post(
        "/api/ops/agents/{employee_id}/skills/generations/{generation_id}/approve"
    )
    async def approve_skill_generation(
        request: Request, employee_id: str, generation_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/generations/{_quote(generation_id)}/approve",
            permission="ops.agent.manage",
            action="ops.agent.skill_generation_approve",
            target_id=employee_id,
        )

    @router.post(
        "/api/ops/agents/{employee_id}/skills/generations/{generation_id}/reject"
    )
    async def reject_skill_generation(
        request: Request, employee_id: str, generation_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/generations/{_quote(generation_id)}/reject",
            permission="ops.agent.manage",
            action="ops.agent.skill_generation_reject",
            target_id=employee_id,
        )

    @router.put("/api/ops/agents/{employee_id}/skills/{skill_id}")
    async def update_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}",
            permission="ops.agent.manage",
            action="ops.agent.skill_update",
            target_id=skill_id,
        )

    @router.delete("/api/ops/agents/{employee_id}/skills/{skill_id}")
    async def delete_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "DELETE",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}",
            permission="ops.agent.manage",
            action="ops.agent.skill_delete",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/enable")
    async def enable_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/enable",
            permission="ops.agent.manage",
            action="ops.agent.skill_enable",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/disable")
    async def disable_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/disable",
            permission="ops.agent.manage",
            action="ops.agent.skill_disable",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/revisions")
    async def skill_revisions(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/revisions",
            permission="ops.agent.read",
            action="ops.agent.skill_revisions",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/rollback")
    async def rollback_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/rollback",
            permission="ops.agent.manage",
            action="ops.agent.skill_rollback",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/test")
    async def test_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/test",
            permission="ops.agent.manage",
            action="ops.agent.skill_test",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/test-runs")
    async def skill_test_runs(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/test-runs",
            permission="ops.agent.read",
            action="ops.agent.skill_test_runs",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/dependencies")
    async def skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/dependencies",
            permission="ops.agent.read",
            action="ops.agent.skill_dependencies",
            target_id=skill_id,
        )

    @router.put("/api/ops/agents/{employee_id}/skills/{skill_id}/dependencies")
    async def update_skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/dependencies",
            permission="ops.agent.manage",
            action="ops.agent.skill_dependencies_update",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/overrides")
    async def skill_overrides(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/overrides",
            permission="ops.agent.read",
            action="ops.agent.skill_overrides",
            target_id=skill_id,
        )

    @router.put("/api/ops/agents/{employee_id}/skills/{skill_id}/overrides")
    async def update_skill_overrides(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/overrides",
            permission="ops.agent.manage",
            action="ops.agent.skill_override_set",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/install")
    async def install_skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/install",
            permission="ops.agent.manage",
            action="ops.agent.skill_install",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/publish")
    async def publish_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/publish",
            permission="ops.agent.manage",
            action="ops.agent.skill_publish",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/market/install")
    async def install_market_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/market/install",
            permission="ops.agent.manage",
            action="ops.agent.skill_market_install",
            target_id=employee_id,
        )

    @router.get("/api/ops/skills/market")
    async def skills_market(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/skills/market",
            permission="ops.agent.read",
            action="ops.agent.skill_market_list",
            target_type="ops_skill",
        )


    # ------------------------------------------------------- O5 知识场景管理
    def _o5_now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _o5_error(status: int, detail: str) -> JSONResponse:
        return JSONResponse({"detail": detail}, status_code=status)

    @router.get("/api/ops/knowledge/scenes")
    async def list_knowledge_scenes(request: Request) -> Response:
        account, error = _require_ops(request, "ops.knowledge.read")
        if error is not None:
            return error
        try:
            with _ops_db() as db:
                rows = db.query(
                    "SELECT s.scene_id,s.name,s.description,s.status,s.created_at,s.updated_at,"
                    "(SELECT COUNT(*) FROM o5_scene_knowledge_base b WHERE b.tenant_id=s.tenant_id AND b.scene_id=s.scene_id),"
                    "(SELECT COUNT(*) FROM o5_scene_agent_binding a WHERE a.tenant_id=s.tenant_id AND a.scene_id=s.scene_id AND a.status='active') "
                    "FROM o5_knowledge_scene s WHERE s.tenant_id=? ORDER BY s.updated_at DESC,s.scene_id",
                    (tenant,),
                )
            return JSONResponse({"items":[{"scene_id":str(r[0]),"name":str(r[1]),"description":str(r[2] or ""),"status":str(r[3]),"created_at":str(r[4]),"updated_at":str(r[5]),"knowledge_base_count":int(r[6]),"agent_count":int(r[7])} for r in rows]})
        except Exception:
            return _o5_error(500, "知识场景读取失败")

    @router.post("/api/ops/knowledge/scenes")
    async def create_knowledge_scene(request: Request) -> Response:
        account, error = _require_ops(request, "ops.knowledge.manage")
        if error is not None:
            return error
        try:
            body = await request.json()
            name = str(body.get("name") or "").strip()
            description = str(body.get("description") or "").strip()
            if name != "智能体场景":
                return _o5_error(409, "平台仅提供固定的“智能体场景”，不支持创建其他知识场景")
            if len(description) > 500:
                return _o5_error(422, "场景描述不能超过 500 字")
            with _ops_db() as db:
                existing = db.query(
                    "SELECT scene_id,name,description,status FROM o5_knowledge_scene WHERE tenant_id=? AND name=? LIMIT 1",
                    (tenant, "智能体场景"),
                )
                if existing:
                    row = existing[0]
                    return JSONResponse({"scene_id": str(row[0]), "name": str(row[1]), "description": str(row[2] or ""), "status": str(row[3])})
                scene_id, now = uuid.uuid4().hex, _o5_now()
                db.execute("INSERT INTO o5_knowledge_scene(scene_id,tenant_id,name,description,status,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                           (scene_id,tenant,name,description,"active",account["username"],now,now))
                _audit(db,request,account_id=account["account_id"],account_name=account["username"],action="ops.knowledge.scene_create",target_type="o5_knowledge_scene",target_id=scene_id,after={"name":name})
            return JSONResponse({"scene_id":scene_id,"name":name,"description":description,"status":"draft"},status_code=201)
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                return _o5_error(409, "同名知识场景已存在")
            return _o5_error(500, "知识场景创建失败")

    @router.get("/api/ops/knowledge/scenes/{scene_id}")
    async def get_knowledge_scene(request: Request, scene_id: str) -> Response:
        account, error = _require_ops(request, "ops.knowledge.read")
        if error is not None:
            return error
        with _ops_db() as db:
            rows = db.query("SELECT scene_id,name,description,status,created_at,updated_at FROM o5_knowledge_scene WHERE tenant_id=? AND scene_id=?",(tenant,scene_id))
            if not rows:
                return _o5_error(404,"知识场景不存在")
            kb = db.query(
                "SELECT k.knowledge_base_id,k.name,k.description,k.storage_scope,k.owner_employee_id,k.status,"
                "(SELECT COUNT(*) FROM knowledge_document d WHERE d.tenant_id=k.tenant_id AND d.employee_id=k.owner_employee_id),"
                "(SELECT COUNT(*) FROM knowledge_document d WHERE d.tenant_id=k.tenant_id AND d.employee_id=k.owner_employee_id AND d.ingest_status='ready' AND d.chunk_count>0) "
                "FROM o5_knowledge_base k JOIN o5_scene_knowledge_base x ON x.tenant_id=k.tenant_id AND x.knowledge_base_id=k.knowledge_base_id "
                "WHERE x.tenant_id=? AND x.scene_id=? ORDER BY k.name",
                (tenant,scene_id),
            )
            agents = db.query("SELECT employee_id,knowledge_access_mode,status FROM o5_scene_agent_binding WHERE tenant_id=? AND scene_id=? ORDER BY employee_id",(tenant,scene_id))
        r=rows[0]
        return JSONResponse({"scene":{"scene_id":str(r[0]),"name":str(r[1]),"description":str(r[2] or ""),"status":str(r[3]),"created_at":str(r[4]),"updated_at":str(r[5])},"knowledge_bases":[{"knowledge_base_id":str(x[0]),"name":str(x[1]),"description":str(x[2] or ""),"storage_scope":str(x[3]),"owner_employee_id":str(x[4] or ""),"status":str(x[5]),"document_count":int(x[6] or 0),"indexed_document_count":int(x[7] or 0)} for x in kb],"agents":[{"employee_id":str(x[0]),"knowledge_access_mode":str(x[1]),"status":str(x[2])} for x in agents]})

    @router.put("/api/ops/knowledge/scenes/{scene_id}/knowledge-bases")
    async def set_scene_knowledge_bases(request: Request, scene_id: str) -> Response:
        account, error = _require_ops(request, "ops.knowledge.manage")
        if error is not None:
            return error
        return _o5_error(409, "智能体场景的知识库由系统按智能体自动维护，不支持手动关联")
        try:
            body=await request.json()
            ids=body.get("knowledge_base_ids",[])
            if not isinstance(ids,list) or len(ids)>100 or any(not isinstance(x,str) or not x.strip() for x in ids):
                return _o5_error(422,"knowledge_base_ids 格式无效")
            ids=list(dict.fromkeys(x.strip() for x in ids))
            now=_o5_now()
            with _ops_db() as db:
                scene_rows=db.query("SELECT status FROM o5_knowledge_scene WHERE tenant_id=? AND scene_id=?",(tenant,scene_id))
                if not scene_rows:
                    return _o5_error(404,"知识场景不存在")
                if str(scene_rows[0][0])=="active" and not ids:
                    return _o5_error(409,"已启用场景不能移除全部知识库")
                if ids:
                    marks=",".join("?" for _ in ids)
                    found=db.query(
                        f"SELECT knowledge_base_id,owner_employee_id,status,storage_scope FROM o5_knowledge_base WHERE tenant_id=? AND knowledge_base_id IN ({marks})",
                        (tenant,*ids),
                    )
                    if len(found)!=len(ids):
                        return _o5_error(404,"部分知识库不存在")
                    if str(scene_rows[0][0])=="active":
                        usable=False
                        for _kb_id,owner,kb_status,scope in found:
                            if str(kb_status)!="active" or str(scope)!="employee_legacy" or not owner:
                                continue
                            docs=db.query(
                                "SELECT COUNT(*) FROM knowledge_document WHERE tenant_id=? AND employee_id=? AND ingest_status='ready' AND chunk_count>0",
                                (tenant,str(owner)),
                            )
                            if docs and int(docs[0][0] or 0)>0:
                                usable=True
                                break
                        if not usable:
                            return _o5_error(409,"已启用场景至少需要一个包含有效索引内容的知识库")
                db.execute("DELETE FROM o5_scene_knowledge_base WHERE tenant_id=? AND scene_id=?",(tenant,scene_id))
                for kb_id in ids:
                    db.execute("INSERT INTO o5_scene_knowledge_base(tenant_id,scene_id,knowledge_base_id,created_at) VALUES(?,?,?,?)",(tenant,scene_id,kb_id,now))
                db.execute("UPDATE o5_knowledge_scene SET updated_at=? WHERE tenant_id=? AND scene_id=?",(now,tenant,scene_id))
                _audit(db,request,account_id=account["account_id"],account_name=account["username"],action="ops.knowledge.scene_knowledge_bases_set",target_type="o5_knowledge_scene",target_id=scene_id,after={"knowledge_base_ids":ids})
            return JSONResponse({"scene_id":scene_id,"knowledge_base_ids":ids})
        except Exception:
            return _o5_error(500,"场景知识库关联失败")

    @router.put("/api/ops/knowledge/scenes/{scene_id}/agents")
    async def set_scene_agents(request: Request, scene_id: str) -> Response:
        account, error = _require_ops(request, "ops.knowledge.manage")
        if error is not None:
            return error
        return _o5_error(409, "智能体场景的智能体绑定由系统自动维护，不支持手动授权")
        try:
            body=await request.json()
            items=body.get("agents",[])
            if not isinstance(items,list) or len(items)>200:
                return _o5_error(422,"agents 格式无效")
            clean=[]
            for item in items:
                if not isinstance(item,dict): return _o5_error(422,"智能体授权项格式无效")
                employee_id=str(item.get("employee_id") or "").strip()
                mode=str(item.get("knowledge_access_mode") or "scene")
                if not employee_id or mode not in ("legacy","scene","hybrid"): return _o5_error(422,"智能体或知识访问模式无效")
                clean.append((employee_id,mode))
            clean=list({x[0]:x for x in clean}.values())
            now=_o5_now()
            with _ops_db() as db:
                if not db.query("SELECT 1 FROM o5_knowledge_scene WHERE tenant_id=? AND scene_id=?",(tenant,scene_id)):
                    return _o5_error(404,"知识场景不存在")
                for employee_id, _mode in clean:
                    if not db.query("SELECT 1 FROM employee WHERE id=?", (employee_id,)):
                        return _o5_error(404, "智能体不存在：" + employee_id)
                db.execute("DELETE FROM o5_scene_agent_binding WHERE tenant_id=? AND scene_id=?",(tenant,scene_id))
                for employee_id,mode in clean:
                    db.execute("INSERT INTO o5_scene_agent_binding(tenant_id,scene_id,employee_id,knowledge_access_mode,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(tenant,scene_id,employee_id,mode,"active",now,now))
                db.execute("UPDATE o5_knowledge_scene SET updated_at=? WHERE tenant_id=? AND scene_id=?",(now,tenant,scene_id))
                _audit(db,request,account_id=account["account_id"],account_name=account["username"],action="ops.knowledge.scene_agents_set",target_type="o5_knowledge_scene",target_id=scene_id,after={"agents":[{"employee_id":x[0],"knowledge_access_mode":x[1]} for x in clean]})
            return JSONResponse({"scene_id":scene_id,"agents":[{"employee_id":x[0],"knowledge_access_mode":x[1]} for x in clean]})
        except Exception:
            return _o5_error(500,"智能体授权更新失败")


    @router.put("/api/ops/knowledge/scenes/{scene_id}/status")
    async def set_knowledge_scene_status(request: Request, scene_id: str) -> Response:
        account,error=_require_ops(request,"ops.knowledge.manage")
        if error is not None: return error
        try:
            body=await request.json()
            status=str(body.get("status") or "")
            if status != "active":
                return _o5_error(409,"固定的“智能体场景”保持启用状态，不支持停用或归档")
            with _ops_db() as db:
                scene=db.query("SELECT scene_id FROM o5_knowledge_scene WHERE tenant_id=? AND scene_id=?",(tenant,scene_id))
                if not scene: return _o5_error(404,"知识场景不存在")
                if status=="active":
                    bases=db.query("SELECT k.knowledge_base_id,k.storage_scope,k.owner_employee_id,k.status FROM o5_knowledge_base k JOIN o5_scene_knowledge_base x ON x.tenant_id=k.tenant_id AND x.knowledge_base_id=k.knowledge_base_id WHERE x.tenant_id=? AND x.scene_id=?",(tenant,scene_id))
                    valid=[]
                    for kb_id,scope,owner,kb_status in bases:
                        if str(kb_status)!="active" or str(scope)!="employee_legacy" or not owner: continue
                        docs=db.query("SELECT COUNT(*) FROM knowledge_document WHERE tenant_id=? AND employee_id=? AND ingest_status='ready' AND chunk_count>0",(tenant,str(owner)))
                        if docs and int(docs[0][0] or 0)>0: valid.append(str(kb_id))
                    if not valid:
                        return _o5_error(409,"场景启用失败：至少关联一个已索引且包含有效内容的知识库")
                now=_o5_now()
                db.execute("UPDATE o5_knowledge_scene SET status=?,updated_at=? WHERE tenant_id=? AND scene_id=?",(status,now,tenant,scene_id))
                _audit(db,request,account_id=account["account_id"],account_name=account["username"],action="ops.knowledge.scene_status_set",target_type="o5_knowledge_scene",target_id=scene_id,after={"status":status})
            return JSONResponse({"scene_id":scene_id,"status":status})
        except Exception:
            return _o5_error(500,"知识场景状态更新失败")

    @router.get("/api/ops/knowledge/bases")
    async def list_knowledge_bases(request: Request) -> Response:
        account,error=_require_ops(request,"ops.knowledge.read")
        if error is not None: return error
        with _ops_db() as db:
            rows=db.query(
                "SELECT k.knowledge_base_id,k.name,k.description,k.storage_scope,k.owner_employee_id,k.status,k.created_at,k.updated_at,"
                "(SELECT COUNT(*) FROM knowledge_document d WHERE d.tenant_id=k.tenant_id AND d.employee_id=k.owner_employee_id),"
                "(SELECT COUNT(*) FROM knowledge_document d WHERE d.tenant_id=k.tenant_id AND d.employee_id=k.owner_employee_id AND d.ingest_status='ready' AND d.chunk_count>0) "
                "FROM o5_knowledge_base k WHERE k.tenant_id=? ORDER BY k.updated_at DESC,k.name",
                (tenant,),
            )
        return JSONResponse({"items":[{"knowledge_base_id":str(r[0]),"name":str(r[1]),"description":str(r[2] or ""),"storage_scope":str(r[3]),"owner_employee_id":str(r[4] or ""),"status":str(r[5]),"created_at":str(r[6]),"updated_at":str(r[7]),"document_count":int(r[8] or 0),"indexed_document_count":int(r[9] or 0)} for r in rows]})

    @router.post("/api/ops/knowledge/bases")
    async def create_knowledge_base(request: Request) -> Response:
        account,error=_require_ops(request,"ops.knowledge.manage")
        if error is not None: return error
        return _o5_error(409, "知识库随智能体自动创建，不支持手动新建")
        try:
            body=await request.json()
            name=str(body.get("name") or "").strip()
            description=str(body.get("description") or "").strip()
            scope=str(body.get("storage_scope") or "employee_legacy")
            owner=str(body.get("owner_employee_id") or "").strip()
            if not name or len(name)>80 or scope != "employee_legacy" or not owner:
                return _o5_error(422,"知识库名称、存储范围或所属智能体无效")
            kb_id,now=uuid.uuid4().hex,_o5_now()
            with _ops_db() as db:
                if not db.query("SELECT 1 FROM employee WHERE id=?",(owner,)):
                    return _o5_error(404,"所属智能体不存在")
                db.execute("INSERT INTO o5_knowledge_base(knowledge_base_id,tenant_id,name,description,storage_scope,owner_employee_id,status,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",(kb_id,tenant,name,description,scope,owner,"active",account["username"],now,now))
                _audit(db,request,account_id=account["account_id"],account_name=account["username"],action="ops.knowledge.base_create",target_type="o5_knowledge_base",target_id=kb_id,after={"name":name,"storage_scope":scope,"owner_employee_id":owner})
            return JSONResponse({"knowledge_base_id":kb_id,"name":name,"description":description,"storage_scope":scope,"owner_employee_id":owner,"status":"active"},status_code=201)
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                return _o5_error(409,"该智能体已关联一个旧版隔离知识库；请复用现有知识库")
            return _o5_error(500,"知识库创建失败")

    return router
