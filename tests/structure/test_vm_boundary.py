"""The microVM package rule, checked with `ast` over the source tree.

Only four `src/runner/vm/` modules name the SDK's handle types, one module
fakes the SDK, and the seven pre-package modules stay deleted. That only
`src/runner/vm/` imports `microsandbox` is the import-linter contract
`only-runner-vm-imports-microsandbox`.
"""

from __future__ import annotations

import ast
import re

from tests.structure.walker import SRC_ROOT as SRC
from tests.structure.walker import TESTS_ROOT as TESTS
from tests.structure.walker import parse, py_files, where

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
FAKE_SDK = TESTS / "support" / "fakes" / "sdk.py"
SKIPPED_PARTS = ("knowledge", "pypsa_app.egg-info")
OLD_PATHS = (
    "runner/vmguest.py",
    "runner/vmhost.py",
    "runner/vmimage.py",
    "runner/vmlifecycle.py",
    "runner/percall/vmstream.py",
    "runner/percall/vm.py",
    "runner/transports/microvm.py",
)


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
        f"{where(path, node)} names {name}"
        for path in py_files(SRC / "runner", exclude=SKIPPED_PARTS)
        if path not in SDK_TYPE_MODULES
        for node in ast.walk(parse(path))
        for name in _sdk_type_names(node)
    ]
    assert not offenders, f"SDK handle types leak out of the substrate: {offenders}"


def test_one_fake_sdk_under_tests() -> None:
    offenders = [
        f"{where(path, node)} defines {node.name}"
        for path in py_files(TESTS, exclude=SKIPPED_PARTS)
        if path != FAKE_SDK
        for node in ast.walk(parse(path))
        if isinstance(node, ast.ClassDef) and FAKE_CLASS.match(node.name)
    ]
    assert not offenders, (
        f"fakes of the SDK belong in tests/support/fakes/sdk.py: {offenders}"
    )


def test_pre_package_modules_are_gone() -> None:
    present = [rel for rel in OLD_PATHS if (SRC / rel).exists()]
    assert not present, f"deleted modules are back under src/: {present}"
