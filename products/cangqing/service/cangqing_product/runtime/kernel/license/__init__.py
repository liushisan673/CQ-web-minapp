"""kernel/license —— 验签 + claims 门面（§2.5，离线签名）。

M2：Ed25519 签发/验签、CQ_LICENSE_FILE/CQ_LICENSE_PUBLIC_KEY 装载；
license 是声明不是代码：内核读 claims 验签放行。
"""
from cangqing_product.runtime.kernel.license.facade import (
    DEV_LICENSE_PATH,
    LicenseFacade,
    LicenseNotLoaded,
)
from cangqing_product.runtime.kernel.license.models import (
    LicenseClaims,
    LicenseModules,
    LicenseQuota,
)
from cangqing_product.runtime.kernel.license.signing import generate_keypair, sign_claims
from cangqing_product.runtime.kernel.license.verifier import (
    Ed25519LicenseVerifier,
    LicenseVerificationError,
    LicenseVerifier,
)

__all__ = [
    "LicenseClaims", "LicenseModules", "LicenseQuota",
    "LicenseVerifier", "Ed25519LicenseVerifier", "LicenseVerificationError",
    "LicenseFacade", "LicenseNotLoaded", "DEV_LICENSE_PATH",
    "generate_keypair", "sign_claims",
]
