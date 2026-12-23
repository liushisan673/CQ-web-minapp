"""项目文件变更审查相关异常（均携带 HTTP 语义状态码与机器可读 code）。"""

from __future__ import annotations

from typing import Any


class ChangeError(Exception):
    status_code = 400
    code = "change_error"

    def __init__(
        self, message: str, *, status_code: int | None = None,
        code: str | None = None, details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        self.details = details or {}

    def payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {"detail": str(self), "code": self.code}
        data.update(self.details)
        return data


class ChangePermissionDenied(ChangeError):
    status_code = 403
    code = "permission_denied"


class ChangeConflict(ChangeError):
    status_code = 409
    code = "change_conflict"


class ChangeNotFound(ChangeError):
    status_code = 404
    code = "not_found"


class StagingConflict(ChangeError):
    status_code = 409
    code = "staging_conflict"


class IdempotencyConflict(ChangeError):
    status_code = 409
    code = "idempotency_conflict"


class IdempotencyInProgress(ChangeError):
    status_code = 409
    code = "idempotency_in_progress"


class ProjectLockBusy(ChangeError):
    status_code = 503
    code = "project_locked"


class ProjectLockTimeout(ProjectLockBusy):
    code = "project_lock_timeout"


class LockLost(ChangeError):
    status_code = 409
    code = "lock_lost"


class FenceMismatch(LockLost):
    code = "fence_mismatch"


class ManualRecoveryRequired(ChangeError):
    status_code = 503
    code = "manual_recovery_required"


class ApplyError(ChangeError):
    status_code = 500
    code = "apply_failed"


class IdempotentReplay(Exception):
    """幂等键命中首次已完成响应：路由层直接回放状态码与响应体。"""

    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        super().__init__("idempotent_replay")
        self.status_code = status_code
        self.body = body
