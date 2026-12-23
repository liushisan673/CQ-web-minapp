"""G4 外部技能源接入（docs/31）。

流程：搜索/热门发现（discovered）→ 下载（downloaded）→ 包安全校验 + 静态扫描
（verified / rejected）→ 生成人工审核任务 → 审核通过（approved）→ 安装到员工作为
外部技能（installed，默认禁用，记录来源/版本/许可证/checksum/签名）。

边界：
- 不做在线市场首页、不自动更新已安装技能、不自动执行外部脚本；
- zip 只做静态校验与解压白名单检查，代码技能依赖 G3.3 资源限制在运行时沙箱执行；
- 所有下载字节落运行时目录，数据库只存路径与摘要，不存大二进制。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.paths import repo_root
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

MAX_PACKAGE_BYTES = 10 * 1024 * 1024
MAX_FILES = 500
MAX_SINGLE_FILE = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_SCAN_FILE_BYTES = 512 * 1024

#: 静态扫描危险模式（外部技能默认不可信，命中即拒绝）
DANGEROUS_PATTERNS = (
    "os.system", "subprocess", "eval(", "exec(", "socket.", "rm -rf",
    "curl ", "wget ", "base64 -d", "<script", "powershell", "cmd.exe",
    "/etc/passwd", "shutil.rmtree", "os.remove", "open('/", 'open("/',
)
TEXT_SUFFIXES = (".md", ".txt", ".py", ".sh", ".js", ".ts", ".json", ".yaml", ".yml", ".toml")
CODE_SUFFIXES = (".py", ".sh", ".js", ".ts", ".ps1", ".bat")


class ExternalSkillError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _storage_root() -> Path:
    raw = os.environ.get("CQ_EXTERNAL_SKILLS_DIR", "").strip()
    return Path(raw) if raw else repo_root() / "runtime" / "external_skills"


def _safe_rel(name: str) -> str | None:
    raw = str(name or "").replace("\\", "/").lstrip("/")
    path = PurePosixPath(raw)
    if not raw or path.is_absolute() or ".." in path.parts:
        return None
    return path.as_posix()


def scan_package(raw: bytes) -> dict[str, Any]:
    """zip 包安全校验 + 静态扫描（不执行任何包内代码）。"""
    result: dict[str, Any] = {
        "ok": False,
        "reasons": [],
        "warnings": [],
        "files": 0,
        "total_bytes": 0,
        "has_code": False,
        "risky_patterns": [],
        "skill_files": [],
        "license_files": [],
    }
    if len(raw) > MAX_PACKAGE_BYTES:
        result["reasons"].append(f"技能包超过 {MAX_PACKAGE_BYTES // (1024 * 1024)}MB")
        return result
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        result["reasons"].append("zip 包损坏或不是合法 zip")
        return result
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_FILES:
            result["reasons"].append(f"zip 文件数超过 {MAX_FILES}")
            return result
        total = 0
        skill_md_count = 0
        for info in infos:
            if info.is_dir():
                continue
            safe = _safe_rel(info.filename)
            if safe is None:
                result["reasons"].append(f"压缩包包含非法路径: {info.filename}")
                continue
            if info.file_size > MAX_SINGLE_FILE:
                result["reasons"].append(f"单个文件超过 20MB: {safe}")
                continue
            try:
                data = archive.read(info)
            except Exception as exc:  # noqa: BLE001
                result["reasons"].append(f"读取 {safe} 失败: {exc}")
                continue
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                result["reasons"].append("技能包解压后超过 50MB")
                return result
            result["files"] += 1
            lowered = safe.lower()
            name = PurePosixPath(safe).name.lower()
            if name == "skill.md":
                skill_md_count += 1
            if lowered.endswith(("license", "license.md", "license.txt", "copying")):
                result["license_files"].append(safe)
            if lowered.endswith(CODE_SUFFIXES):
                result["has_code"] = True
            if lowered.endswith(CODE_SUFFIXES) or lowered.endswith(("skill.md", ".md")):
                result["skill_files"].append(safe)
            if lowered.endswith(TEXT_SUFFIXES) and len(data) <= MAX_SCAN_FILE_BYTES:
                text = data.decode("utf-8", errors="replace")
                for pattern in DANGEROUS_PATTERNS:
                    if pattern in text:
                        hit = f"{safe}: {pattern}"
                        if hit not in result["risky_patterns"]:
                            result["risky_patterns"].append(hit)
        result["total_bytes"] = total
        if skill_md_count == 0:
            result["reasons"].append("技能包缺少 SKILL.md")
        elif skill_md_count > 1:
            result["reasons"].append(f"技能包包含多个 SKILL.md（{skill_md_count}），暂只支持单技能包")
    if result["risky_patterns"]:
        result["reasons"].append(
            "静态扫描命中危险模式: " + ", ".join(result["risky_patterns"][:10])
        )
    if result["has_code"]:
        result["warnings"].append(
            "包含可执行脚本，安装后仍受 G3.3 资源限制与默认禁用约束，请在试跑后再启用"
        )
    result["ok"] = not result["reasons"]
    return result


# ------------------------------------------------------------------ adapters
class SkillSourceAdapter:
    provider = "base"

    async def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    async def trending(self, limit: int = 10) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    async def download(self, external_id: str, version: str = "") -> bytes:  # pragma: no cover
        raise NotImplementedError


def _normalize_item(raw: dict[str, Any], provider: str) -> dict[str, Any]:
    slug = str(
        raw.get("slug") or raw.get("id") or raw.get("external_id") or raw.get("name") or ""
    ).strip()
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    merged = {**metadata, **raw}
    return {
        "provider": provider,
        "external_id": slug,
        "name": str(merged.get("name") or merged.get("title") or slug).strip(),
        "description": str(merged.get("description") or merged.get("summary") or "").strip()[:2000],
        "version": str(
            merged.get("version") or merged.get("latest_version") or merged.get("latestVersion") or ""
        ).strip(),
        "source_url": str(
            merged.get("url") or merged.get("source_url") or merged.get("homepage") or merged.get("repo") or ""
        ).strip(),
        "license": str(merged.get("license") or merged.get("spdx") or "").strip(),
        "checksum": str(
            merged.get("content_hash") or merged.get("checksum") or merged.get("sha256") or ""
        ).strip(),
        "signature": str(merged.get("signature") or "").strip(),
    }


def _extract_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("items", "results", "skills", "data", "showcase"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if isinstance(value, dict):
                nested = _extract_items(value)
                if nested:
                    return nested
    return []


class SkillHubAdapter(SkillSourceAdapter):
    """SkillHub HTTP adapter（无需 npx）；base URL 可用环境变量覆盖。"""

    provider = "skillhub"

    def __init__(self, base_url: str | None = None, transport: Any = None, timeout: float = 20.0) -> None:
        self.base_url = (
            base_url or os.environ.get("CQ_SKILLHUB_API_BASE", "https://api.skillhub.cn")
        ).rstrip("/")
        self.transport = transport
        self.timeout = timeout

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        import httpx

        try:
            async with httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport,
                timeout=self.timeout, trust_env=False,
            ) as client:
                response = await client.get(path, params=params or {})
        except Exception as exc:  # noqa: BLE001
            raise ExternalSkillError(f"技能源 {self.provider} 不可达: {exc}") from exc
        if response.status_code >= 400:
            raise ExternalSkillError(
                f"技能源 {self.provider} 返回 HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ExternalSkillError("技能源返回非 JSON") from exc

    async def _get_bytes(self, path: str, params: dict[str, Any] | None = None) -> bytes:
        import httpx

        try:
            async with httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport,
                timeout=self.timeout, trust_env=False, follow_redirects=True,
            ) as client:
                response = await client.get(path, params=params or {})
        except Exception as exc:  # noqa: BLE001
            raise ExternalSkillError(f"技能下载失败（{self.provider}）: {exc}") from exc
        if response.status_code >= 400:
            raise ExternalSkillError(
                f"技能下载失败（{self.provider}）HTTP {response.status_code}"
            )
        return response.content

    async def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        payload = await self._get("/api/v1/search", {"q": query, "limit": limit})
        return [_normalize_item(item, self.provider) for item in _extract_items(payload)][:limit]

    async def trending(self, limit: int = 10) -> list[dict[str, Any]]:
        payload = await self._get("/api/v1/showcase/trending")
        return [_normalize_item(item, self.provider) for item in _extract_items(payload)][:limit]

    async def download(self, external_id: str, version: str = "") -> bytes:
        return await self._get_bytes(
            "/api/v1/download", {"slug": external_id, "version": version}
        )


class SkillsShAdapter(SkillSourceAdapter):
    """skills.sh adapter：仅搜索/热门；直装依赖外部 npx，仓库内不执行。"""

    provider = "skills_sh"

    def __init__(self, base_url: str | None = None, transport: Any = None, timeout: float = 20.0) -> None:
        self.base_url = (
            base_url or os.environ.get("CQ_SKILLS_SH_API_BASE", "https://skills.sh/api")
        ).rstrip("/")
        self.transport = transport
        self.timeout = timeout

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        import httpx

        try:
            async with httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport,
                timeout=self.timeout, trust_env=False,
            ) as client:
                response = await client.get(path, params=params or {})
        except Exception as exc:  # noqa: BLE001
            raise ExternalSkillError(f"技能源 {self.provider} 不可达: {exc}") from exc
        if response.status_code >= 400:
            raise ExternalSkillError(
                f"技能源 {self.provider} 返回 HTTP {response.status_code}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ExternalSkillError("技能源返回非 JSON") from exc

    async def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        payload = await self._get("/search", {"q": query, "limit": limit})
        return [_normalize_item(item, self.provider) for item in _extract_items(payload)][:limit]

    async def trending(self, limit: int = 10) -> list[dict[str, Any]]:
        payload = await self._get("/skills/trending/0")
        return [_normalize_item(item, self.provider) for item in _extract_items(payload)][:limit]

    async def download(self, external_id: str, version: str = "") -> bytes:
        raise ExternalSkillError(
            "skills.sh 直装依赖 npx，当前环境不自动执行；请改用 SkillHub 或上传 zip 导入"
        )


_ADAPTER_FACTORIES: dict[str, Any] = {
    "skillhub": SkillHubAdapter,
    "skills_sh": SkillsShAdapter,
}


def register_adapter(provider: str, factory: Any) -> None:
    """登记/覆盖技能源 adapter（测试注入或后续接 Anthropic/GitHub 源）。"""
    _ADAPTER_FACTORIES[provider] = factory


def get_adapter(provider: str, **kwargs: Any) -> SkillSourceAdapter:
    name = str(provider or "").strip().lower()
    factory = _ADAPTER_FACTORIES.get(name)
    if factory is None:
        raise ExternalSkillError(f"不支持的技能源: {provider}")
    if isinstance(factory, type):
        return factory(**kwargs)
    return factory(**kwargs)


# -------------------------------------------------------------------- store
class ExternalSkillStore:
    _COLUMNS = (
        "id, provider, external_id, name, description, version, source_url, license, "
        "checksum, signature, signature_alg, package_bytes, package_path, status, "
        "scan_result, installed_skill_id, installed_employee_id, review_id, created_by, "
        "created_at, updated_at"
    )

    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def _row(self, row: tuple) -> dict[str, Any]:
        return {
            "id": row[0],
            "provider": row[1],
            "external_id": row[2],
            "name": row[3],
            "description": row[4],
            "version": row[5],
            "source_url": row[6],
            "license": row[7],
            "checksum": row[8],
            "signature": row[9],
            "signature_alg": row[10],
            "package_bytes": int(row[11] or 0),
            "package_path": row[12] or "",
            "status": row[13],
            "scan_result": json_load(row[14], {}),
            "installed_skill_id": row[15] or "",
            "installed_employee_id": row[16] or "",
            "review_id": row[17] or "",
            "created_by": row[18] or "",
            "created_at": str(row[19] or ""),
            "updated_at": str(row[20] or ""),
        }

    def get(self, record_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {self._COLUMNS} FROM external_skill WHERE tenant_id = ? AND id = ?",
            (self.tenant_id, record_id),
        )
        return self._row(rows[0]) if rows else None

    def list(self, *, status: str | None = None, provider: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        conds, params = ["tenant_id = ?"], [self.tenant_id]
        if status:
            conds.append("status = ?")
            params.append(status)
        if provider:
            conds.append("provider = ?")
            params.append(provider)
        sql = (
            f"SELECT {self._COLUMNS} FROM external_skill WHERE "
            + " AND ".join(conds)
            + " ORDER BY updated_at DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit or 100), 500)))
        return [self._row(r) for r in self.db.query(sql, tuple(params))]

    def upsert_discovered(self, item: dict[str, Any], *, actor: str = "admin") -> dict[str, Any]:
        provider = str(item.get("provider") or "").strip()
        external_id = str(item.get("external_id") or "").strip()
        if not provider or not external_id:
            raise ExternalSkillError("技能源条目缺少 provider 或 external_id")
        version = str(item.get("version") or "").strip()
        rows = self.db.query(
            "SELECT id FROM external_skill WHERE tenant_id = ? AND provider = ? "
            "AND external_id = ? AND version = ?",
            (self.tenant_id, provider, external_id, version),
        )
        now = _now()
        if rows:
            record_id = rows[0][0]
            self.db.execute(
                "UPDATE external_skill SET name = ?, description = ?, source_url = ?, "
                "license = ?, checksum = ?, signature = ?, updated_at = ? "
                "WHERE tenant_id = ? AND id = ?",
                (
                    str(item.get("name") or ""), str(item.get("description") or ""),
                    str(item.get("source_url") or ""), str(item.get("license") or ""),
                    str(item.get("checksum") or ""), str(item.get("signature") or ""),
                    now, self.tenant_id, record_id,
                ),
            )
        else:
            record_id = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO external_skill (id, tenant_id, provider, external_id, name, "
                "description, version, source_url, license, checksum, signature, "
                "signature_alg, status, created_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record_id, self.tenant_id, provider, external_id,
                    str(item.get("name") or ""), str(item.get("description") or ""),
                    version, str(item.get("source_url") or ""), str(item.get("license") or ""),
                    str(item.get("checksum") or ""), str(item.get("signature") or ""),
                    "external" if item.get("signature") else "unsigned",
                    "discovered", actor or "", now, now,
                ),
            )
        return self.get(record_id) or {}

    async def discover(
        self, provider: str, *, query: str | None = None, trending: bool = False,
        limit: int = 10, actor: str = "admin", adapter: SkillSourceAdapter | None = None,
    ) -> list[dict[str, Any]]:
        source = adapter or get_adapter(provider)
        items = await source.trending(limit) if trending else await source.search(query or "", limit)
        records: list[dict[str, Any]] = []
        for item in items:
            item = {**item, "provider": provider}
            if not str(item.get("external_id") or "").strip():
                continue
            try:
                records.append(self.upsert_discovered(item, actor=actor))
            except ExternalSkillError:
                continue
        return records

    async def sync(
        self, record_id: str, *, actor: str = "admin", employee_id: str = "",
        adapter: SkillSourceAdapter | None = None,
    ) -> dict[str, Any]:
        """下载外部技能包、校验并生成审核任务。"""
        record = self.get(record_id)
        if record is None:
            raise ExternalSkillError("外部技能记录不存在")
        if record["status"] in ("approved", "installed"):
            raise ExternalSkillError("该技能已通过审核，无需重复同步")
        source = adapter or get_adapter(record["provider"])
        try:
            raw = await source.download(record["external_id"], record["version"])
        except ExternalSkillError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ExternalSkillError(f"下载失败: {exc}") from exc
        if len(raw) > MAX_PACKAGE_BYTES:
            raise ExternalSkillError(f"技能包超过 {MAX_PACKAGE_BYTES // (1024 * 1024)}MB")
        actual = hashlib.sha256(raw).hexdigest()
        metadata_checksum = str(record.get("checksum") or "").strip().lower()
        checksum_mismatch = bool(
            re.fullmatch(r"[0-9a-f]{64}", metadata_checksum) and metadata_checksum != actual
        )
        scan = scan_package(raw)
        if checksum_mismatch:
            scan["ok"] = False
            scan["reasons"].append("checksum 与技能源元数据不一致")
        target_dir = _storage_root() / self.tenant_id
        target_dir.mkdir(parents=True, exist_ok=True)
        package_path = target_dir / f"{record_id}.zip"
        package_path.write_bytes(raw)
        status = "verified" if scan["ok"] else "rejected"
        now = _now()
        self.db.execute(
            "UPDATE external_skill SET checksum = ?, package_bytes = ?, package_path = ?, "
            "scan_result = ?, status = ?, updated_at = ? WHERE tenant_id = ? AND id = ?",
            (
                actual, len(raw), str(package_path),
                json.dumps(scan, ensure_ascii=False), status, now,
                self.tenant_id, record_id,
            ),
        )
        review_id = record.get("review_id") or ""
        if status == "verified":
            from cangqing_product.runtime.review import HumanReviewStore, ReviewError

            reviews = HumanReviewStore(self.db, tenant_id=self.tenant_id)
            existing = None
            if review_id:
                existing = reviews.get(review_id)
            if existing is None or existing.get("status") != "pending":
                try:
                    review = reviews.create(
                        title=f"外部技能上线审核：{record['name'] or record['external_id']}",
                        question=(
                            f"是否允许外部技能「{record['name'] or record['external_id']}」"
                            f"（{record['provider']}:{record['external_id']}@{record['version']}）"
                            "通过审核并允许安装？"
                        ),
                        options=[
                            {"label": "通过", "value": "approve"},
                            {"label": "拒绝", "value": "reject"},
                        ],
                        allow_other=False,
                        multiple=False,
                        kind="external_skill",
                        employee_id=employee_id,
                        source_type="external_skill",
                        source_id=record_id,
                        source_meta={
                            "provider": record["provider"],
                            "external_id": record["external_id"],
                            "version": record["version"],
                            "checksum": actual,
                            "employee_id": employee_id,
                        },
                        created_by=actor,
                    )
                    review_id = review["id"]
                    self.db.execute(
                        "UPDATE external_skill SET review_id = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND id = ?",
                        (review_id, now, self.tenant_id, record_id),
                    )
                except ReviewError:
                    review_id = ""
        return {"external": self.get(record_id) or {}, "review_id": review_id}

    def reject(self, record_id: str, *, actor: str, reason: str = "") -> dict[str, Any]:
        record = self.get(record_id)
        if record is None:
            raise ExternalSkillError("外部技能记录不存在")
        if record["status"] == "installed":
            raise ExternalSkillError("已安装技能不能直接驳回")
        scan = dict(record.get("scan_result") or {})
        reasons = list(scan.get("reasons") or [])
        if reason:
            reasons.append(f"管理员驳回：{reason}")
        scan["reasons"] = reasons
        self.db.execute(
            "UPDATE external_skill SET status = 'rejected', scan_result = ?, updated_at = ? "
            "WHERE tenant_id = ? AND id = ?",
            (json.dumps(scan, ensure_ascii=False), _now(), self.tenant_id, record_id),
        )
        return self.get(record_id) or {}

    def approve(self, record_id: str, *, actor: str = "admin") -> dict[str, Any]:
        record = self.get(record_id)
        if record is None:
            raise ExternalSkillError("外部技能记录不存在")
        if record["status"] == "rejected":
            raise ExternalSkillError("未通过校验的技能不能审批通过")
        if record["status"] not in ("verified", "discovered", "downloaded"):
            raise ExternalSkillError("该技能当前状态无需审批")
        self.db.execute(
            "UPDATE external_skill SET status = 'approved', updated_at = ? "
            "WHERE tenant_id = ? AND id = ?",
            (_now(), self.tenant_id, record_id),
        )
        return self.get(record_id) or {}

    def install(
        self, record_id: str, *, employee_id: str, actor: str = "admin",
    ) -> dict[str, Any]:
        """安装已审批的外部技能（导入为 custom 技能，默认禁用，签名留档）。"""
        record = self.get(record_id)
        if record is None:
            raise ExternalSkillError("外部技能记录不存在")
        if record["status"] != "approved":
            raise ExternalSkillError("外部技能尚未通过人工审核")
        employee_id = str(employee_id or "").strip()
        if not employee_id:
            raise ExternalSkillError("必须指定安装到的员工")
        exists = self.db.query(
            "SELECT 1 FROM employee WHERE id = ? AND tenant_id = ?",
            (employee_id, self.tenant_id),
        )
        if not exists:
            raise ExternalSkillError("员工不存在")
        package_path = Path(record.get("package_path") or "")
        if not record.get("package_path") or not package_path.is_file():
            raise ExternalSkillError("技能包文件已丢失，请重新同步")
        raw = package_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != record.get("checksum"):
            raise ExternalSkillError("技能包校验失败（文件被修改）")
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore, import_skills
        from cangqing_product.runtime.kernel.skills.signing import sign_payload

        filename = f"{record['external_id'].replace('/', '_')}-{record['version'] or '0'}.zip"
        source_label = (
            f"external:{record['provider']}:{record['external_id']}@{record['version'] or 'latest'}"
        )
        try:
            result = import_skills(SkillStore(self.db), employee_id, filename, raw, actor=actor)
        except SkillError as exc:
            raise ExternalSkillError(str(exc)) from exc
        created = result.get("created") or []
        if len(created) != 1:
            detail = result.get("errors") or result.get("skipped") or []
            raise ExternalSkillError(
                "外部技能安装失败：" + ("; ".join(map(str, detail)) if detail else "未导入任何技能")
            )
        skill = created[0]
        now = _now()
        self.db.execute(
            "UPDATE skill SET source = ?, trust_level = 'external', enabled = 0, updated_at = ? "
            "WHERE tenant_id = ? AND employee_id = ? AND id = ?",
            (source_label, now, self.tenant_id, employee_id, skill["id"]),
        )
        checksum = hashlib.sha256(skill.get("instruction", "").encode("utf-8")).hexdigest()
        signed, alg = sign_payload({**skill, "checksum": checksum})
        self.db.execute(
            "UPDATE external_skill SET status = 'installed', installed_skill_id = ?, "
            "installed_employee_id = ?, signature = ?, signature_alg = ?, updated_at = ? "
            "WHERE tenant_id = ? AND id = ?",
            (
                skill["id"], employee_id, signed or record.get("signature", ""),
                alg if signed else record.get("signature_alg", "unsigned"),
                now, self.tenant_id, record_id,
            ),
        )
        return {
            "external": self.get(record_id) or {},
            "skill": SkillStore(self.db).get(employee_id, skill["id"]) or skill,
        }
