# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Build and validate dist/divide_polygon.zip from qgis_plugin/divide_polygon.

Usage:
    python tools/build_qgis_plugin.py             # build ZIP and show pre-flight checks
    python tools/build_qgis_plugin.py --strict    # fail on placeholder/noreply metadata or lint issues
    python tools/build_qgis_plugin.py --install   # also install into detected QGIS profile(s)
"""

import argparse
import ast
import configparser
import os
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_SLUG = "divide_polygon"
PLUGIN_SRC = os.path.join(ROOT, "qgis_plugin", PLUGIN_SLUG)
DIST_DIR = os.path.join(ROOT, "dist")
ZIP_PATH = os.path.join(DIST_DIR, f"{PLUGIN_SLUG}.zip")

MAX_ZIP_BYTES = 25 * 1024 * 1024  # Official QGIS Plugins Repository limit (25 MB)
DISALLOWED_BINARY_EXT = (".dll", ".so", ".dylib", ".exe", ".pyd", ".pyc", ".pyo")

REQUIRED_META = (
    "name",
    "qgisMinimumVersion",
    "qgisMaximumVersion",
    "description",
    "version",
    "author",
    "email",
    "about",
    "icon",
    "homepage",
    "repository",
    "tracker",
    "license",
)


def _check_bandit_rules(src_dir):
    """Static check matching Bandit B101 (assert) and B110 (try/except/pass)."""
    issues = []
    for dirpath, dirnames, filenames in os.walk(src_dir):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".pytest_cache")]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            full = os.path.join(dirpath, fn)
            with open(full, encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=full)
            rel = os.path.relpath(full, src_dir)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    issues.append(f"{rel}:{node.lineno} uses assert (Bandit B101)")
                elif isinstance(node, ast.ExceptHandler):
                    if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                        issues.append(f"{rel}:{node.lineno} uses try/except/pass (Bandit B110)")
    return issues


def validate_plugin(src_dir, strict=False):
    """Validate plugin structure & QGIS Plugins Repository publishing rules."""
    meta_path = os.path.join(src_dir, "metadata.txt")
    if not os.path.isfile(meta_path):
        raise FileNotFoundError(f"Missing metadata.txt in {src_dir}")
    cp = configparser.ConfigParser()
    cp.read(meta_path, encoding="utf-8")
    if "general" not in cp:
        raise ValueError("metadata.txt missing [general] section")
    g = cp["general"]

    for key in REQUIRED_META:
        if not g.get(key, "").strip():
            raise ValueError(f"metadata.txt missing required field: {key}")

    icon_path = os.path.join(src_dir, g["icon"])
    if not os.path.isfile(icon_path):
        raise FileNotFoundError(f"Missing icon referenced in metadata.txt: {icon_path}")

    readme_path = os.path.join(src_dir, "README.md")
    if not os.path.isfile(readme_path):
        raise FileNotFoundError(f"Missing README.md in {src_dir}")

    license_path = os.path.join(src_dir, "LICENSE")
    if not os.path.isfile(license_path):
        raise FileNotFoundError(f"Missing LICENSE in {src_dir}")
    with open(license_path, encoding="utf-8") as f:
        lic_text = f.read()
    if len(lic_text) < 1000 or "GNU GENERAL PUBLIC LICENSE" not in lic_text.upper():
        raise ValueError("LICENSE does not appear to contain the full GNU GPL license text.")

    notices_path = os.path.join(src_dir, "THIRD_PARTY_NOTICES.md")
    if not os.path.isfile(notices_path):
        raise FileNotFoundError(f"Missing THIRD_PARTY_NOTICES.md in {src_dir}")

    core_init = os.path.join(src_dir, "core", "__init__.py")
    if os.path.isfile(core_init):
        with open(core_init, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=core_init)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "__version__" and isinstance(node.value, ast.Constant):
                        if str(node.value.value) != g["version"].strip():
                            raise ValueError(
                                f"Version mismatch: metadata.txt={g['version']!r} vs core/__init__.py={node.value.value!r}"
                            )

    for dirpath, dirnames, filenames in os.walk(src_dir):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".pytest_cache")]
        for fn in filenames:
            low = fn.lower()
            if low.endswith((".pyc", ".pyo")):
                continue
            if low.endswith(DISALLOWED_BINARY_EXT):
                raise ValueError(f"Disallowed binary file inside plugin package: {os.path.join(dirpath, fn)}")

    bandit_issues = _check_bandit_rules(src_dir)
    if bandit_issues:
        raise ValueError("Security scan pre-check failed:\n  - " + "\n  - ".join(bandit_issues))

    warnings = []
    for key in ("email", "homepage", "repository", "tracker"):
        val = g.get(key, "")
        if "example.com" in val.lower() or "<" in val or ">" in val:
            warnings.append(f"metadata.txt '{key}' still uses a placeholder value: {val}")
    email_val = g.get("email", "").lower()
    if "noreply.github.com" in email_val:
        warnings.append(
            "metadata.txt 'email' uses GitHub noreply; plugins.qgis.org sends a mandatory confirmation token to this address."
        )

    if strict and warnings:
        raise ValueError("Strict publish check failed:\n  - " + "\n  - ".join(warnings))

    return g["version"], warnings


def build_zip(src_dir=PLUGIN_SRC, zip_path=ZIP_PATH, strict=False):
    version, warnings = validate_plugin(src_dir, strict=strict)
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    parent = os.path.dirname(src_dir)
    top_name = os.path.basename(src_dir)
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".pytest_cache"))
            for fn in sorted(filenames):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(dirpath, fn)
                arc = os.path.relpath(full, parent).replace("\\", "/")
                if not arc.startswith(top_name + "/"):
                    raise ValueError(f"Archive entry outside top-level folder '{top_name}/': {arc}")
                zf.write(full, arc)
                count += 1

    zip_size = os.path.getsize(zip_path)
    if zip_size > MAX_ZIP_BYTES:
        raise ValueError(f"ZIP exceeds QGIS 25 MB limit ({zip_size / (1024 * 1024):.2f} MB)")

    return version, count, zip_path, zip_size, warnings


def find_qgis_plugins_dirs():
    """Return existing QGIS user profile plugin directories on this platform."""
    candidates = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            for ver in ("QGIS4", "QGIS3"):
                p = os.path.join(appdata, "QGIS", ver, "profiles", "default", "python", "plugins")
                if os.path.isdir(os.path.dirname(p)):
                    candidates.append(p)
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/QGIS")
        for ver in ("QGIS4", "QGIS3"):
            p = os.path.join(base, ver, "profiles", "default", "python", "plugins")
            if os.path.isdir(os.path.dirname(p)):
                candidates.append(p)
    else:
        base = os.path.expanduser("~/.local/share/QGIS")
        for ver in ("QGIS4", "QGIS3"):
            p = os.path.join(base, ver, "profiles", "default", "python", "plugins")
            if os.path.isdir(os.path.dirname(p)):
                candidates.append(p)
    return candidates


def install_to_profile(src_dir, plugins_dir):
    os.makedirs(plugins_dir, exist_ok=True)
    dst = os.path.join(plugins_dir, os.path.basename(src_dir))
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(
        src_dir,
        dst,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache"),
    )
    return dst


def main():
    ap = argparse.ArgumentParser(description="Build and validate the Divide Polygon QGIS plugin ZIP.")
    ap.add_argument("--install", action="store_true", help="Copy plugin into detected QGIS profile(s).")
    ap.add_argument("--target", help="Explicit QGIS plugins directory to install into.")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="Fail if metadata.txt contains placeholder URLs or non-receivable emails.",
    )
    args = ap.parse_args()

    version, count, zip_path, zip_size, warnings = build_zip(strict=args.strict)
    print(f"Built {zip_path} (v{version}, {count} files, {zip_size / 1024:.1f} KB)")
    if warnings:
        print("\nPre-publish warnings (update before uploading to plugins.qgis.org):")
        for w in warnings:
            print(f"  [!] {w}")

    if args.target:
        dst = install_to_profile(PLUGIN_SRC, args.target)
        print(f"Installed to {dst}")
    elif args.install:
        dirs = find_qgis_plugins_dirs()
        if not dirs:
            print(f"No QGIS profile directories detected; install from {zip_path} via Plugin Manager.")
            return 1
        for d in dirs:
            dst = install_to_profile(PLUGIN_SRC, d)
            print(f"Installed to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
