"""Python lint execution and diagnostics result application for the shell."""

from __future__ import annotations

import time
from typing import Any, Callable, Protocol

from app.qt.QtWidgets import QMessageBox

from app.editors.generated_file import excluded_from_lint
from app.intelligence.diagnostics_service import CodeDiagnostic, DiagnosticSeverity, find_unresolved_imports
from app.intelligence.lint_profile import LINT_SEVERITY_ERROR, LINT_SEVERITY_INFO, resolve_lint_rule_settings
from app.plugins.workflow_adapters import analyze_python_with_workflow
from app.project.file_inventory import ProjectInventorySnapshot
from app.shell.background_tasks import (
    PRIORITY_ACTIVE_DOC,
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    PRIORITY_VISIBLE_BG,
)
from app.shell.editor_stale_result_policy import capture_buffer_revision, deliver_revision_gated_editor_result
from app.shell.import_issue_adapter import resolve_import_explanation
from app.shell.problems_controller import retarget_diagnostics
from app.support.runtime_explainer import build_import_issue_report


class LintWorkflowHost(Protocol):
    def dialog_parent(self) -> Any:
        ...

    def diagnostics_enabled(self) -> bool:
        ...

    def diagnostics_realtime(self) -> bool:
        ...

    def loaded_project(self) -> Any | None:
        ...

    def editor_widgets_by_path(self) -> dict[str, Any]:
        ...

    def editor_buffer_id_for_path(self, file_path: str) -> str | None:
        ...

    def editor_path_for_buffer_id(self, buffer_id: str) -> str | None:
        ...

    def editor_widget_for_buffer_id(self, buffer_id: str) -> Any | None:
        ...

    def editor_buffer_revision_for_buffer_id(self, buffer_id: str) -> int | None:
        ...

    def known_runtime_modules(self) -> frozenset[str] | None:
        ...

    def selected_linter(self) -> str:
        ...

    def lint_rule_overrides(self) -> dict[str, dict[str, object]]:
        ...

    def workflow_broker(self) -> Any:
        ...

    def background_tasks(self) -> Any:
        ...

    def project_inventory_snapshot(self) -> ProjectInventorySnapshot | None:
        ...

    def intelligence_metrics_logging_enabled(self) -> bool:
        ...

    def logger(self) -> Any:
        ...

    def open_editor_paths(self) -> list[str]:
        ...

    def editor_manager(self) -> Any:
        ...

    def apply_lint_diagnostics_result(self, file_path: str, diagnostics: list[CodeDiagnostic]) -> None:
        ...

    def render_merged_problems_panel(self) -> None:
        ...

    def update_status_bar_diagnostics(self, diagnostics: list[CodeDiagnostic]) -> None:
        ...

    def stored_lint_diagnostics(self) -> dict[str, list[CodeDiagnostic]]:
        ...

    def lint_diagnostics_key(self, file_path: str) -> str:
        ...

    def problems_panel(self) -> Any | None:
        ...

    def update_problems_tab_title(self, problem_count: int) -> None:
        ...

    def focus_problems_tab(self) -> None:
        ...

    def set_latest_import_issue_report(self, report: object) -> None:
        ...

    def refresh_latest_runtime_issue_report(self) -> None:
        ...

    def open_runtime_center_dialog(self, *, title: str, report: object) -> None:
        ...


def _overrides_signature(overrides: dict[str, dict[str, object]] | None) -> tuple[tuple[str, tuple[tuple[str, object], ...]], ...]:
    if not overrides:
        return ()
    return tuple(
        (str(code), tuple(sorted((str(k), v) for k, v in cfg.items())))
        for code, cfg in sorted(overrides.items())
    )


