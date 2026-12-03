"""Unit tests for distribution packaging and standalone installer contract."""

from __future__ import annotations

from collections.abc import Iterator
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from types import ModuleType
import zipfile

import pytest

from app.packaging import product_builder as product_package
from app.packaging.tree_sitter_cp39 import GrammarStageResult
from app.packaging.installer_manifest import (
    create_distribution_manifest,
    parse_distribution_manifest,
)
from app.packaging.layout import FREECAD_APPS_BASE, build_apps_slot_dirname
from app.packaging.models import (
    LAUNCHER_MODE_ABSOLUTE_INSTALL_ROOT,
    PACKAGE_KIND_PROJECT,
    PACKAGE_PROFILE_INSTALLABLE,
)
from app.packaging.packager import package_project
from tests.support.subprocess_guards import skip_unless_zip_available

pytestmark = pytest.mark.unit

_ALIAS_INSERTED: list[str] = []

LINUX_X86_64_ELF_STUB = (
    b"\x7fELF"
    + b"\x02\x01\x01\x00"
    + bytes(8)
    + b"\x00\x00"
    + b"\x3e\x00"
)
MACHO_ARM64_STUB = b"\xcf\xfa\xed\xfe" + bytes(16)


def _alias_pyside_when_shim_missing() -> None:
    """The installer imports FreeCAD's PySide shim.

    AppRun on this Mac execs bin/python, which does not put Ext/PySide on
    sys.path. ChoreBoy's freecad binary does. Alias the shim to the binding
    this process already selected so the installer module can load.
    """
    if "PySide" in sys.modules or importlib.util.find_spec("PySide") is not None:
        return
    forced = __import__("os").environ.get("CBCS_QT_API", "")
    if forced == "pyside6":
        root = "PySide6"
    elif forced == "pyside2":
        root = "PySide2"
    elif importlib.util.find_spec("PySide6") is not None:
        root = "PySide6"
    else:
        root = "PySide2"
    pyside = ModuleType("PySide")
    pyside.__path__ = []  # type: ignore[attr-defined]
    # ModuleType.__spec__ is None, and find_spec raises ValueError on that.
    pyside.__spec__ = importlib.machinery.ModuleSpec("PySide", loader=None, is_package=True)
    sys.modules["PySide"] = pyside
    _ALIAS_INSERTED.append("PySide")
    for name in ("QtCore", "QtGui", "QtWidgets"):
        module = importlib.import_module(f"{root}.{name}")
        key = f"PySide.{name}"
        sys.modules[key] = module
        _ALIAS_INSERTED.append(key)
        setattr(pyside, name, module)


@pytest.fixture(scope="module", autouse=True)
def _remove_pyside_alias_after_module() -> Iterator[None]:
    """Remove the Ext/PySide stand-in so later tests call find_spec on a clean process."""
    yield
    for key in reversed(_ALIAS_INSERTED):
        sys.modules.pop(key, None)
    _ALIAS_INSERTED.clear()


def _load_module(module_name: str, relative_path: str) -> ModuleType:
    _alias_pyside_when_shim_missing()
    repo_root = Path(__file__).resolve().parents[3]
    module_path = repo_root / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _build_installer_manifest(installer_module: ModuleType):
    return installer_module.PackageManifest(
        package_kind="product",
        profile="installable",
        package_id="choreboy_code_studio",
        display_name="ChoreBoy Code Studio",
        version="0.2.0",
        description="Editor package.",
        payload_dirname="payload",
        installer_dirname="installer",
        readme_filename="README.txt",
        install_notes_filename="INSTALL.txt",
        install_marker_filename="cbcs_installed_package.json",
        launcher_filename="choreboy_code_studio.desktop",
        launcher_name="ChoreBoy Code Studio",
        launcher_comment="Launch ChoreBoy Code Studio (Qt via FreeCAD AppRun)",
        launcher_mode="absolute_install_root",
        entry_relative_path="run_editor.py",
        icon_relative_path="app/ui/icons/Python_Icon.png",
        default_install_base="/home/default",
        default_install_dirname="choreboy_code_studio_v0.2.0",
        staging_parent="/home/default",
        app_run_path="/opt/freecad/AppRun",
        write_menu_entry=False,
        write_desktop_shortcut=True,
        checksums=tuple(),
    )


def _stage_tree_sitter_bundle(
    root: Path,
    package_module: ModuleType,
    *,
    core_soabi: str | None = None,
    grammar_binding_name: str | None = None,
    extra_binding_name: str | None = None,
) -> Path:
    vendor_dir = root / package_module.PRODUCT_VENDOR_DIRNAME
    vendor_dir.mkdir(parents=True, exist_ok=True)
    for package_name in package_module.CHOREBOY_PRODUCT_TREE_SITTER_PACKAGES:
        package_dir = vendor_dir / package_name
        package_dir.mkdir(parents=True, exist_ok=True)
        if package_name == "tree_sitter":
            binding_name = package_module._expected_tree_sitter_binding_name(
                core_soabi or package_module.CHOREBOY_PRODUCT_TREE_SITTER_SOABI
            )
        else:
            binding_name = grammar_binding_name or package_module.CHOREBOY_PRODUCT_TREE_SITTER_BINDINGS[package_name]
        (package_dir / binding_name).write_bytes(LINUX_X86_64_ELF_STUB)
        if extra_binding_name is not None:
            (package_dir / extra_binding_name).write_bytes(b"extra")
    return vendor_dir


def _stage_python_tooling_vendor_stubs(root: Path, package_module: ModuleType) -> None:
    vendor_dir = root / package_module.PRODUCT_VENDOR_DIRNAME
    for entry_name in ("black", "packaging"):
        package_dir = vendor_dir / entry_name
        package_dir.mkdir(parents=True, exist_ok=True)
        (package_dir / "__init__.py").write_text("", encoding="utf-8")


