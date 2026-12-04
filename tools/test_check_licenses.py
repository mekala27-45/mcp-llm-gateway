import sys
from email.message import Message
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from check_licenses import (
    ExpressionError,
    Package,
    check_packages,
    evaluate_expression,
    license_from_metadata,
    normalize_license,
)


def test_single_allowed_license_passes() -> None:
    assert check_packages([Package("demo", "1.0", "MIT")]) == []


def test_copyleft_license_fails() -> None:
    findings = check_packages([Package("demo", "1.0", "GPL-3.0-only")])
    assert len(findings) == 1
    assert findings[0].reason == "license outside the allow list"


def test_missing_license_fails_closed() -> None:
    findings = check_packages([Package("demo", "1.0", "")])
    assert len(findings) == 1
    assert findings[0].reason == "no license in package metadata"


def test_and_requires_every_part() -> None:
    assert evaluate_expression("Apache-2.0 AND CNRI-Python")
    assert not evaluate_expression("Apache-2.0 AND GPL-3.0-only")


def test_or_needs_one_allowed_part() -> None:
    assert evaluate_expression("Apache-2.0 OR BSD-3-Clause")
    assert evaluate_expression("GPL-3.0-only OR MIT")
    assert not evaluate_expression("GPL-3.0-only OR LGPL-3.0-only")


def test_parentheses_and_precedence() -> None:
    assert evaluate_expression("(MIT OR GPL-3.0-only) AND Apache-2.0")
    assert not evaluate_expression("MIT AND (GPL-3.0-only OR LGPL-3.0-only)")


def test_with_exception_uses_base_license() -> None:
    assert evaluate_expression("Apache-2.0 WITH LLVM-exception")
    assert not evaluate_expression("GPL-3.0-only WITH Classpath-exception-2.0")


@pytest.mark.parametrize(
    "expression",
    ["", "MIT AND", "(MIT", "MIT Apache-2.0", "AND MIT", "MIT WITH"],
)
def test_malformed_expression_raises(expression: str) -> None:
    with pytest.raises(ExpressionError):
        evaluate_expression(expression)


def test_malformed_expression_becomes_a_finding() -> None:
    findings = check_packages([Package("demo", "1.0", "MIT AND")])
    assert len(findings) == 1
    assert "ends early" in findings[0].reason


def test_aliases_and_full_license_text() -> None:
    assert normalize_license("Apache 2.0") == "Apache-2.0"
    assert normalize_license("MIT License") == "MIT"
    full_text = (
        "MIT License\n\nCopyright (c) 2022 Example\n\n" + "Permission is hereby granted. " * 10
    )
    assert normalize_license(full_text) == "MIT"
    assert normalize_license("Some custom terms. " * 20) == ""


def test_duplicate_packages_checked_once() -> None:
    packages = [
        Package("Demo_Pkg", "1.0", "GPL-3.0-only"),
        Package("demo-pkg", "1.0", "GPL-3.0-only"),
    ]
    assert len(check_packages(packages)) == 1


def test_metadata_prefers_expression_then_field_then_classifier() -> None:
    meta = Message()
    meta["License-Expression"] = "BSD-3-Clause"
    meta["License"] = "MIT"
    assert license_from_metadata(meta) == "BSD-3-Clause"

    meta = Message()
    meta["License"] = "UNKNOWN"
    meta["Classifier"] = "License :: OSI Approved :: MIT License"
    assert license_from_metadata(meta) == "MIT"

    meta = Message()
    meta["Classifier"] = "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)"
    assert license_from_metadata(meta) == "MPL-2.0"

    assert license_from_metadata(Message()) == ""
