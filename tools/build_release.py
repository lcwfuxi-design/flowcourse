"""Build a release ZIP from this Git checkout, excluding local runtime data."""

from io import BytesIO
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_NAMES = {"config.ini", "cookies.txt", "totals.json", "answers.json", "cache.json"}
RUNTIME_SUFFIXES = {".bak", ".log", ".out", ".pid", ".pyc"}


def release_sources():
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--cached"], cwd=ROOT)
    for name in sorted(set(tracked.decode("utf-8").split("\0")) - {""}):
        rel = PurePosixPath(name)
        source = ROOT.joinpath(*rel.parts)
        if (
            rel.is_absolute()
            or ".." in rel.parts
            or any(part.lower() in {".git", ".venv", "__pycache__"} for part in rel.parts)
            or rel.name.lower() in RUNTIME_NAMES
            or rel.name.lower().startswith((".env", "acc-product-config"))
            or rel.suffix.lower() in RUNTIME_SUFFIXES
        ):
            raise ValueError(f"Git 列表里有运行文件：{name}")
        if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(ROOT):
            raise ValueError(f"发布源文件无效：{name}")
        yield source, rel.as_posix()


def main():
    if len(sys.argv) != 2:
        raise SystemExit("用法：python tools/build_release.py <输出目录>")
    version = (ROOT / "VERSION").read_text(encoding="utf-8").splitlines()[0].strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("VERSION 首行需要是三段数字版本号")
    output = Path(sys.argv[1]) / f"flowcourse-v{version}.zip"
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for source, name in release_sources():
            archive.write(source, name)
    with ZipFile(buffer) as archive:
        if archive.testzip() is not None:
            raise ValueError("ZIP 完整性校验失败")
    with output.open("xb") as target:
        target.write(buffer.getbuffer())
    print(output)


if __name__ == "__main__":
    main()
