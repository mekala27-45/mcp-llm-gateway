"""Fail when an installed dependency carries a license outside the allow list.

The check reads package metadata from the synced environment, so it covers
exactly the versions in uv.lock. It makes no network calls. A package with no
readable license fails, because absence of evidence is not permission.

Run it with: make audit
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from importlib import metadata
from typing import Protocol

ALLOWED = frozenset(
    {
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "CC0-1.0",
        "CNRI-Python",
        "ISC",
        "MIT",
        "MIT-0",
        "MPL-2.0",
        "PSF-2.0",
        "Python-2.0",
        "Unlicense",
        "Zlib",
    }
)

ALIASES = {
    "apache 2": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "bsd license": "BSD-3-Clause",
    "mit license": "MIT",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
}

CLASSIFIER_LICENSES = {
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD-3-Clause",
    "ISC License (ISCL)": "ISC",
    "MIT License": "MIT",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "Python Software Foundation License": "PSF-2.0",
    "The Unlicense (Unlicense)": "Unlicense",
    "zlib/libpng License": "Zlib",
}

TOKEN = re.compile(r"\(|\)|[^\s()]+")


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    license_text: str


@dataclass(frozen=True)
class Finding:
    name: str
    version: str
    license_text: str
    reason: str


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def normalize_license(raw: str) -> str:
    """Map one license name or a full license text to a short identifier."""
    text = raw.strip()
    if not text:
        return ""
    first_line = text.splitlines()[0].strip().rstrip(":")
    alias = ALIASES.get(first_line.lower())
    if alias is not None:
        return alias
    if len(text) > 120:
        # Some packages paste the whole license into the License field.
        head = text[:400].lower()
        if "mit license" in head:
            return "MIT"
        if "apache license" in head and "version 2.0" in head:
            return "Apache-2.0"
        if "mozilla public license" in head:
            return "MPL-2.0"
        return ""
    return ALIASES.get(text.lower(), text)


class ExpressionError(ValueError):
    pass


def evaluate_expression(expression: str) -> bool:
    """Evaluate an SPDX style expression against the allow list.

    AND requires every part to be allowed. OR requires one allowed part, so
    a dual licensed package passes on the license I actually rely on. An
    unknown identifier is not allowed, and a malformed expression raises.
    """
    tokens = TOKEN.findall(expression)
    if not tokens:
        raise ExpressionError("empty license expression")
    position = 0

    def peek() -> str | None:
        return tokens[position] if position < len(tokens) else None

    def parse_or() -> bool:
        nonlocal position
        value = parse_and()
        while peek() is not None and peek().upper() == "OR":  # type: ignore[union-attr]
            position += 1
            value = parse_and() or value
        return value

    def parse_and() -> bool:
        nonlocal position
        value = parse_atom()
        while peek() is not None and peek().upper() == "AND":  # type: ignore[union-attr]
            position += 1
            value = parse_atom() and value
        return value

    def parse_atom() -> bool:
        nonlocal position
        token = peek()
        if token is None:
            raise ExpressionError("license expression ends early")
        if token == "(":
            position += 1
            value = parse_or()
            if peek() != ")":
                raise ExpressionError("license expression misses a closing bracket")
            position += 1
            return value
        if token == ")" or token.upper() in {"AND", "OR", "WITH"}:
            raise ExpressionError(f"unexpected {token} in license expression")
        position += 1
        if peek() is not None and peek().upper() == "WITH":  # type: ignore[union-attr]
            # A WITH exception narrows a license. It does not change which
            # base license applies, so the base identifier decides.
            position += 1
            if peek() is None:
                raise ExpressionError("WITH without an exception name")
            position += 1
        return normalize_license(token) in ALLOWED

    result = parse_or()
    if position != len(tokens):
        raise ExpressionError("license expression has trailing tokens")
    return result


def check_package(package: Package) -> Finding | None:
    raw = package.license_text.strip()
    if not raw:
        return Finding(package.name, package.version, raw, "no license in package metadata")
    normalized = normalize_license(raw)
    if normalized in ALLOWED:
        return None
    try:
        if evaluate_expression(raw):
            return None
    except ExpressionError as error:
        return Finding(package.name, package.version, raw, str(error))
    return Finding(package.name, package.version, raw, "license outside the allow list")


def check_packages(packages: list[Package]) -> list[Finding]:
    findings = []
    seen: set[tuple[str, str]] = set()
    for package in sorted(packages, key=lambda item: normalize_name(item.name)):
        key = (normalize_name(package.name), package.version)
        if key in seen:
            continue
        seen.add(key)
        finding = check_package(package)
        if finding is not None:
            findings.append(finding)
    return findings


class MetadataLike(Protocol):
    def get(self, name: str) -> str | None: ...

    def get_all(self, name: str) -> list[str] | None: ...


def license_from_metadata(meta: MetadataLike) -> str:
    expression = meta.get("License-Expression")
    if expression:
        return expression
    license_field = meta.get("License")
    if license_field and license_field.strip().upper() != "UNKNOWN":
        return license_field
    for classifier in meta.get_all("Classifier") or []:
        if classifier.startswith("License ::"):
            name = classifier.rsplit("::", 1)[-1].strip()
            mapped = CLASSIFIER_LICENSES.get(name)
            if mapped is not None:
                return mapped
    return ""


def installed_packages() -> list[Package]:
    packages = []
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if not name:
            continue
        packages.append(
            Package(
                name=name,
                version=dist.version,
                license_text=license_from_metadata(dist.metadata),
            )
        )
    return packages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print findings as JSON")
    args = parser.parse_args(argv)

    packages = installed_packages()
    findings = check_packages(packages)
    if args.json:
        print(
            json.dumps(
                {
                    "checked": len(packages),
                    "findings": [finding.__dict__ for finding in findings],
                },
                indent=2,
                sort_keys=True,
            )
        )
    elif findings:
        print(f"license gate failed for {len(findings)} of {len(packages)} packages:")
        for finding in findings:
            shown = finding.license_text.splitlines()[0][:80] if finding.license_text else "-"
            print(f"  {finding.name} {finding.version}: {shown} ({finding.reason})")
        print("Add the license to the allow list in tools/check_licenses.py only after")
        print("checking it fits how this code is used and redistributed.")
    else:
        print(f"license gate passed for {len(packages)} packages")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
