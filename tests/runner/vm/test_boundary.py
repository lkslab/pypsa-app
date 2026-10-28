"""The microVM package rule, checked with `ast` over the source tree.

Only `src/runner/vm/` imports `microsandbox`, only four of its modules name
the SDK's handle types, and the seven pre-package modules stay deleted.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src"
TESTS = ROOT / "tests"
VM_DIR = SRC / "runner" / "vm"

SDK_TYPES = frozenset({"Sandbox", "SandboxHandle", "ExecHandle", "Image"})
SDK_TYPE_MODULES = frozenset(
    {
        VM_DIR / "host.py",
        VM_DIR / "handle.py",
        VM_DIR / "image.py",
        VM_DIR / "stream.py",
    }
)
FAKE_CLASS = re.compile(r"^_?Fake(Sandbox|Image|ExecHandle|ExecEvent|GuestFs)")
FAKE_SDK = TESTS / "runner" / "vm" / "fake_sdk.py"
SKIPPED_PARTS = frozenset({"knowledge", "pypsa_app.egg-info"})
OLD_PATHS = (
    "runner/vmguest.py",
    "runner/vmhost.py",
    "runner/vmimage.py",
    "runner/vmlifecycle.py",
    "runner/percall/vmstream.py",
    "runner/percall/vm.py",
    "runner/transports/microvm.py",
)


def _py_files(base: Path) -> list[Path]:
    return sorted(
        path
        for path in base.rglob("*.py")
        if not SKIPPED_PARTS.intersection(path.relative_to(base).parts)
    )


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _where(path: Path, node: ast.AST) -> str:
    return f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"


def _imports_sdk(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return any(a.name.split(".")[0] == "microsandbox" for a in node.names)
    if isinstance(node, ast.ImportFrom):
        return node.level == 0 and (node.module or "").split(".")[0] == "microsandbox"
    return False


def test_only_runner_vm_imports_microsandbox() -> None:
    offenders = [
        _where(path, node)
        for path in _py_files(SRC)
        if VM_DIR not in path.parents
        for node in ast.walk(_parse(path))
        if _imports_sdk(node)
    ]
    assert not offenders, f"microsandbox imported outside src/runner/vm/: {offenders}"


def _sdk_type_names(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [
            a.name.split(".")[-1]
            for a in node.names
            if a.name.split(".")[-1] in SDK_TYPES or (a.asname or "") in SDK_TYPES
        ]
    if isinstance(node, ast.Name) and node.id in SDK_TYPES:
        return [node.id]
    if isinstance(node, ast.Attribute) and node.attr in SDK_TYPES:
        return [node.attr]
    return []


def test_sdk_handle_types_are_named_only_in_four_vm_modules() -> None:
    offenders = [
        f"{_where(path, node)} names {name}"
        for path in _py_files(SRC / "runner")
        if path not in SDK_TYPE_MODULES
        for node in ast.walk(_parse(path))
        for name in _sdk_type_names(node)
    ]
    assert not offenders, f"SDK handle types leak out of the substrate: {offenders}"


def test_one_fake_sdk_under_tests() -> None:
    offenders = [
        f"{_where(path, node)} defines {node.name}"
        for path in _py_files(TESTS)
        if path != FAKE_SDK
        for node in ast.walk(_parse(path))
        if isinstance(node, ast.ClassDef) and FAKE_CLASS.match(node.name)
    ]
    assert not offenders, (
        f"fakes of the SDK belong in tests/runner/vm/fake_sdk.py: {offenders}"
    )


def test_pre_package_modules_are_gone() -> None:
    present = [rel for rel in OLD_PATHS if (SRC / rel).exists()]
    assert not present, f"deleted modules are back under src/: {present}"