def _make_product_repo(root: Path) -> Path:
    (root / "app" / "ui" / "icons").mkdir(parents=True, exist_ok=True)
    (root / "app" / "ui" / "icons" / "installer_icon.png").write_bytes(b"icon")
    (root / "app" / "main.py").write_text("print('product')\n", encoding="utf-8")
    (root / "app" / ".hidden_cache").mkdir(parents=True, exist_ok=True)
    (root / "app" / ".hidden_cache" / "state.json").write_text("{}\n", encoding="utf-8")
    (root / "templates").mkdir(parents=True, exist_ok=True)
    (root / "templates" / "template.txt").write_text("template\n", encoding="utf-8")
    (root / "example_projects").mkdir(parents=True, exist_ok=True)
    (root / "example_projects" / "demo.py").write_text("print('demo')\n", encoding="utf-8")
    (root / "packaging").mkdir(parents=True, exist_ok=True)
    (root / "packaging" / "install.py").write_text("print('install')\n", encoding="utf-8")
    (root / "packaging" / "bootstrap.py").write_text("print('bootstrap')\n", encoding="utf-8")
    for file_name in product_package.INCLUDE_FILES:
        (root / file_name).parent.mkdir(parents=True, exist_ok=True)
        (root / file_name).write_text(f"{file_name}\n", encoding="utf-8")
    return root


def _existing_tree_sitter_stager(staged_tree_sitter_dir: Path, _cache_dir: Path) -> Path:
    return staged_tree_sitter_dir / product_package.CHOREBOY_PRODUCT_TREE_SITTER_BINDINGS["tree_sitter"]


def _noop_grammar_stager(_vendor_dir: Path, _cache_dir: Path) -> GrammarStageResult:
    return GrammarStageResult(overlaid=(), exclusions=())


def test_distribution_install_instructions_require_home_default_staging() -> None:
    instructions = product_package.build_install_instructions()

    assert "/home/default/" in instructions
    assert "application-menu launcher" in instructions
    assert "Desktop shortcut" in instructions
    assert "staged copy" in instructions


def test_distribution_installer_desktop_entry_resolves_package_root_from_desktop_path() -> None:
    desktop_entry = product_package.build_installer_desktop_entry(
        "/home/default/choreboy_code_studio_installer_v0.2"
    )

    assert "installer" in desktop_entry
    assert "bootstrap.py" in desktop_entry
    assert "/opt/freecad/AppRun" in desktop_entry
    assert "Path=/home/default/choreboy_code_studio_installer_v0.2" in desktop_entry
    assert "/bin/sh" not in desktop_entry
    assert "%k" not in desktop_entry
    assert "CBCS_PACKAGE_ROOT" in desktop_entry


def test_distribution_archive_budget_is_15_mb() -> None:
    assert product_package.archive_budget_bytes() == 15 * 1024 * 1024
    assert product_package.is_archive_within_budget(15 * 1024 * 1024) is True
    assert product_package.is_archive_within_budget((15 * 1024 * 1024) + 1) is False


def test_distribution_archive_zip_command_uses_compression() -> None:
    command = product_package.build_archive_zip_command(
        Path("/tmp/staging"),
        Path("/tmp/archive.zip"),
        password="release-password",
    )

    assert "-9" in command
    assert "-0" not in command
    assert "archive.zip" in command
    assert "staging" in command
    assert "release-password" in command


def test_distribution_archive_zip_command_uses_default_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CBCS_PACKAGE_ZIP_PASSWORD", raising=False)

    command = product_package.build_archive_zip_command(
        Path("/tmp/staging"),
        Path("/tmp/archive.zip"),
    )

    assert product_package.DEFAULT_PRODUCT_ARCHIVE_PASSWORD in command


def test_distribution_archive_zip_command_uses_environment_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CBCS_PACKAGE_ZIP_PASSWORD", "env-release-password")

    command = product_package.build_archive_zip_command(
        Path("/tmp/staging"),
        Path("/tmp/archive.zip"),
    )

    assert "env-release-password" in command


def test_suggest_next_version_pads_two_part_to_three_and_bumps_patch() -> None:
    package_module = _load_module("distribution_package_cli", "package.py")

    assert package_module._suggest_next_version("0.2") == "0.2.1"


def test_suggest_next_version_bumps_existing_three_part_patch() -> None:
    package_module = _load_module("distribution_package_cli", "package.py")

    assert package_module._suggest_next_version("0.2.1") == "0.2.2"


def test_suggest_next_version_normalizes_single_component() -> None:
    package_module = _load_module("distribution_package_cli", "package.py")

    assert package_module._suggest_next_version("1") == "1.0.1"


def test_suggest_next_version_returns_input_for_non_numeric() -> None:
    package_module = _load_module("distribution_package_cli", "package.py")

    assert package_module._suggest_next_version("dev") == "dev"


def test_substitute_version_in_text_preserves_quote_style() -> None:
    package_module = _load_module("distribution_package_cli", "package.py")

    double_quoted = 'APP_VERSION = "0.2"\nAPP_RUN_PATH = "/opt/freecad/AppRun"\n'
    single_quoted = "APP_VERSION = '0.2'\nAPP_RUN_PATH = '/opt/freecad/AppRun'\n"

    updated_double = package_module._substitute_version_in_text(double_quoted, "0.2.1")
    updated_single = package_module._substitute_version_in_text(single_quoted, "0.2.1")

    assert 'APP_VERSION = "0.2.1"' in updated_double
    assert 'APP_RUN_PATH = "/opt/freecad/AppRun"' in updated_double
    assert "APP_VERSION = '0.2.1'" in updated_single
    assert "APP_RUN_PATH = '/opt/freecad/AppRun'" in updated_single


