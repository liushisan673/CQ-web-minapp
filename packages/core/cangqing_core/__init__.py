"""Language-neutral AI Core.

This package must never import the legacy Cangqing application, products or
ERP modules.  Integrations implement :class:`~cangqing_core.executor.Executor`
in the deployment composition root.
"""

from cangqing_core.app import create_app
from cangqing_core.executor import ExecutionContext, Executor, EventSink, MockExecutor

__all__ = [
    "ExecutionContext",
    "Executor",
    "EventSink",
    "MockExecutor",
    "create_app",
]
