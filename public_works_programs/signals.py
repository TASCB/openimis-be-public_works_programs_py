"""Service-signal bindings: decisions taken in the generic Approvals / Tasks inbox update Public Works records.

Called by the `signal_binding` app, which looks for `<module>.signals.bind_service_signals`.
"""
import logging

logger = logging.getLogger(__name__)


def bind_service_signals():
    try:
        from core.service_signals import ServiceSignalBindType
        from core.signals import bind_service_signal
        from .approvals import on_engine_decision
        for signal in ("approval_service.finalized", "approval_service.return_for_correction"):
            bind_service_signal(signal, on_engine_decision, bind_type=ServiceSignalBindType.AFTER)
    except Exception as error:
        # the approval module may be absent; Public Works reviews then cannot start
        logger.warning("public_works_programs: approval-engine binding skipped (%s)", error)