def test_substitute_version_in_text_raises_when_missing() -> None:
    package_module = _load_module("distribution_package_cli", "package.py")

    with pytest.raises(RuntimeError, match="APP_VERSION"):
        package_module._substitute_version_in_text('APP_RUN_PATH = "/opt/freecad/AppRun"\n', "0.2.1")


def test_validate_choreboy_tree_sitter_bundle_rejects_wrong_abi(tmp_path: Path) -> None:
    vendor_dir = _stage_tree_sitter_bundle(
        tmp_path,
        product_package,
        core_soabi="cpython-311-x86_64-linux-gnu",
    )

    with pytest.raises(RuntimeError, match="_binding.cpython-39-x86_64-linux-gnu.so"):
        product_package.validate_choreboy_tree_sitter_bundle(vendor_dir)


def test_validate_choreboy_tree_sitter_bundle_rejects_mach_o_grammar(tmp_path: Path) -> None:
    vendor_dir = _stage_tree_sitter_bundle(tmp_path, product_package)
    python_binding = vendor_dir / "tree_sitter_python" / "_binding.abi3.so"
    python_binding.write_bytes(MACHO_ARM64_STUB)

    with pytest.raises(RuntimeError, match="is not an ELF shared object"):
        product_package.validate_choreboy_tree_sitter_bundle(vendor_dir)


def test_validate_choreboy_tree_sitter_bundle_rejects_mixed_bindings(tmp_path: Path) -> None:
    vendor_dir = _stage_tree_sitter_bundle(
        tmp_path,
        product_package,
        extra_binding_name="_binding.cpython-311-x86_64-linux-gnu.so",
    )

    with pytest.raises(RuntimeError, match="must contain only _binding.cpython-39-x86_64-linux-gnu.so"):
        product_package.validate_choreboy_tree_sitter_bundle(vendor_dir)


def test_product_report_records_tree_sitter_bundle_contract(tmp_path: Path) -> None:
    vendor_dir = _stage_tree_sitter_bundle(tmp_path, product_package)
    bundle = product_package.validate_choreboy_tree_sitter_bundle(vendor_dir)
    report_path = tmp_path / "package_report.json"

    product_package._write_product_report(
        report_path=report_path,
        manifest=product_package.build_product_manifest(version="0.2.0"),
        archive_path=tmp_path / "archive.zip",
        archive_size_bytes=123,
        tree_sitter_bundle=bundle,
    )

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["tree_sitter_bundle"]["target_soabi"] == product_package.CHOREBOY_PRODUCT_TREE_SITTER_SOABI
    assert payload["tree_sitter_bundle"]["required_packages"] == list(
        product_package.CHOREBOY_PRODUCT_TREE_SITTER_PACKAGES
    )
    assert payload["tree_sitter_bundle"]["required_bindings"]["tree_sitter_python"] == "_binding.abi3.so"


def test_build_product_artifact_writes_manifest_zip_and_no_hidden_runtime_dirs(tmp_path: Path) -> None:
    skip_unless_zip_available()
    repo_root = _make_product_repo(tmp_path / "repo")
    artifacts_dir = tmp_path / "artifacts"
    _stage_tree_sitter_bundle(artifacts_dir, product_package)
    _stage_python_tooling_vendor_stubs(artifacts_dir, product_package)

    result = product_package.build_product_artifact(
        repo_root=repo_root,
        version="0.2.0",
        artifacts_dir=artifacts_dir,
        tree_sitter_core_stager=_existing_tree_sitter_stager,
        tree_sitter_grammar_stager=_noop_grammar_stager,
        strip_shared_objects=False,
        validate_python_tooling=False,
        print_status=False,
        archive_password="pw",
    )

    manifest_payload = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    report_payload = json.loads(result.report_path.read_text(encoding="utf-8"))
    checksum_paths = {item["relative_path"] for item in manifest_payload["checksums"]}
    hidden_dirs = [
        path
        for path in result.staging_dir.rglob("*")
        if path.is_dir()
        and any(part.startswith(".") for part in path.relative_to(result.staging_dir).parts)
    ]

    assert result.archive_within_budget is True
    assert manifest_payload["package_kind"] == "product"
    assert manifest_payload["profile"] == "installable"
    assert manifest_payload["entry_relative_path"] == "run_editor.py"
    assert "package_report.json" not in checksum_paths
    assert report_payload["tree_sitter_bundle"]["target_soabi"] == product_package.CHOREBOY_PRODUCT_TREE_SITTER_SOABI
    assert hidden_dirs == []

    with zipfile.ZipFile(result.archive_path) as archive:
        archive_names = set(archive.namelist())
    package_root = result.staging_dir.name
    assert f"{package_root}/package_manifest.json" in archive_names
    assert f"{package_root}/installer/bootstrap.py" in archive_names
    assert f"{package_root}/installer/launcher_bootstrap.py" in archive_names
    assert f"{package_root}/payload/run_editor.py" in archive_names
    assert f"{package_root}/payload/packaging/install.py" in archive_names
    assert f"{package_root}/payload/packaging/bootstrap.py" in archive_names
    assert all(".hidden_cache" not in name for name in archive_names)
    assert (result.staging_dir / "payload" / "vendor" / "black").is_dir()
    assert (result.staging_dir / "payload" / "vendor" / "packaging").is_dir()
    assert (result.staging_dir / "payload" / "packaging" / "install.py").is_file()
    assert (result.staging_dir / "payload" / "packaging" / "bootstrap.py").is_file()


