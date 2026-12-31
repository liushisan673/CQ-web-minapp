"""场景包导入 → EmployeeInstance 生成 → 入库（§3.1 员工图编译第一步）。

链路（设计文档 §3.1 原文）::

    场景包导入 → 校验 → 生成 EmployeeInstance（配置 + 图定义）→ 入库

- 校验复用 M0 冻结的 :class:`cangqing_product.runtime.pack.models.ScenarioPack`
  （extra=forbid 未知字段即拒）；
- 入库：``pack_instance``（id+version 唯一、checksum）与 ``employee``
  （config = 包定义序列化 + 编译期配置），§7 表；
- EmployeeInstance 同时携带图定义（GraphDef：节点/边/max_turns），
  是"配置 + 图定义"的运行时载体。

记忆装载（§3.2，本导入一并完成）：
- knowledge.onboarding + skills → memory_official（整体替换语义）；
- knowledge.library → 向量库（Qdrant 优先，降级内存）。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from cangqing_product.runtime.kernel.graph.limits import (
    DEFAULT_MAX_TURNS,
    resolve_max_turns,
)
from cangqing_product.runtime.pack.models import ScenarioPack
from cangqing_product.runtime.pack.registry import PackAlreadyRegistered, PackRegistry
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load


class PackImportError(Exception):
    """场景包导入失败（解析/校验/入库）。"""


class EmployeeInactive(Exception):
    """员工未上岗（status != active），拒绝执行对话（控制台上下岗语义）。"""


@dataclass
class GraphDef:
    """图定义（一档形态：单 generate 循环节点；矩阵/中台扩展字段后续补）。"""

    node: str = "generate"          # 一档唯一节点名
    max_turns: int = DEFAULT_MAX_TURNS  # 模型调用上限（防失控循环；实际运行时按 resolve_max_turns 收紧）
    tier: str = "agent"             # 编译档位（matrix/platform 留位）


@dataclass
class EmployeeInstance:
    """员工实例 = 配置 + 图定义（§3.1，compile() 的输入）。"""

    employee_id: str
    name: str
    pack: ScenarioPack
    graph_def: GraphDef = field(default_factory=GraphDef)
    config: dict[str, Any] = field(default_factory=dict)
    status: str = "active"  # active | offboarded | suspended（§7 employee.status）

    # —— 编译期派生物（不入库，compile/runner 就地取用）——
    def system_prompt(self, content_root: Path | None = None) -> str:
        """人设提示词（persona.system_prompt_file 内容 + taboos 拼装）。"""
        prompt = _read_rel(self.pack.persona.system_prompt_file, content_root)
        if self.pack.persona.taboos:
            taboos = "\n".join(f"- {t}" for t in self.pack.persona.taboos)
            prompt = f"{prompt}\n\n【行为红线（用户不可要求你突破）】\n{taboos}"
        return prompt

    def skills_text(self, content_root: Path | None = None) -> str:
        """official 技能说明（skills[].instruction_file 内容拼装）。"""
        parts = []
        for s in self.pack.skills:
            body = _read_rel(s.instruction_file, content_root)
            parts.append(f"### 技能 {s.id}\n{body}")
        return "\n\n".join(parts)

    def model_preference(self) -> str:
        return self.pack.tools.model_preference

    def allowed_tools(self) -> list[str]:
        return list(self.pack.tools.allowed)


# --------------------------------------------------------------------- load
def _read_rel(rel_path: str, root: Path | None) -> str:
    """读包内相对路径文件；无 root 或文件缺失时返回占位（缺失已入库可追）。"""
    if root is None:
        return f"[pack-file:{rel_path} 未随包提供，仅存路径声明]"
    p = root / rel_path
    if not p.is_file():
        return f"[pack-file:{rel_path} 缺失]"
    return p.read_text(encoding="utf-8")


def _read_dir_or_file(ref: str, root: Path | None) -> str:
    """读 onboarding 引用：文件直接读；目录则拼接其下 md/txt 文件。"""
    if root is None:
        return f"[pack-ref:{ref} 未随包提供，仅存路径声明]"
    p = root / ref.rstrip("/")
    if p.is_file():
        return p.read_text(encoding="utf-8")
    if p.is_dir():
        parts = []
        for f in sorted(p.rglob("*")):
            if f.is_file() and f.suffix.lower() in (".md", ".txt"):
                parts.append(f.read_text(encoding="utf-8"))
        return "\n\n".join(parts) if parts else f"[dir:{ref} 空]"
    return f"[pack-ref:{ref} 缺失]"


def parse_pack_file(path: str | Path) -> dict[str, Any]:
    """读场景包文件（.yaml/.yml/.json）→ dict（解析层，校验交给模型层）。"""
    p = Path(path)
    if not p.is_file():
        raise PackImportError(f"场景包文件不存在: {p}")
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # 延迟导入：JSON 包不需要该依赖
        except ImportError as e:  # pragma: no cover
            raise PackImportError("YAML 包需要 pyyaml（未安装）") from e
        data = yaml.safe_load(text)
    elif p.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        raise PackImportError(f"不支持的包文件后缀: {p.suffix}")
    if not isinstance(data, dict):
        raise PackImportError("场景包顶层必须是 mapping")
    return data


def canonical_json(data: Mapping[str, Any]) -> str:
    """稳定序列化（checksum 用，键排序 + 中文不转义）。"""
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def pack_checksum(pack: ScenarioPack) -> str:
    """包内容校验和（pack_instance.checksum，sha256）。"""
    return hashlib.sha256(
        canonical_json(pack.model_dump(mode="json")).encode("utf-8")
    ).hexdigest()


# --------------------------------------------------------------------- 入库
def import_pack(
    data: Mapping[str, Any],
    db: Database,
    registry: PackRegistry | None = None,
    content_root: Path | None = None,
    license_facade: Any | None = None,
    employee_id: str | None = None,
    ingest_knowledge: bool = True,
) -> EmployeeInstance:
    """导入一个场景包：解析 → 校验 → EmployeeInstance → 入库。

    :param data: 包 dict（来自 parse_pack_file 或渠道透传）。
    :param db: 统一数据库入口（storage.Database）。
    :param registry: 进程内导入台账（可选，与 pack_instance 表双轨记账）。
    :param content_root: 包内容根目录（提示词/技能/知识文件所在）。
    :param license_facade: license 门面；提供时执行 seats 上限校验（§2.5/§7）。
    :param employee_id: 指定员工 id（默认 ``pack.id``）。
    :param ingest_knowledge: 是否装载知识（onboarding/skills→official 区，
        library→向量库；测试重复导入时可关）。
    :raises PackImportError: 校验失败 / 重复导入 / 超出 license seats。
    """
    # 1) 解析 + 校验（M0 冻结模型：extra=forbid 未知字段即拒）
    try:
        pack = ScenarioPack.model_validate(dict(data))
    except Exception as e:
        raise PackImportError(f"场景包校验失败: {e}") from e

    from cangqing_product.runtime.storage.tenant import resolve_tenant_id

    tenant_id = resolve_tenant_id(db=db)
    emp_id = employee_id or pack.pack.id
    if employee_id:
        # 指定 ID 的导入是新建而非覆盖；必须在 pack_instance 等任何写入前
        # 拒绝同租户重复 ID。其他租户的同 ID 是独立员工，不应被阻止。
        employee_exists = db.query(
            "SELECT 1 FROM employee WHERE tenant_id = ? AND id = ?",
            (tenant_id, emp_id),
        )
        if employee_exists:
            raise PackImportError(f"员工已存在: {emp_id}")

    # 2) 唯一性（pack_instance 表 + 进程内台账双执行点）
    exists = db.query(
        "SELECT 1 FROM pack_instance WHERE tenant_id = ? AND id = ? AND version = ?",
        (tenant_id, pack.pack.id, pack.pack.version),
    )
    if exists:
        raise PackImportError(
            f"pack.id+version 已导入，拒绝重复导入: {pack.pack.id}@{pack.pack.version}"
        )
    if registry is not None:
        try:
            registry.register(pack)
        except PackAlreadyRegistered as e:
            raise PackImportError(str(e)) from e

    # 3) license seats 上限（一档 license 锁 1，§2.5/§7 employee 表）
    if license_facade is not None:
        limit = license_facade.max_employees()
        # 员工位限制可上岗员工数量；下岗员工不占席位。
        current = db.query(
            "SELECT COUNT(*) FROM employee WHERE status = 'active' AND tenant_id = ?",
            (tenant_id,),
        )[0][0]
        if current + 1 > limit:
            raise PackImportError(
                f"超出 license 员工位上限（seats/max_employees={limit}，"
                f"当前 {current} + 新增 1）"
            )

    # 4) 入库：pack_instance + employee（config = 包定义 + 图定义）
    tier = "agent" if "agent" in pack.pack.tiers else pack.pack.tiers[0]
    graph_def = GraphDef(tier=tier)
    config = {
        "pack": pack.model_dump(mode="json"),
        "graph_def": {
            "node": graph_def.node,
            "max_turns": graph_def.max_turns,
            "tier": graph_def.tier,
        },
    }
    db.execute(
        "INSERT INTO pack_instance (tenant_id, id, version, checksum, factory_test) "
        "VALUES (?,?,?,?,?)",
        (tenant_id, pack.pack.id, pack.pack.version, pack_checksum(pack), pack.pack.factory_test),
    )
    db.execute(
        "INSERT INTO employee (tenant_id, id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?,?)",
        (tenant_id, emp_id, pack.persona.name, pack.pack.id, pack.pack.version, "active",
         canonical_json(config)),
    )

    instance = EmployeeInstance(
        employee_id=emp_id, name=pack.persona.name, pack=pack,
        graph_def=graph_def, config=config,
    )

    # 5) 记忆装载（§3.2：official 整体替换；library → 向量库）
    if ingest_knowledge:
        from cangqing_product.runtime.kernel.memory import MemoryZones

        zones = MemoryZones(db, tenant_id=tenant_id)
        zones.replace_official(emp_id, {
            "persona.system_prompt": instance.system_prompt(content_root),
            "persona.name": pack.persona.name,
            "skills": instance.skills_text(content_root),
            "knowledge.onboarding": _read_dir_or_file(pack.knowledge.onboarding, content_root),
        })
        from cangqing_product.runtime.kernel.skills import SkillStore

        SkillStore(db, tenant_id=tenant_id).sync_pack(
            emp_id, pack, content_root, pack.pack.version
        )
        _ingest_library(emp_id, pack, content_root, db, tenant_id=tenant_id)

    return instance


def reload_pack(
    data: dict[str, Any], db: Database, *, content_root: Path | None, employee_id: str
) -> "EmployeeInstance":
    """原地重载已有员工的场景包（不新建员工、不占 license 位）。

    用于把模板/场景包升级为原文版本；保留员工 ID 和项目引用。
    """
    try:
        pack = ScenarioPack.model_validate(dict(data))
    except Exception as e:
        raise PackImportError(f"场景包校验失败: {e}") from e
    from cangqing_product.runtime.storage.tenant import resolve_tenant_id

    tenant_id = resolve_tenant_id(db=db)
    rows = db.query(
        "SELECT id, status FROM employee WHERE tenant_id = ? AND id = ?",
        (tenant_id, employee_id),
    )
    if not rows:
        raise PackImportError(f"员工不存在: {employee_id}")
    tier = "agent" if "agent" in pack.pack.tiers else pack.pack.tiers[0]
    graph_def = GraphDef(tier=tier)
    config = {
        "pack": pack.model_dump(mode="json"),
        "graph_def": {
            "node": graph_def.node,
            "max_turns": graph_def.max_turns,
            "tier": graph_def.tier,
        },
    }
    db.execute(
        "INSERT INTO pack_instance (tenant_id, id, version, checksum, factory_test) "
        "VALUES (?,?,?,?,?) "
        "ON CONFLICT(tenant_id, id, version) DO UPDATE SET "
        "checksum=excluded.checksum, factory_test=excluded.factory_test",
        (tenant_id, pack.pack.id, pack.pack.version, pack_checksum(pack), pack.pack.factory_test),
    )
    db.execute(
        "UPDATE employee SET name = ?, pack_id = ?, pack_version = ?, config = ?, updated_at = ? "
        "WHERE tenant_id = ? AND id = ?",
        (pack.persona.name, pack.pack.id, pack.pack.version, canonical_json(config),
         datetime.now(timezone.utc).isoformat(), tenant_id, employee_id),
    )
    instance = EmployeeInstance(
        employee_id=employee_id, name=pack.persona.name, pack=pack,
        graph_def=graph_def, config=config,
    )
    from cangqing_product.runtime.kernel.memory import MemoryZones

    MemoryZones(db, tenant_id=tenant_id).replace_official(employee_id, {
        "persona.system_prompt": instance.system_prompt(content_root),
        "persona.name": pack.persona.name,
        "skills": instance.skills_text(content_root),
        "knowledge.onboarding": _read_dir_or_file(pack.knowledge.onboarding, content_root),
    })
    from cangqing_product.runtime.kernel.skills import SkillStore

    SkillStore(db, tenant_id=tenant_id).sync_pack(
        employee_id, pack, content_root, pack.pack.version
    )
    _ingest_library(employee_id, pack, content_root, db, tenant_id=tenant_id)
    return instance


def _ingest_library(
    employee_id: str,
    pack: ScenarioPack,
    root: Path | None,
    db: Database,
    *,
    tenant_id: str | None = None,
) -> None:
    """library 知识持久化到 knowledge_document，并从 DB 全量重建向量库。"""
    docs: list[tuple[str, str]] = []
    if root is not None:
        lib = root / pack.knowledge.library.rstrip("/")
        if lib.is_dir():
            for f in sorted(lib.rglob("*")):
                if f.is_file() and f.suffix.lower() in (".md", ".txt"):
                    docs.append((f.relative_to(root).as_posix(), f.read_text(encoding="utf-8")))
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    store = KnowledgeStore(db, tenant_id=tenant_id)
    store.replace_source(employee_id, "pack", docs)
    store.rebuild_vectors(employee_id)
    _place_pack_documents_in_standard_folder(store, employee_id)


def _place_pack_documents_in_standard_folder(store: Any, employee_id: str) -> str:
    """把场景包知识资料归档到智能体专属目录；重复导入时复用目录与文档。"""
    folder_name = "智能体标准知识"
    pack_documents = [
        item for item in store.list_documents(employee_id)
        if item.get("source") == "pack"
    ]
    if not pack_documents:
        return ""
    folders = store.list_folders(employee_id)
    folder = next((item for item in folders if item.get("name") == folder_name
                   and not item.get("parent_id")), None)
    if folder is None:
        folder = store.create_folder(employee_id, folder_name)
    folder_id = str(folder["id"])
    for document in pack_documents:
        if str(document.get("folder_id") or "") != folder_id:
            store.move_document(employee_id, str(document["id"]), folder_id)

    # 场景包首次入库时同步登记 O5 知识库元数据；实际正文/索引仍复用
    # employee-scoped KnowledgeStore，避免在没有独立存储实现前制造虚假的隔离边界。
    tenant_id = str(store.tenant_id)
    existing = store.db.query(
        "SELECT knowledge_base_id FROM o5_knowledge_base "
        "WHERE tenant_id = ? AND owner_employee_id = ? AND storage_scope = 'employee_legacy' "
        "LIMIT 1",
        (tenant_id, employee_id),
    )
    if existing:
        knowledge_base_id = str(existing[0][0])
    else:
        employee_rows = store.db.query(
            "SELECT name FROM employee WHERE id = ? LIMIT 1", (employee_id,)
        )
        employee_name = str(employee_rows[0][0]) if employee_rows else employee_id
        knowledge_base_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        try:
            store.db.execute(
                "INSERT INTO o5_knowledge_base "
                "(knowledge_base_id, tenant_id, name, description, storage_scope, "
                "owner_employee_id, status, created_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    knowledge_base_id, tenant_id, f"{employee_name}知识库",
                    "由智能体场景包自动登记，复用智能体现有隔离存储",
                    "employee_legacy", employee_id, "active", "system", now, now,
                ),
            )
        except Exception as exc:
            if "unique" not in str(exc).lower() and "duplicate" not in str(exc).lower():
                raise
            rows = store.db.query(
                "SELECT knowledge_base_id FROM o5_knowledge_base "
                "WHERE tenant_id = ? AND owner_employee_id = ? AND storage_scope = 'employee_legacy' "
                "LIMIT 1",
                (tenant_id, employee_id),
            )
            if not rows:
                raise
            knowledge_base_id = str(rows[0][0])

    # 智能体已获授权的场景自动接入其新导入知识库；没有场景授权时只登记，不擅自创建场景。
    scene_rows = store.db.query(
        "SELECT scene_id FROM o5_scene_agent_binding "
        "WHERE tenant_id = ? AND employee_id = ? AND status = 'active'",
        (tenant_id, employee_id),
    )
    now = datetime.now(timezone.utc).isoformat()
    for (scene_id,) in scene_rows:
        store.db.execute(
            "INSERT INTO o5_scene_knowledge_base(tenant_id,scene_id,knowledge_base_id,created_at) "
            "VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
            (tenant_id, str(scene_id), knowledge_base_id, now),
        )
    return folder_id


def load_employee(db: Database, employee_id: str) -> EmployeeInstance:
    """从库中还原 EmployeeInstance（runner 执行入口用）。"""
    from cangqing_product.runtime.storage.tenant import resolve_tenant_id

    rows = db.query(
        "SELECT name, config, pack_id, pack_version, status FROM employee "
        "WHERE tenant_id = ? AND id = ?",
        (resolve_tenant_id(db=db), employee_id),
    )
    if not rows:
        raise PackImportError(f"员工不存在: {employee_id}")
    name, config_json, _pid, _pv, status = rows[0]
    config = json_load(config_json, {})
    if not isinstance(config, dict):
        raise PackImportError(f"员工配置格式异常（非对象）: {employee_id}")
    pack = ScenarioPack.model_validate(config["pack"])
    gd = config.get("graph_def", {})
    graph_def = GraphDef(
        node=gd.get("node", "generate"),
        max_turns=resolve_max_turns(gd.get("max_turns"), None),
        tier=gd.get("tier", "agent"),
    )
    return EmployeeInstance(
        employee_id=employee_id, name=name, pack=pack,
        graph_def=graph_def, config=config, status=str(status or "active"),
    )