class LintWorkflow:
    """Runs Python diagnostics and applies results through the problems controller."""

    def __init__(self, host: LintWorkflowHost) -> None:
        self._host = host
        self._lint_signatures: dict[str, tuple[object, ...]] = {}

    def invalidate_lint_cache(self, file_path: str | None = None) -> None:
        if file_path is None:
            self._lint_signatures.clear()
            return
        self._lint_signatures.pop(file_path, None)
        buffer_id = self._host.editor_buffer_id_for_path(file_path)
        if buffer_id is not None:
            self._lint_signatures.pop(buffer_id, None)

    def render_diagnostics_for_file(
        self,
        file_path: str,
        *,
        trigger: str,
        priority: int | None = None,
    ) -> None:
        parent = self._host.dialog_parent()
        if not self._host.diagnostics_enabled():
            if trigger == "manual":
                QMessageBox.information(
                    parent,
                    "Lint Current File",
                    "Diagnostics are currently disabled in Settings.",
                )
            return
        if trigger == "realtime" and not self._host.diagnostics_realtime():
            return
        if not file_path.lower().endswith(".py"):
            if trigger == "manual":
                QMessageBox.information(
                    parent,
                    "Lint Current File",
                    "Linting is currently available for Python files only.",
                )
            return
        started_at = time.perf_counter()
        loaded_project = self._host.loaded_project()
        project_root = None if loaded_project is None else loaded_project.project_root
        buffer_id, buffer_revision = capture_buffer_revision(
            file_path,
            buffer_id_for_path=self._host.editor_buffer_id_for_path,
            buffer_revision_for_buffer_id=self._host.editor_buffer_revision_for_buffer_id,
        )
        known_runtime_modules = self._host.known_runtime_modules()
        selected_linter = self._host.selected_linter()
        lint_rule_overrides = self._host.lint_rule_overrides()
        sig_key = buffer_id or file_path
        signature = (
            buffer_revision,
            id(known_runtime_modules),
            len(known_runtime_modules) if known_runtime_modules is not None else -1,
            selected_linter,
            _overrides_signature(lint_rule_overrides),
            project_root,
        )
        if trigger == "tab_change" and buffer_revision is not None and self._lint_signatures.get(sig_key) == signature:
            active_tab = self._host.editor_manager().active_tab()
            if active_tab is not None and active_tab.file_path == file_path:
                stored_key = self._host.lint_diagnostics_key(file_path)
                stored_diags = self._host.stored_lint_diagnostics().get(stored_key, [])
                self._host.update_status_bar_diagnostics(stored_diags)
            return
        editor_widget = None if buffer_id is None else self._host.editor_widget_for_buffer_id(buffer_id)
        buffer_source = editor_widget.toPlainText() if editor_widget is not None else None
        if excluded_from_lint(file_path, buffer_source or ""):
            self._lint_signatures[sig_key] = signature
            self._host.apply_lint_diagnostics_result(file_path, [])
            if trigger == "manual":
                QMessageBox.information(
                    parent,
                    "Lint Current File",
                    "Generated files are left out of Problems.",
                )
            return
        if buffer_revision is not None:
            self._lint_signatures[sig_key] = signature
        allow_runtime_import_probe = False
        key = f"lint::{file_path}"
        if priority is None:
            active_tab = self._host.editor_manager().active_tab()
            is_active = active_tab is not None and active_tab.file_path == file_path
            if trigger == "manual":
                resolved_priority = PRIORITY_INTERACTIVE
            elif trigger in ("realtime", "save"):
                resolved_priority = PRIORITY_ACTIVE_DOC
            elif is_active:
                resolved_priority = PRIORITY_VISIBLE_BG
            else:
                resolved_priority = PRIORITY_BACKGROUND
        else:
            resolved_priority = priority

        def task(cancel_event) -> object:  # type: ignore[no-untyped-def]
            if cancel_event is not None and cancel_event.is_set():
                return []
            project_metadata = None if loaded_project is None else loaded_project.metadata
            manifest_materialized = True if loaded_project is None else loaded_project.manifest_materialized
            _provider, diagnostics = analyze_python_with_workflow(
                self._host.workflow_broker(),
                file_path=file_path,
                project_root=project_root,
                source=buffer_source,
                known_runtime_modules=known_runtime_modules,
                allow_runtime_import_probe=allow_runtime_import_probe,
                selected_linter=selected_linter,
                lint_rule_overrides=lint_rule_overrides,
                project_metadata=project_metadata,
                manifest_materialized=manifest_materialized,
            )
            return diagnostics

        def on_success(diagnostics) -> None:  # type: ignore[no-untyped-def]
            if editor_widget is None or buffer_id is None:
                self._host.apply_lint_diagnostics_result(file_path, diagnostics)
                return

            def deliver() -> None:
                if self._host.intelligence_metrics_logging_enabled():
                    elapsed_ms = (time.perf_counter() - started_at) * 1000.0
                    if elapsed_ms > 180.0:
                        self._host.logger().warning(
                            "Diagnostics latency warning: file=%s elapsed_ms=%.2f count=%s",
                            file_path,
                            elapsed_ms,
                            len(diagnostics),
                        )
                    else:
                        self._host.logger().info(
                            "Diagnostics telemetry: file=%s elapsed_ms=%.2f count=%s",
                            file_path,
                            elapsed_ms,
                            len(diagnostics),
                        )
                current_path = self._host.editor_path_for_buffer_id(buffer_id) or file_path
                delivered = diagnostics if current_path == file_path else retarget_diagnostics(diagnostics, current_path)
                self._host.apply_lint_diagnostics_result(current_path, delivered)

            deliver_revision_gated_editor_result(
                buffer_id=buffer_id,
                editor_widget=editor_widget,
                requested_revision=buffer_revision,
                editor_widget_for_buffer_id=self._host.editor_widget_for_buffer_id,
                buffer_revision_for_buffer_id=self._host.editor_buffer_revision_for_buffer_id,
                deliver=deliver,
            )

        def on_error(exc: Exception) -> None:
            if self._lint_signatures.get(sig_key) == signature:
                self._lint_signatures.pop(sig_key, None)
            self._host.logger().warning("Diagnostics run failed for %s: %s", file_path, exc)
            if trigger == "manual":
                QMessageBox.warning(parent, "Lint Current File", f"Diagnostics failed: {exc}")

        self._host.background_tasks().run(
            key=key,
            task=task,
            on_success=on_success,
            on_error=on_error,
            priority=resolved_priority,
        )

    def lint_all_open_files(self) -> None:
        if not self._host.diagnostics_enabled():
            return
        active_tab = self._host.editor_manager().active_tab()
        active_path = None if active_tab is None else active_tab.file_path
        py_paths = [path for path in self._host.open_editor_paths() if path.lower().endswith(".py")]
        if active_path and active_path in py_paths:
            ordered_paths = [active_path] + [path for path in py_paths if path != active_path]
        else:
            ordered_paths = py_paths
        scheduled_any = False
        for file_path in ordered_paths:
            scheduled_any = True
            priority = PRIORITY_ACTIVE_DOC if file_path == active_path else PRIORITY_BACKGROUND
            self.render_diagnostics_for_file(file_path, trigger="tab_change", priority=priority)
        if not scheduled_any:
            self._host.render_merged_problems_panel()
            if active_tab is not None:
                active_diags = self._host.stored_lint_diagnostics().get(active_tab.buffer_id, [])
                self._host.update_status_bar_diagnostics(active_diags)

    def run_import_analysis(self) -> None:
        parent = self._host.dialog_parent()
        loaded_project = self._host.loaded_project()
        if loaded_project is None:
            QMessageBox.warning(parent, "Analyze Imports", "Open a project first.")
            return
        project_root = loaded_project.project_root
        source_overrides: dict[str, str] = {}
        for path, widget in self._host.editor_widgets_by_path().items():
            source_overrides[path] = widget.toPlainText()

        known_modules = self._host.known_runtime_modules()
        lint_rule_overrides = self._host.lint_rule_overrides()

        def task(_cancel_event) -> object:  # type: ignore[no-untyped-def]
            inventory_snapshot = self._host.project_inventory_snapshot()
            return find_unresolved_imports(
                project_root,
                source_overrides=source_overrides,
                known_runtime_modules=known_modules,
                allow_runtime_import_probe=False,
                lint_rule_overrides=lint_rule_overrides,
                project_metadata=loaded_project.metadata,
                inventory_snapshot=inventory_snapshot,
                manifest_materialized=loaded_project.manifest_materialized,
            )

        def on_success(diagnostics) -> None:  # type: ignore[no-untyped-def]
            problems_panel = self._host.problems_panel()
            if problems_panel is None:
                return
            _, unresolved_import_severity = resolve_lint_rule_settings("PY200", lint_rule_overrides)
            if unresolved_import_severity == LINT_SEVERITY_ERROR:
                diagnostic_severity = DiagnosticSeverity.ERROR
            elif unresolved_import_severity == LINT_SEVERITY_INFO:
                diagnostic_severity = DiagnosticSeverity.INFO
            else:
                diagnostic_severity = DiagnosticSeverity.WARNING
            import_diags = [
                CodeDiagnostic(
                    code="PY200",
                    severity=diagnostic_severity,
                    file_path=d.file_path,
                    line_number=d.line_number,
                    message=d.message,
                )
                for d in diagnostics
            ]
            stored = self._host.stored_lint_diagnostics()
            for path in list(stored.keys()):
                stored[path] = [diag for diag in stored[path] if diag.code != "PY200"]
            for diag in import_diags:
                stored.setdefault(self._host.lint_diagnostics_key(diag.file_path), []).append(diag)
            self._host.render_merged_problems_panel()
            self._host.focus_problems_tab()
            import_report = build_import_issue_report(
                project_root,
                diagnostics,
                resolve_explanation=resolve_import_explanation,
                known_runtime_modules=known_modules,
                allow_runtime_import_probe=True,
            )
            self._host.set_latest_import_issue_report(import_report)
            self._host.refresh_latest_runtime_issue_report()
            if import_report.issues:
                self._host.open_runtime_center_dialog(title="Import Analysis", report=import_report)

        def on_error(exc: Exception) -> None:
            QMessageBox.warning(parent, "Analyze Imports", f"Import analysis failed: {exc}")

        self._host.background_tasks().run(key="analyze_imports", task=task, on_success=on_success, on_error=on_error)