def test_build_product_artifact_requires_vendor_py39(tmp_path: Path) -> None:
    repo_root = _make_product_repo(tmp_path / "repo")
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    with pytest.raises(RuntimeError, match="vendor_py39 directory not found"):
        product_package.build_product_artifact(
            repo_root=repo_root,
            version="0.2.0",
            artifacts_dir=artifacts_dir,
            tree_sitter_core_stager=_existing_tree_sitter_stager,
            strip_shared_objects=False,
            validate_python_tooling=False,
            print_status=False,
            archive_password="pw",
        )


def test_installed_desktop_entry_hardcodes_selected_install_dir() -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)

    desktop_entry = installer_module.build_installed_desktop_entry(
        "/home/default/tools/code_studio",
        manifest,
    )

    assert "/home/default/tools/code_studio" in desktop_entry
    assert "run_editor.py" in desktop_entry
    assert "%k" not in desktop_entry
    assert "/bin/sh" not in desktop_entry
    assert "/opt/freecad/AppRun" in desktop_entry


def test_installed_desktop_entry_must_not_reference_staging_suffix() -> None:
    """Regression: _do_install must pass the final install_dir, not stage_dir.

    The staged-install flow creates a temporary directory named
    ``<install_dir>_installing`` and later renames it to the final path.
    The .desktop entry must embed the *final* path so that Exec= and Icon=
    resolve correctly after the rename.
    """
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)

    final_install_dir = "/home/default/choreboy_code_studio_v0.2.0"
    desktop_entry = installer_module.build_installed_desktop_entry(
        final_install_dir,
        manifest,
    )

    assert final_install_dir in desktop_entry
    assert "_installing" not in desktop_entry
    assert "Icon=" in desktop_entry
    assert "Python_Icon.png" in desktop_entry
    assert "StartupNotify=true" in desktop_entry


def test_installed_project_desktop_entry_runs_from_app_files_root() -> None:
    installer_module = _load_module("distribution_installer_project", "packaging/install.py")
    manifest = installer_module.PackageManifest(
        **{
            **_build_installer_manifest(installer_module).__dict__,
            "package_kind": "project",
            "entry_relative_path": "app_files/app/main.py",
            "icon_relative_path": "",
        }
    )

    desktop_entry = installer_module.build_installed_desktop_entry(
        "/home/default/classic_pos",
        manifest,
    )

    assert "/home/default/classic_pos" in desktop_entry
    assert "entry_rel='app_files/app/main.py'" in desktop_entry
    assert "os.path.join(root, 'app_files')" in desktop_entry
    assert "os.chdir(runtime_root)" in desktop_entry


def test_package_root_prefers_desktop_launcher_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer_env_root", "packaging/install.py")
    package_root = tmp_path / "package_root"
    package_root.mkdir()
    monkeypatch.setenv(installer_module.CBCS_PACKAGE_ROOT_ENV, str(package_root))

    assert installer_module._package_root() == package_root.resolve()


def test_publish_launcher_copy_returns_warning_on_permission_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    installer_module = _load_module("distribution_installer_publish", "packaging/install.py")
    launcher_path = tmp_path / "app.desktop"
    launcher_path.write_text("[Desktop Entry]\n", encoding="utf-8")

    def _raise_permission(*_args, **_kwargs):
        raise PermissionError("menu denied")

    monkeypatch.setattr(installer_module.shutil, "copy2", _raise_permission)

    result = installer_module.publish_launcher_copy(launcher_path, tmp_path / "applications")

    assert result.ok is False
    assert "PermissionError" in result.error
    assert result.path.endswith("applications/app.desktop")


def _icon_path_from_desktop(text: str) -> Path:
    for line in text.splitlines():
        if line.startswith("Icon="):
            return Path(line.split("=", 1)[1])
    raise AssertionError("Icon= missing from desktop entry")


def test_desktop_shortcut_icon_is_copied_off_xdg_local(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer_desktop_icon", "packaging/install.py")
    install_dir = tmp_path / ".local" / "share" / "FreeCAD" / "Macro" / "Apps" / "invoice_app"
    source_icon = install_dir / "app_files" / "icon.png"
    source_icon.parent.mkdir(parents=True)
    source_icon.write_bytes(b"png-bytes")
    desktop_dir = tmp_path / "Desktop"
    desktop_dir.mkdir()
    launcher_path = install_dir / "invoice_app.desktop"
    launcher_path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Invoice App\n"
        f"Icon={source_icon.resolve()}\n",
        encoding="utf-8",
    )

    result = installer_module.publish_desktop_shortcut(
        launcher_path,
        desktop_dir,
        source_icon,
    )

    assert result.ok is True
    published_icon = _icon_path_from_desktop(Path(result.path).read_text(encoding="utf-8"))
    assert published_icon == source_icon.resolve()
    assert list(desktop_dir.glob("*.png")) == []
    assert list(desktop_dir.glob(".*.png")) == []


