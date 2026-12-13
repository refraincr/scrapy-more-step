"""Build a portable Windows desktop package from the current checkout."""

import subprocess
import sys
from argparse import ArgumentParser
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from procurement_collector.keywords import DEFAULT_KEYWORD_FILE


PROJECT = Path(__file__).resolve().parents[1]
APP_NAME = "ProcurementCollector"
SUNSHINE_MANIFEST = Path("sunshine_extension") / "manifest.json"


def clean_source_revision(build_directory: Path | None = None) -> str:
    status_command = ["git", "status", "--porcelain=v1", "--untracked-files=normal"]
    if build_directory is not None and build_directory.is_relative_to(PROJECT):
        relative_build_directory = build_directory.relative_to(PROJECT).as_posix()
        status_command.extend(["--", f":(top,exclude,literal){relative_build_directory}"])
    status = subprocess.check_output(status_command, cwd=PROJECT)
    if status:
        raise ValueError("请从干净的 Git 工作树构建验收包。")
    return subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=PROJECT, text=True,
    ).strip()


def publish_default_package(staged: Path, parent: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{APP_NAME}-Windows-x64-{timestamp}"
    sequence = 1
    while True:
        destination = parent / (name if sequence == 1 else f"{name}-{sequence}")
        sequence += 1
        if destination.with_suffix(".zip").exists():
            continue
        try:
            return staged.rename(destination)
        except FileExistsError:
            continue


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acceptance", action="store_true",
        help="require a clean Git worktree and record the source commit in the package",
    )
    parser.add_argument("chrome_directory", type=Path, help="Chrome for Testing directory containing chrome.exe")
    parser.add_argument(
        "package_directory", nargs="?", type=Path,
        help="new directory for the finished Windows package (default: timestamped directory under project release/)",
    )
    args = parser.parse_args()
    chrome: Path = args.chrome_directory.resolve()
    package: Path | None = args.package_directory.resolve() if args.package_directory is not None else None
    output_parent = package.parent if package is not None else (PROJECT / "release").resolve()
    if sys.platform != "win32":
        parser.error("请在 Windows 上构建交付包。")
    if not (chrome / "chrome.exe").is_file():
        parser.error(f"找不到 Chrome for Testing（{chrome / 'chrome.exe'}）。")
    if output_parent.is_relative_to(chrome) or (package is not None and package.exists()):
        parser.error("请指定尚不存在且位于 Chrome for Testing 目录之外的交付目录。")
    if not (PROJECT / "procurement_collector" / SUNSHINE_MANIFEST).is_file():
        parser.error("缺少景德镇阳光采购平台扩展，请先纳入 #10 工单的 Chrome 扩展版本。")

    source_revision = None
    if args.acceptance:
        try:
            source_revision = clean_source_revision()
        except (OSError, subprocess.CalledProcessError, ValueError) as error:
            parser.error(str(error))

    output_parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="collector-build-", dir=output_parent) as directory:
        work = Path(directory)
        subprocess.run(
            [
                sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
                "--name", APP_NAME, "--paths", str(PROJECT),
                "--add-data", f"{DEFAULT_KEYWORD_FILE}:.",
                "--distpath", str(work), "--workpath", str(work / "work"), "--specpath", str(work),
                str(PROJECT / "scripts/windows_entry.py"),
            ],
            cwd=PROJECT, check=True,
        )
        staged = work / APP_NAME
        subprocess.run(
            [sys.executable, "-m", "scripts.stage_sunshine", str(chrome), str(staged)],
            cwd=PROJECT, check=True,
        )
        if not (staged / SUNSHINE_MANIFEST).is_file():
            parser.error("暂存目录缺少景德镇阳光采购平台扩展，请核对 #10 工单的暂存脚本版本。")
        if source_revision is not None:
            try:
                if clean_source_revision(work) != source_revision:
                    raise ValueError("构建期间 Git 提交发生变化，请重新构建验收包。")
            except (OSError, subprocess.CalledProcessError, ValueError) as error:
                parser.error(str(error))
            (staged / "source-revision.txt").write_text(f"{source_revision}\n", encoding="ascii")
        if package is None:
            package = publish_default_package(staged, output_parent)
        else:
            staged.rename(package)
    print(f"Windows 交付入口：{package / (APP_NAME + '.exe')}")


if __name__ == "__main__":
    main()
