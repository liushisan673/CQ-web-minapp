"""O5 解析任务资源保护：解析并发槽位 + 系统内存水位等待 + 等待队列上限。

设计目标（WP11）：
- 解析并发默认 2（``knowledge_parsing.parse_concurrency``，可由运营端/环境变量调整）；
- 在解析阶段进入前申请槽位，避免多个大教材同时占满 CPU/内存；
- 系统内存使用率超过水位（默认 85%）时等待/降级为排队，超过队列上限或等待超时返回
  可重试错误 ``ParseResourceBusy``（由入库流水线标记失败并允许重试）；
- 不引入新的任务系统，仅做线程内资源闸门；统计等待/内存/槽位信息写回解析结果。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import threading
import time
from typing import Any

from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings


class ParseResourceBusy(RuntimeError):
    """解析资源不足/排队超限，可重试。"""

    code = "KNOWLEDGE_RESOURCE_BUSY"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD),
        ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _memory_status() -> tuple[float, float]:
    """返回 (使用率百分比, 可用物理内存 MB)；无法获取返回 (0, 0)。"""
    try:
        if os.name == "nt":
            status = _MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(status)
            kernel32 = ctypes.windll.kernel32
            kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
            kernel32.GlobalMemoryStatusEx.restype = wt.BOOL
            if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(float(status.dwMemoryLoad), 2), round(status.ullAvailPhys / (1024 * 1024), 1)
            return 0.0, 0.0
        total = available = 0
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    available = int(line.split()[1])
        if total > 0:
            return round((total - available) * 100.0 / total, 2), round(available / 1024.0, 1)
    except Exception:  # noqa: BLE001
        return 0.0, 0.0
    return 0.0, 0.0


def system_memory_percent() -> float:
    return _memory_status()[0]


def system_available_memory_mb() -> float:
    return _memory_status()[1]


class _SemaphoreRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sem: threading.BoundedSemaphore | None = None
        self._size = 0

    def get(self, size: int) -> threading.BoundedSemaphore:
        with self._lock:
            if self._sem is None or self._size != size:
                self._sem = threading.BoundedSemaphore(max(1, int(size)))
                self._size = max(1, int(size))
            return self._sem


_SEMAPHORES = _SemaphoreRegistry()
_WAITING = {"count": 0}
_WAIT_LOCK = threading.Lock()


class ParseSlot:
    """解析资源槽位上下文管理器；``metrics`` 可供流水线写回运行记录。"""

    def __init__(
        self, *,
        db: Any = None,
        queue_timeout_seconds: float = 300.0,
        memory_wait_seconds: float = 5.0,
        poll_seconds: float = 0.25,
    ) -> None:
        self.db = db
        self.queue_timeout_seconds = float(queue_timeout_seconds)
        self.memory_wait_seconds = float(memory_wait_seconds)
        self.poll_seconds = float(poll_seconds)
        self.metrics: dict[str, Any] = {}
        self._acquired = False
        self._sem: threading.BoundedSemaphore | None = None

    def __enter__(self) -> "ParseSlot":
        cfg = parsing_settings.get_parsing_settings(self.db)
        concurrency = int(cfg.get("parse_concurrency") or 2)
        max_queue = int(cfg.get("max_queue") or 20)
        watermark = int(cfg.get("memory_high_watermark_percent") or 85)
        started = time.perf_counter()
        mem = system_memory_percent()
        # 队列上限保护（避免无限排队占满工作线程）
        with _WAIT_LOCK:
            waiting = _WAITING["count"]
            if waiting >= max_queue:
                self.metrics = {
                    "parse_concurrency": concurrency,
                    "max_queue": max_queue,
                    "memory_percent": mem,
                    "memory_watermark_percent": watermark,
                    "queue_rejected": True,
                    "waited_ms": round((time.perf_counter() - started) * 1000, 2),
                }
                raise ParseResourceBusy(
                    f"解析任务排队已满（等待 {waiting} >= 上限 {max_queue}），请稍后重试"
                )
            _WAITING["count"] += 1
        try:
            semaphore = _SEMAPHORES.get(concurrency)
            if not semaphore.acquire(timeout=self.queue_timeout_seconds):
                raise ParseResourceBusy(
                    f"等待解析并发槽位超时（并发={concurrency}，超时={self.queue_timeout_seconds:.0f}s）"
                )
            self._acquired = True
            self._sem = semaphore
            slot_waited_ms = round((time.perf_counter() - started) * 1000, 2)
            # 内存水位保护：超水位时短暂等待回落；仍高则继续但在 metrics 标记 memory_pressure，
            # 仅当物理可用内存低于硬下限（默认 256MB，可配）或等待槽位超时才返回可重试 busy，
            # 避免 Windows dwMemoryLoad 偏高时误阻塞全部解析任务。
            mem_wait_start = time.perf_counter()
            memory_waited_ms = 0.0
            while watermark and mem >= watermark:
                if time.perf_counter() - mem_wait_start >= self.memory_wait_seconds:
                    break
                time.sleep(self.poll_seconds)
                mem = system_memory_percent()
                memory_waited_ms = round((time.perf_counter() - mem_wait_start) * 1000, 2)
            available_mb = system_available_memory_mb()
            hard_floor_mb = int(os.environ.get("CQ_KB_PARSE_MIN_AVAILABLE_MB", "256") or 256)
            memory_pressure = bool(watermark and mem >= watermark)
            if hard_floor_mb > 0 and 0 < available_mb < hard_floor_mb:
                raise ParseResourceBusy(
                    f"系统可用内存过低（{available_mb:.0f}MB < 下限 {hard_floor_mb}MB），解析任务稍后重试"
                )
            self.metrics = {
                "parse_concurrency": concurrency,
                "max_queue": max_queue,
                "memory_percent": mem,
                "available_memory_mb": available_mb,
                "memory_watermark_percent": watermark,
                "slot_waited_ms": slot_waited_ms,
                "memory_waited_ms": memory_waited_ms,
                "waited_ms": round((time.perf_counter() - started) * 1000, 2),
                "memory_waited": bool(memory_waited_ms > 0),
                "memory_pressure": memory_pressure,
            }
            return self
        except Exception:
            if self._acquired:
                semaphore.release()
                self._acquired = False
            raise
        finally:
            with _WAIT_LOCK:
                _WAITING["count"] = max(0, _WAITING["count"] - 1)

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        if self._acquired:
            self._acquired = False
            sem = self._sem
            self._sem = None
            if sem is not None:
                try:
                    sem.release()
                except ValueError:
                    pass
        return None


def parse_slot(**kwargs: Any) -> ParseSlot:
    return ParseSlot(**kwargs)


__all__ = [
    "ParseResourceBusy", "ParseSlot", "parse_slot", "system_memory_percent",
    "system_available_memory_mb",
]