def test_desktop_shortcut_icon_falls_back_to_visible_sidecar_when_hidden_name_is_denied(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    installer_module = _load_module(
        "distribution_installer_desktop_icon_sidecar",
        "packaging/install.py",
    )
    install_dir = tmp_path / ".local" / "share" / "FreeCAD" / "Macro" / "Apps" / "invoice_app"
    source_icon = install_dir / "app_files" / "icon.png"
    source_icon.parent.mkdir(parents=True)
    source_icon.write_bytes(b"png-bytes")
    desktop_dir = tmp_path / "Desktop"
    desktop_dir.mkdir()
    launcher_path = install_dir / "invoice_app.desktop"
    launcher_path.write_text(
        "[Desktop Entry]\n"
        f"Icon={source_icon.resolve()}\n",
        encoding="utf-8",
    )
    real_copy2 = shutil.copy2

    def _deny_hidden_names(src: str, dst: str) -> str:
        if Path(dst).name.startswith("."):
            raise PermissionError(f"hidden name denied: {dst}")
        return real_copy2(src, dst)

    monkeypatch.setattr(installer_module.shutil, "copy2", _deny_hidden_names)

    result = installer_module.publish_desktop_shortcut(
        launcher_path,
        desktop_dir,
        source_icon,
    )

    assert result.ok is True
    published_icon = _icon_path_from_desktop(Path(result.path).read_text(encoding="utf-8"))
    assert published_icon == source_icon.resolve()
    assert list(desktop_dir.glob("*.png")) == []
    assert list(desktop_dir.glob(".*.png")) == []


@pytest.mark.parametrize(
    "install_parts",
    (
        ("choreboy_code_studio_v0.2.0",),
        ("Desktop", ".Apps", "invoice_app"),
    ),
)
def test_desktop_shortcut_keeps_icon_outside_xdg_local(
    tmp_path: Path,
    install_parts: tuple[str, ...],
) -> None:
    installer_module = _load_module(
        "distribution_installer_desktop_icon_keep",
        "packaging/install.py",
    )
    install_dir = tmp_path.joinpath(*install_parts)
    source_icon = install_dir / "app" / "ui" / "icons" / "Python_Icon.png"
    source_icon.parent.mkdir(parents=True)
    source_icon.write_bytes(b"product-icon")
    desktop_dir = tmp_path / "published_desktop"
    desktop_dir.mkdir()
    launcher_path = install_dir / "app.desktop"
    launcher_path.write_text(
        "[Desktop Entry]\n"
        f"Icon={source_icon.resolve()}\n",
        encoding="utf-8",
    )

    result = installer_module.publish_desktop_shortcut(
        launcher_path,
        desktop_dir,
        source_icon,
    )

    assert result.ok is True
    published_icon = _icon_path_from_desktop(
        Path(result.path).read_text(encoding="utf-8")
    )
    assert published_icon == source_icon.resolve()
    assert list(desktop_dir.glob("*.png")) == []
    assert list(desktop_dir.glob(".*.png")) == []


def test_build_staging_location_warning_requires_home_default_staging() -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)

    warning = installer_module.build_staging_location_warning(
        Path("/tmp/choreboy_code_studio_installer_v0.2"),
        manifest,
    )

    assert warning is not None
    assert "/home/default/" in warning


def test_build_staging_location_warning_allows_home_default_staging() -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)

    warning = installer_module.build_staging_location_warning(
        Path("/home/default/choreboy_code_studio_installer_v0.2"),
        manifest,
    )

    assert warning is None


def test_verify_package_checksums_accepts_matching_file(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    file_path = tmp_path / "payload" / "run_editor.py"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("print('ok')\n", encoding="utf-8")
    digest = installer_module._compute_sha256(file_path)
    manifest = _build_installer_manifest(installer_module)
    manifest = installer_module.PackageManifest(
        **{
            **manifest.__dict__,
            "checksums": (
                installer_module.ArtifactChecksum(
                    relative_path="payload/run_editor.py",
                    sha256=digest,
                    size_bytes=file_path.stat().st_size,
                ),
            ),
        }
    )

    installer_module.verify_package_checksums(tmp_path, manifest)


def test_discover_existing_installs_filters_on_package_id(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)
    matching = tmp_path / "code_studio_v0.1"
    matching.mkdir()
    (matching / manifest.install_marker_filename).write_text(
        json.dumps({"package_id": manifest.package_id, "version": "0.1.0"}),
        encoding="utf-8",
    )
    other = tmp_path / "other_tool"
    other.mkdir()
    (other / manifest.install_marker_filename).write_text(
        json.dumps({"package_id": "different_package", "version": "1.0.0"}),
        encoding="utf-8",
    )

    installs = installer_module.discover_existing_installs(
        parent_dir=tmp_path,
        manifest=manifest,
    )

    assert installs == [{"path": str(matching.resolve()), "version": "0.1.0"}]


def test_directory_page_is_complete_with_default_path(qapp) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)
    page = installer_module.DirectoryPage(manifest)

    assert page.path_edit.text() == installer_module.build_default_install_dir(manifest)
    assert page.isComplete() is True


def test_directory_page_is_not_complete_when_empty(qapp) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    manifest = _build_installer_manifest(installer_module)
    page = installer_module.DirectoryPage(manifest)

    page.path_edit.clear()
    assert page.isComplete() is False


