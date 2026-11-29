#!/usr/bin/env python3
"""Verify the transferred catalog before a Pages artifact is modified.

Exits non-zero on a mismatch and does not write the catalog.
"""
import hashlib
import json
import os
import sys


def main():
    catalog_path = os.environ.get("CATALOG_PATH", "site/data/catalog.json")
    release_path = os.environ.get("RELEASE_PATH", "site/data/release.json")
    raw = open(catalog_path, "rb").read()
    digest = hashlib.sha256(raw).hexdigest()
    expected = os.environ.get("CATALOG_SHA") or ""
    if digest != expected:
        sys.exit("catalog sha does not match; not deploying")
    release = json.load(open(release_path, encoding="utf-8"))
    if release.get("release_id") != os.environ.get("RELEASE_ID"):
        sys.exit("release id does not match this catalog")
    if release.get("catalog_sha") != digest:
        sys.exit("release.json catalog sha does not match the file")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
