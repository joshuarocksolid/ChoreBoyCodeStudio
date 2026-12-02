"""The ``.ui`` tab-content provider (CONTRACTS.md section 11)."""

from __future__ import annotations

from app.features.form_builder.install import PROVIDER_ID
from app.shell.tab_content_providers import ProviderDeclined, TabMatchContext, TabSurfaceRequest


def _is_qrc(file_path: str) -> bool:
    return file_path.lower().endswith(".qrc")


class FormTabProvider:
    """Matches ``*.ui`` unless the user forced a text tab."""

    provider_id = PROVIDER_ID
    priority = 100

    def matches(self, file_path: str, context: TabMatchContext) -> bool:
        if context.forced_text:
            return False
        return file_path.lower().endswith(".ui") or _is_qrc(file_path)

    def create_surface(self, request: TabSurfaceRequest) -> object:
        from app.editors.editor_manager import NON_UTF8_UI_NOTICE
        from app.features.form_builder.engine.session import FormSession
        from app.features.form_builder.engine.ui4.reader import UiReadError
        from app.features.form_builder.install import ensure_schema_services_registered
        from app.features.form_builder.integration.content_source import (
            FormContentSource,
            form_scope,
            plain_read_error,
        )
        from app.features.form_builder.integration.keys_ext.behavior import (
            ensure_method_actions_registered,
        )
        from app.features.form_builder.integration.qrc_provider import (
            QrcTabProvider,
            attach_picture_checks,
            attach_picture_drops,
        )
        from app.features.form_builder.integration.surface import FormSurface

        ensure_schema_services_registered()
        ensure_method_actions_registered()

        if _is_qrc(request.file_path):
            return QrcTabProvider().create_surface(request)
        if _not_utf8(request.initial_text):
            raise ProviderDeclined(NON_UTF8_UI_NOTICE)
        try:
            scope = form_scope(request.file_path, request.project_root)
            session = FormSession.open(request.initial_text, path=request.file_path, scope=scope)
        except UiReadError as exc:
            detail = plain_read_error(exc).rstrip(".")
            raise ProviderDeclined(
                f"This form can't be opened in the form builder: {detail}."
            ) from exc
        source = FormContentSource(
            session.log,
            request.initial_text,
            scope=session.scope,
            diagnostics=session.diagnostics,
        )
        stops = []
        if request.project_root:
            stops.append(attach_picture_checks(session, request.project_root))
            stops.append(attach_picture_drops(session, request.project_root))
        surface = FormSurface(request, session, source)
        if stops:
            surface.attach_checks(stops)
        return surface


def _not_utf8(text: str) -> bool:
    return any(0xD800 <= ord(char) <= 0xDFFF for char in text)


__all__ = ["FormTabProvider"]
