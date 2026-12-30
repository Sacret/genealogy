#!/usr/bin/env python3
"""Архив для Releases: распознанные тексты и поиск, без сканов и вырезок.

    .venv/bin/python tools/text_release.py <файл.zip>

Берутся только файлы, которые уже лежат в git: код в корне и `surnamefind/`,
`documents.json`, а из томов — `meta.json`, `quality.json` и слои OCR, которые
читает `find.py --all`. Поиск из распакованного архива работает так же, как
из клона, и ничего не требует, кроме Python.
"""

import argparse
import pathlib
import subprocess
import sys
import zipfile

import _root
from find import EXTRA_LAYERS

# Современные издания: их текст охраняется авторским правом, а в генеалогии
# могут быть и живущие люди. Отдельно от репозитория их не раздаём.
MODERN = {
    "bv0000320", "bv0000321", "bv0000322", "bv0000323", "bv0000324",  # «Донской архив»
    "bx0001130",  # «Казаки станицы Луганской»
}
LAYERS = {"ocr", *EXTRA_LAYERS}
VOLUME_FILES = {"meta.json", "quality.json"}
ROOT_FILES = {"README.md", "LICENSE", "LICENSE-DATA", "documents.json"}
FOLDER = "don-ocr"


def wanted(path: str) -> bool:
    parts = path.split("/")
    if parts[0] == "vol":
        # vol/<префикс>/<сотня>/<id>/<файл или слой>/...
        return (len(parts) > 4 and parts[3] not in MODERN
                and (parts[4] in LAYERS or parts[4] in VOLUME_FILES))
    if parts[0] == "surnamefind":
        return True
    return len(parts) == 1 and (path in ROOT_FILES or path.endswith(".py"))


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=_root.ROOT, check=True,
                          capture_output=True, text=True).stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out", type=pathlib.Path)
    args = ap.parse_args()
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("есть незакоммиченные правки — архив разошёлся бы с репозиторием")

    files = sorted(p for p in git("ls-files", "-z").split("\0") if p and wanted(p))
    docs = {p.split("/")[3] for p in files if p.startswith("vol/")}
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in files:
            z.write(_root.ROOT / path, f"{FOLDER}/{path}")
    print(f"{args.out}: документов {len(docs)}, файлов {len(files)}, "
          f"{args.out.stat().st_size / 1e6:.0f} МБ; коммит {git('rev-parse', '--short', 'HEAD').strip()}")


if __name__ == "__main__":
    main()