class MainWindowLintHost:
    """Host ports for ``LintWorkflow`` backed by a MainWindow instance."""

    def __init__(self, window: Any) -> None:
        self._window = window

    def dialog_parent(self) -> Any:
        return self._window

    def diagnostics_enabled(self) -> bool:
        return self._window._diagnostics_enabled

    def diagnostics_realtime(self) -> bool:
        return self._window._diagnostics_realtime

    def loaded_project(self) -> Any | None:
        return self._window._loaded_project

    def editor_widgets_by_path(self) -> dict[str, Any]:
        return self._window._workspace_controller.widgets_by_open_path()

    def editor_buffer_id_for_path(self, file_path: str) -> str | None:
        return self._window._workspace_controller.buffer_id_for_path(file_path)

    def editor_path_for_buffer_id(self, buffer_id: str) -> str | None:
        tab = self._window._editor_manager.get_tab_by_id(buffer_id)
        return None if tab is None else tab.file_path

    def editor_widget_for_buffer_id(self, buffer_id: str) -> Any | None:
        return self._window._workspace_controller.widget_for_buffer_id(buffer_id)

    def editor_buffer_revision_for_buffer_id(self, buffer_id: str) -> int | None:
        return self._window._workspace_controller.buffer_revision_for_buffer_id(buffer_id)

    def known_runtime_modules(self) -> frozenset[str] | None:
        return self._window._known_runtime_modules

    def selected_linter(self) -> str:
        return self._window._selected_linter

    def lint_rule_overrides(self) -> dict[str, dict[str, object]]:
        return self._window._lint_rule_overrides

    def workflow_broker(self) -> Any:
        return self._window._workflow_broker

    def background_tasks(self) -> Any:
        return self._window._background_tasks

    def project_inventory_snapshot(self) -> ProjectInventorySnapshot | None:
        return self._window._project_inventory_orchestrator.snapshot

    def intelligence_metrics_logging_enabled(self) -> bool:
        return self._window._intelligence_runtime_settings.metrics_logging_enabled

    def logger(self) -> Any:
        return self._window._logger

    def open_editor_paths(self) -> list[str]:
        return self._window._workspace_controller.open_editor_paths()

    def editor_manager(self) -> Any:
        return self._window._editor_manager

    def apply_lint_diagnostics_result(self, file_path: str, diagnostics: list[CodeDiagnostic]) -> None:
        self._window._problems_controller.apply_lint_diagnostics_result(file_path, diagnostics)

    def render_merged_problems_panel(self) -> None:
        self._window._problems_controller.render_merged_problems_panel()

    def update_status_bar_diagnostics(self, diagnostics: list[CodeDiagnostic]) -> None:
        self._window._problems_controller.update_status_bar_diagnostics(diagnostics)

    def stored_lint_diagnostics(self) -> dict[str, list[CodeDiagnostic]]:
        return self._window._stored_lint_diagnostics

    def lint_diagnostics_key(self, file_path: str) -> str:
        return self._window._problems_controller.diagnostics_key(file_path)

    def problems_panel(self) -> Any | None:
        return self._window._problems_panel

    def update_problems_tab_title(self, problem_count: int) -> None:
        self._window._problems_controller.update_problems_tab_title(problem_count)

    def focus_problems_tab(self) -> None:
        self._window._run_event_workflow.focus_problems_tab()

    def set_latest_import_issue_report(self, report: object) -> None:
        self._window._latest_import_issue_report = report

    def refresh_latest_runtime_issue_report(self) -> None:
        self._window._runtime_onboarding_workflow.refresh_latest_runtime_issue_report()

    def open_runtime_center_dialog(self, *, title: str, report: object) -> None:
        self._window._runtime_onboarding_workflow.open_runtime_center_dialog(
            title=title,
            report=report,
        )


def build_lint_workflow(window: Any) -> LintWorkflow:
    return LintWorkflow(MainWindowLintHost(window))
