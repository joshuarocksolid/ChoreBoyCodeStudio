"""Editor entrypoint with logging-aware startup handling."""

import faulthandler
import logging
import importlib
import os
import sys
import time
import traceback
from typing import Callable
from typing import Any, Optional

from app.bootstrap.capability_probe import (
    run_minimal_startup_capability_probe,
    run_startup_capability_probe,
)
from app.bootstrap import fontconfig_cache
from app.bootstrap.logging_setup import configure_app_logging, get_subsystem_logger, TIER_STDERR
from app.bootstrap.state_migration import (
    MigrationOutcome,
    SettingsImportFailed,
    SettingsImported,
    migrate_legacy_global_state,
)
from app.core.models import CapabilityProbeReport
from app.treesitter.loader import initialize_tree_sitter_runtime, runtime_traceback

_LAST_STARTUP_CAPABILITY_REPORT: Optional[CapabilityProbeReport] = None
_STARTUP_REPORT_REFRESH_CALLBACK: Optional[Callable[[CapabilityProbeReport], None]] = None
_PROCESS_STARTED_AT = time.perf_counter()


def _start_editor() -> int:
    """Launch the Qt shell window and start the UI event loop."""
    application_class, main_window_class = _load_qt_runtime()

    application = application_class.instance()
    if application is None:
        application = application_class(sys.argv)

    window = main_window_class(startup_report=_LAST_STARTUP_CAPABILITY_REPORT)
    window.showMaximized()
    get_subsystem_logger("editor").info(
        "Window shown telemetry: elapsed_ms=%.2f",
        (time.perf_counter() - _PROCESS_STARTED_AT) * 1000.0,
    )
    from app.shell.completion_warmup import note_window_shown, schedule_completion_warmup

    note_window_shown()
    schedule_completion_warmup(window)
    from app.qt.qt_compat import exec_qt

    exit_code = exec_qt(application)

    del window
    _clear_qt_module_caches()
    application.processEvents()

    return exit_code


def _clear_qt_module_caches() -> None:
    """Release module-level QIcon caches before QApplication is destroyed."""
    from app.shell.file_type_icons import clear_icon_caches as _clear_file_type
    from app.shell.icon_provider import clear_icon_caches as _clear_context
    from app.shell.outline.outline_icons import clear_icon_caches as _clear_outline
    from app.shell.problems_panel import clear_icon_caches as _clear_problems
    from app.shell.test_explorer_icons import clear_icon_caches as _clear_test_explorer

    _clear_context()
    _clear_file_type()
    _clear_outline()
    _clear_problems()
    _clear_test_explorer()


def _load_qt_runtime() -> tuple[Any, Any]:
    """Load runtime-only Qt dependencies lazily."""
    application_class = importlib.import_module("app.qt.QtWidgets").QApplication
    main_window_class = importlib.import_module("app.shell.main_window").MainWindow
    return application_class, main_window_class


def get_last_startup_capability_report() -> Optional[CapabilityProbeReport]:
    """Return the latest startup probe report for diagnostics/UI wiring."""
    return _LAST_STARTUP_CAPABILITY_REPORT


def set_startup_report_refresh_callback(
    callback: Optional[Callable[[CapabilityProbeReport], None]]
) -> None:
    """Set optional callback for deferred startup-report refresh notifications."""
    global _STARTUP_REPORT_REFRESH_CALLBACK
    _STARTUP_REPORT_REFRESH_CALLBACK = callback


def refresh_startup_capability_report() -> CapabilityProbeReport:
    """Run full startup probe and broadcast updated report to shell callback."""
    global _LAST_STARTUP_CAPABILITY_REPORT
    report = run_startup_capability_probe()
    _LAST_STARTUP_CAPABILITY_REPORT = report
    callback = _STARTUP_REPORT_REFRESH_CALLBACK
    if callback is not None:
        callback(report)
    return report


def _log_capability_probe_results(logger: logging.Logger, report: CapabilityProbeReport) -> None:
    """Emit startup capability results with clear pass/fail messaging."""
    if report.all_available:
        logger.info("Startup capability probe passed: %s/%s checks available.", report.available_count, report.total_count)
    else:
        logger.warning(
            "Startup capability probe reported issues: %s/%s checks available. Failed checks: %s",
            report.available_count,
            report.total_count,
            ",".join(report.failed_check_ids),
        )

    for check in report.checks:
        if check.is_available:
            logger.info("Capability check passed [%s]: %s", check.check_id, check.message)
            continue
        logger.warning("Capability check failed [%s]: %s", check.check_id, check.message)


