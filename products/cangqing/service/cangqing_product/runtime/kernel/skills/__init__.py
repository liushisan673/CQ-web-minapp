"""Skills 管理。"""

from cangqing_product.runtime.kernel.skills.generator import SkillGenerator
from cangqing_product.runtime.kernel.skills.importer import import_skills
from cangqing_product.runtime.kernel.skills.external import (
    ExternalSkillError,
    ExternalSkillStore,
    get_adapter,
    register_adapter,
    scan_package,
)
from cangqing_product.runtime.kernel.skills.office import install_office_skill
from cangqing_product.runtime.kernel.skills.signing import sign_payload, verify_signature
from cangqing_product.runtime.kernel.skills.store import SkillError, SkillStore

__all__ = ["SkillError", "SkillGenerator", "SkillStore", "import_skills", "install_office_skill",
           "sign_payload", "verify_signature", "ExternalSkillError", "ExternalSkillStore",
           "get_adapter", "register_adapter", "scan_package"]