def test_classify_install_slot_missing_path_is_empty(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "missing_slot"

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_EMPTY
    assert occupancy.path == str(target.expanduser())
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_CONTINUE


def test_classify_install_slot_empty_directory_is_empty(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "empty_slot"
    target.mkdir()

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_EMPTY
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_CONTINUE


def test_classify_install_slot_same_package_id(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "same_slot"
    target.mkdir()
    (target / "cbcs_installed_package.json").write_text(
        json.dumps({"package_id": "demo_app", "version": "1.2.0"}),
        encoding="utf-8",
    )

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_SAME_PACKAGE
    assert occupancy.occupant_package_id == "demo_app"
    assert occupancy.occupant_version == "1.2.0"
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_CONFIRM_REPLACE


def test_classify_install_slot_foreign_package_id(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "foreign_slot"
    target.mkdir()
    (target / "cbcs_installed_package.json").write_text(
        json.dumps({"package_id": "other_app", "version": "3.0.0"}),
        encoding="utf-8",
    )

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_FOREIGN_PACKAGE
    assert occupancy.occupant_package_id == "other_app"
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_REFUSE
    assert "other_app" in installer_module.slot_refusal_message(occupancy)


def test_classify_install_slot_unmarked_without_marker(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "unmarked_slot"
    target.mkdir()
    (target / "notes.txt").write_text("not a package\n", encoding="utf-8")

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_UNMARKED
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_REFUSE
    assert installer_module.slot_refusal_message(occupancy)


def test_classify_install_slot_unmarked_when_path_is_file(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "blocked_file"
    target.write_text("not a directory\n", encoding="utf-8")

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_UNMARKED
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_REFUSE


def test_classify_install_slot_unmarked_when_marker_unreadable(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "broken_marker"
    target.mkdir()
    (target / "cbcs_installed_package.json").write_text("{not-json", encoding="utf-8")

    occupancy = installer_module.classify_install_slot(
        target,
        package_id="demo_app",
        marker_filename="cbcs_installed_package.json",
    )

    assert occupancy.kind == installer_module.SLOT_UNMARKED
    assert installer_module.install_slot_decision(occupancy) == installer_module.SLOT_ACTION_REFUSE


def test_build_default_install_dir_expands_user_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    monkeypatch.setenv("HOME", str(tmp_path))
    manifest = installer_module.PackageManifest(
        **{
            **_build_installer_manifest(installer_module).__dict__,
            "package_kind": "project",
            "default_install_base": "~/.local/share/FreeCAD/Macro/Apps",
            "default_install_dirname": "demo_app",
            "ask_install_location": False,
        }
    )

    install_dir = installer_module.build_default_install_dir(manifest)

    assert install_dir == str(tmp_path / ".local/share/FreeCAD/Macro/Apps/demo_app")
    assert installer_module.resolve_silent_install_dir(manifest) == Path(install_dir)


def test_ensure_install_parent_creates_missing_parent(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "FreeCAD" / "Macro" / "Apps" / "demo_app"

    parent = installer_module.ensure_install_parent(target)

    assert parent == target.parent
    assert parent.is_dir()
    assert not target.exists()


def test_ensure_install_parent_raises_without_rewriting_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    target = tmp_path / "blocked" / "demo_app"

    def _raise_oserror(self, *args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "mkdir", _raise_oserror)

    with pytest.raises(OSError, match="blocked") as exc_info:
        installer_module.ensure_install_parent(target)

    assert "/home/default" not in str(exc_info.value)
    assert str(target) not in ["/home/default", str(Path("/home/default"))]


def test_project_export_seeds_silent_apps_slot(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (project / "cbcs").mkdir()
    (project / "cbcs" / "project.json").write_text('{"name":"Demo App"}\n', encoding="utf-8")

    result = package_project(
        project_root=str(project),
        project_name="Demo App",
        entry_file="main.py",
        output_dir=str(tmp_path / "exports"),
    )

    manifest_payload = json.loads(Path(result.artifact_root, "package_manifest.json").read_text(encoding="utf-8"))
    assert result.success is True
    assert manifest_payload["default_install_base"] == FREECAD_APPS_BASE
    assert manifest_payload["default_install_dirname"] == build_apps_slot_dirname("demo_app")
    assert manifest_payload["default_install_dirname"] == "demo_app"
    assert manifest_payload["launcher_filename"] == "demo_app.desktop"
    assert "_v" not in manifest_payload["default_install_dirname"]
    assert manifest_payload["ask_install_location"] is False
    assert manifest_payload["default_install_base"] == "/home/default/FreeCAD/Apps"


def test_product_manifest_stays_versioned_under_freecad_cbcs() -> None:
    manifest = product_package.build_product_manifest(version="0.2.0")

    assert manifest.default_install_base == "/home/default/FreeCAD/CBCS"
    assert manifest.default_install_dirname == "choreboy_code_studio_v0.2.0"
    assert manifest.ask_install_location is True


def test_create_distribution_manifest_always_writes_ask_install_location() -> None:
    manifest = create_distribution_manifest(
        package_kind=PACKAGE_KIND_PROJECT,
        profile=PACKAGE_PROFILE_INSTALLABLE,
        package_id="demo_app",
        display_name="Demo App",
        version="1.0.0",
        description="",
        entry_relative_path="app_files/main.py",
        launcher_mode=LAUNCHER_MODE_ABSOLUTE_INSTALL_ROOT,
    )
    payload = manifest.to_dict()
    parsed = parse_distribution_manifest(payload)

    assert payload["ask_install_location"] is False
    assert parsed.ask_install_location is False


def test_parse_distribution_manifest_rejects_non_bool_ask_install_location() -> None:
    manifest = create_distribution_manifest(
        package_kind=PACKAGE_KIND_PROJECT,
        profile=PACKAGE_PROFILE_INSTALLABLE,
        package_id="demo_app",
        display_name="Demo App",
        version="1.0.0",
        description="",
        entry_relative_path="app_files/main.py",
        launcher_mode=LAUNCHER_MODE_ABSOLUTE_INSTALL_ROOT,
    )
    payload = manifest.to_dict()
    payload["ask_install_location"] = "yes"

    with pytest.raises(ValueError, match="ask_install_location must be a boolean"):
        parse_distribution_manifest(payload)


def test_load_package_manifest_reads_ask_install_location(tmp_path: Path) -> None:
    installer_module = _load_module("distribution_installer", "packaging/install.py")
    payload = create_distribution_manifest(
        package_kind=PACKAGE_KIND_PROJECT,
        profile=PACKAGE_PROFILE_INSTALLABLE,
        package_id="demo_app",
        display_name="Demo App",
        version="1.0.0",
        description="",
        entry_relative_path="app_files/main.py",
        launcher_mode=LAUNCHER_MODE_ABSOLUTE_INSTALL_ROOT,
        default_install_base="~/.local/share/FreeCAD/Macro/Apps",
        default_install_dirname="demo_app",
        ask_install_location=False,
    ).to_dict()
    payload["checksums"] = []
    (tmp_path / "package_manifest.json").write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )

    loaded = installer_module.load_package_manifest(tmp_path)

    assert loaded.ask_install_location is False
    assert loaded.default_install_base == "~/.local/share/FreeCAD/Macro/Apps"
    assert loaded.default_install_dirname == "demo_app"


def _project_manifest(display_name: str = "Shop Tracker", version: str = "1.2.0"):
    return create_distribution_manifest(
        package_kind=PACKAGE_KIND_PROJECT,
        profile=PACKAGE_PROFILE_INSTALLABLE,
        package_id="shop_tracker",
        display_name=display_name,
        version=version,
        description="",
        entry_relative_path="app.py",
        launcher_mode=LAUNCHER_MODE_ABSOLUTE_INSTALL_ROOT,
        launcher_filename="shop_tracker.desktop",
        icon_relative_path="icon.png",
        default_install_base="/home/default/FreeCAD/Apps",
        default_install_dirname="shop_tracker",
    )


def _write_payload(package_root: Path, source: str = "print('installed')\n") -> None:
    payload = package_root / "payload"
    payload.mkdir(parents=True, exist_ok=True)
    (payload / "app.py").write_text(source, encoding="utf-8")
    (payload / "icon.png").write_bytes(b"png")


def test_slot_dirname_follows_package_id_when_title_changes(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (project / "cbcs").mkdir()
    (project / "cbcs" / "project.json").write_text('{"name":"Shop Tracker"}\n', encoding="utf-8")
    package_json = project / "cbcs" / "package.json"
    package_json.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "package_id": "shop_tracker",
                "display_name": "Shop Tracker",
                "version": "1.0.0",
            }
        ),
        encoding="utf-8",
    )

    first = package_project(
        project_root=str(project),
        project_name="Shop Tracker",
        entry_file="main.py",
        output_dir=str(tmp_path / "exports-a"),
    )
    package_json.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "package_id": "shop_tracker",
                "display_name": "Workshop Tracker",
                "version": "1.0.0",
            }
        ),
        encoding="utf-8",
    )
    second = package_project(
        project_root=str(project),
        project_name="Shop Tracker",
        entry_file="main.py",
        output_dir=str(tmp_path / "exports-b"),
    )

    first_manifest = json.loads(Path(first.artifact_root, "package_manifest.json").read_text(encoding="utf-8"))
    second_manifest = json.loads(Path(second.artifact_root, "package_manifest.json").read_text(encoding="utf-8"))
    assert first_manifest["default_install_dirname"] == "shop_tracker"
    assert second_manifest["default_install_dirname"] == "shop_tracker"
    assert second_manifest["launcher_filename"] == "shop_tracker.desktop"
    assert second_manifest["display_name"] == "Workshop Tracker"
    assert second_manifest["launcher_name"] == "Workshop Tracker"


def test_replace_keeps_a_data_file_the_payload_does_not_own(tmp_path: Path) -> None:
    installer = _load_module("distribution_installer_replace", "packaging/install.py")
    package_root = tmp_path / "package"
    _write_payload(package_root, "print('new')\n")
    install_dir = tmp_path / "Apps" / "shop_tracker"
    install_dir.mkdir(parents=True)
    (install_dir / "app.py").write_text("print('old')\n", encoding="utf-8")
    (install_dir / "notes.txt").write_text("keep me\n", encoding="utf-8")
    (install_dir / "cbcs_installed_package.json").write_text(
        json.dumps(
            {
                "package_id": "shop_tracker",
                "version": "1.0.0",
                "owned_relative_paths": ["app.py", "cbcs_installed_package.json", "shop_tracker.desktop"],
            }
        ),
        encoding="utf-8",
    )
    home = tmp_path / "home"
    home.mkdir()

    outcome = installer.perform_install(
        manifest=_project_manifest(),
        package_root=package_root,
        install_dir=install_dir,
        home_roots=[home],
    )

    assert outcome.ok is True
    assert (install_dir / "notes.txt").read_text(encoding="utf-8") == "keep me\n"
    assert "print('new')" in (install_dir / "app.py").read_text(encoding="utf-8")
    assert (home / "shop_tracker.desktop").is_file()
    assert not (home / "Desktop").exists()


def test_uninstall_removes_launchers_and_keeps_data_unless_asked(tmp_path: Path) -> None:
    installer = _load_module("distribution_installer_uninstall", "packaging/install.py")
    package_root = tmp_path / "package"
    _write_payload(package_root)
    nested = package_root / "payload" / "app"
    nested.mkdir()
    (nested / "window.py").write_text("window\n", encoding="utf-8")
    install_dir = tmp_path / "Apps" / "shop_tracker"
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    outcome = installer.perform_install(
        manifest=_project_manifest(),
        package_root=package_root,
        install_dir=install_dir,
        home_roots=[home],
    )
    assert outcome.ok is True
    (install_dir / "notes.txt").write_text("keep me\n", encoding="utf-8")
    menu = home / ".local" / "share" / "applications" / "shop_tracker.desktop"
    desktop = home / "Desktop" / "shop_tracker.desktop"
    icon = install_dir / "icon.png"
    assert menu.is_file()
    assert desktop.is_file()
    assert icon.is_file()

    kept = installer.uninstall_installed_package(
        install_dir,
        marker_filename="cbcs_installed_package.json",
        delete_data=False,
        home_roots=[home],
    )

    assert not menu.exists()
    assert not desktop.exists()
    assert not (home / "shop_tracker.desktop").exists()
    assert not icon.exists()
    assert (install_dir / "notes.txt").read_text(encoding="utf-8") == "keep me\n"
    assert not (install_dir / "app").exists()
    assert kept.kept_data_dir

    installer.uninstall_installed_package(
        install_dir,
        marker_filename="cbcs_installed_package.json",
        delete_data=True,
        home_roots=[home],
    )
    assert not install_dir.exists()


def test_a_shipped_file_the_app_changed_is_kept_as_data(tmp_path: Path) -> None:
    installer = _load_module("distribution_installer_changed_data", "packaging/install.py")
    package_root = tmp_path / "package"
    _write_payload(package_root)
    (package_root / "payload" / "tasks.sqlite3").write_bytes(b"empty db")
    install_dir = tmp_path / "Apps" / "shop_tracker"
    home = tmp_path / "home"
    home.mkdir()
    assert installer.perform_install(
        manifest=_project_manifest(), package_root=package_root, install_dir=install_dir, home_roots=[home]
    ).ok
    (install_dir / "tasks.sqlite3").write_bytes(b"the shop's tasks")
    (install_dir / "__pycache__").mkdir()
    (install_dir / "__pycache__" / "app.cpython-39.pyc").write_bytes(b"cache")

    assert installer.perform_install(
        manifest=_project_manifest(), package_root=package_root, install_dir=install_dir, home_roots=[home]
    ).ok
    assert (install_dir / "tasks.sqlite3").read_bytes() == b"the shop's tasks"
    assert installer.perform_install(
        manifest=_project_manifest(), package_root=package_root, install_dir=install_dir, home_roots=[home]
    ).ok
    assert (install_dir / "tasks.sqlite3").read_bytes() == b"the shop's tasks"

    plan = installer.plan_uninstall(install_dir, marker_filename="cbcs_installed_package.json", home_roots=[home])
    assert plan.data_files == ("tasks.sqlite3",)
    installer.uninstall_installed_package(
        install_dir, marker_filename="cbcs_installed_package.json", delete_data=False, home_roots=[home]
    )
    assert (install_dir / "tasks.sqlite3").read_bytes() == b"the shop's tasks"
    assert not (install_dir / "app.py").exists()
    assert not (install_dir / "__pycache__").exists()


def test_replace_migrates_data_out_of_the_old_local_slot(tmp_path: Path) -> None:
    installer = _load_module("distribution_installer_migrate", "packaging/install.py")
    package_root = tmp_path / "package"
    _write_payload(package_root)
    legacy_base = tmp_path / "legacy-apps"
    legacy_slot = legacy_base / "shop_tracker"
    (legacy_slot / "data").mkdir(parents=True)
    (legacy_slot / "data" / "keep.txt").write_text("from the old slot\n", encoding="utf-8")
    (legacy_slot / "cbcs_installed_package.json").write_text(
        json.dumps({"package_id": "shop_tracker", "version": "1.0.0", "launcher_filename": "Shop Tracker.desktop"}),
        encoding="utf-8",
    )
    install_dir = tmp_path / "Apps" / "shop_tracker"
    home = tmp_path / "home"
    home.mkdir()

    outcome = installer.perform_install(
        manifest=_project_manifest(),
        package_root=package_root,
        install_dir=install_dir,
        home_roots=[home],
        legacy_bases=[legacy_base],
    )

    assert outcome.ok is True
    assert (install_dir / "data" / "keep.txt").read_text(encoding="utf-8") == "from the old slot\n"
    assert not legacy_slot.exists()


def test_launcher_failure_is_a_warning_after_files_are_installed(tmp_path: Path) -> None:
    installer = _load_module("distribution_installer_launcher_warn", "packaging/install.py")
    package_root = tmp_path / "package"
    _write_payload(package_root)
    install_dir = tmp_path / "Apps" / "shop_tracker"
    blocked_home = tmp_path / "not-a-directory"
    blocked_home.write_text("x", encoding="utf-8")

    outcome = installer.perform_install(
        manifest=_project_manifest(),
        package_root=package_root,
        install_dir=install_dir,
        home_roots=[blocked_home],
    )

    assert outcome.ok is True
    assert outcome.warnings
    assert (install_dir / "app.py").is_file()
    assert "print('installed')" in (install_dir / "app.py").read_text(encoding="utf-8")


def test_denied_menu_copy_is_not_a_done_page_warning(tmp_path: Path) -> None:
    # ChoreBoy denies ~/.local/share/applications; the home launcher still has to land.
    installer = _load_module("distribution_installer_menu_denied", "packaging/install.py")
    package_root = tmp_path / "package"
    _write_payload(package_root)
    install_dir = tmp_path / "Apps" / "shop_tracker"
    home = tmp_path / "home"
    (home / ".local" / "share").mkdir(parents=True)
    (home / ".local" / "share" / "applications").write_text("not a folder", encoding="utf-8")

    outcome = installer.perform_install(
        manifest=_project_manifest(),
        package_root=package_root,
        install_dir=install_dir,
        home_roots=[home],
    )

    assert outcome.ok is True
    assert outcome.warnings == ()
    assert str(home / "shop_tracker.desktop") in outcome.published_paths
    assert not any(".local/share/applications" in path for path in outcome.published_paths)


def test_product_include_files_stage_form_builder_helper_entrypoints() -> None:
    assert "run_form_preview.py" in product_package.INCLUDE_FILES
    assert "run_schema_helper.py" in product_package.INCLUDE_FILES
    assert "bundled_plugins" in product_package.INCLUDE_DIRS