def _install_unhandled_exception_hook(logger: logging.Logger) -> None:
    previous_hook = sys.excepthook

    def _hook(exc_type, exc_value, exc_traceback) -> None:
        logger.critical(
            "Unhandled exception in editor process.",
            exc_info=(exc_type, exc_value, exc_traceback),
        )
        try:
            previous_hook(exc_type, exc_value, exc_traceback)
        except Exception:
            pass

    sys.excepthook = _hook


_FAULT_FILE = None


def _enable_fault_handler(logger: logging.Logger) -> None:
    global _FAULT_FILE
    path = os.environ.get("CBCS_FAULT_LOG", "").strip()
    try:
        if path:
            _FAULT_FILE = open(path, "a", buffering=1, encoding="utf-8")
            faulthandler.enable(_FAULT_FILE, all_threads=True)
        else:
            faulthandler.enable(all_threads=True)
    except Exception:
        logger.warning("Failed to enable faulthandler.", exc_info=True)


def _log_migration_outcome(logger: logging.Logger, outcome: MigrationOutcome) -> None:
    if isinstance(outcome, SettingsImported):
        logger.info("%s", outcome.message)
        return
    if isinstance(outcome, SettingsImportFailed):
        logger.warning(
            "Settings import failed; continuing startup. dest=%s source=%s error=%s",
            outcome.dest,
            outcome.source,
            outcome.error,
        )


def present_startup_failure_dialog(summary: str, log_path: str, details: str) -> bool:
    """Show the last-resort startup dialog. Return False when Qt itself cannot start."""
    try:
        from app.shell.startup_dialogs import present_fatal_startup_dialog

        present_fatal_startup_dialog(summary, log_path, details)
    except Exception:
        log_display = log_path or "unavailable"
        print(
            f"Editor startup failed: {summary}\nLog file: {log_display}\n{details}",
            file=sys.stderr,
        )
        return False
    return True


def main() -> int:
    """Copy leftover state first, then initialize logging, then run editor startup."""
    global _LAST_STARTUP_CAPABILITY_REPORT
    outcome = migrate_legacy_global_state()
    logging_result = configure_app_logging()

    logger = get_subsystem_logger("editor")
    _log_migration_outcome(logger, outcome)
    _enable_fault_handler(logger)
    _install_unhandled_exception_hook(logger)

    for warning in logging_result.warnings:
        logger.warning(warning)

    # Before anything can initialize fontconfig (first QApplication/QFont use).
    fontconfig_cache.activate()

    if logging_result.tier == TIER_STDERR:
        print(
            "WARNING: Could not create log file. Logging to stderr only. "
            "Check directory permissions.",
            file=sys.stderr,
        )

    try:
        _LAST_STARTUP_CAPABILITY_REPORT = run_minimal_startup_capability_probe()
        _log_capability_probe_results(logger, _LAST_STARTUP_CAPABILITY_REPORT)
    except Exception:
        logger.exception("Startup capability probe failed.")
        _LAST_STARTUP_CAPABILITY_REPORT = None

    try:
        tree_sitter_status = initialize_tree_sitter_runtime()
        if tree_sitter_status.is_available:
            if getattr(tree_sitter_status, "missing_default_language_keys", ()):
                logger.warning("Tree-sitter runtime initialized with missing bundled grammars: %s", tree_sitter_status.message)
            else:
                logger.info("Tree-sitter runtime initialized: %s", tree_sitter_status.message)
        else:
            logger.warning("Tree-sitter runtime unavailable: %s", tree_sitter_status.message)
            failure_traceback = runtime_traceback()
            if failure_traceback:
                logger.debug("Tree-sitter initialization traceback:\n%s", failure_traceback)
    except Exception:
        logger.exception("Tree-sitter initialization failed.")

    logger.info("Editor startup initialized.")
    try:
        return _start_editor()
    except Exception as exc:
        logger.exception("Editor startup failed.")
        log_path = "" if logging_result.log_path is None else str(logging_result.log_path)
        present_startup_failure_dialog(
            str(exc),
            log_path,
            traceback.format_exc(),
        )
        return 1


if __name__ == "__main__":
    os._exit(main())
