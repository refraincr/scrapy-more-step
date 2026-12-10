"""Build a portable Windows desktop package from the current checkout."""

import subprocess
import sys
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from procurement_collector.keywords import DEFAULT_KEYWORD_FILE


PROJECT = Path(__file__).resolve().parents[1]
APP_NAME = "ProcurementCollector"
SUNSHINE_MANIFEST = Path("sunshine_extension") / "manifest.json"


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("chrome_directory", type=Path, help="Chrome for Testing directory containing chrome.exe")
    parser.add_argument("package_directory", type=Path, help="new directory for the finished Windows package")
    args = parser.parse_args()
    chrome: Path = args.chrome_directory.resolve()
    package: Path = args.package_directory.resolve()
    if sys.platform != "win32":
        parser.error("请在 Windows 上构建交付包。")
    if not (chrome / "chrome.exe").is_file():
        parser.error(f"找不到 Chrome for Testing（{chrome / 'chrome.exe'}）。")
    if package.exists() or package.is_relative_to(chrome):
        parser.error("请指定尚不存在且位于 Chrome for Testing 目录之外的交付目录。")
    if not (PROJECT / "procurement_collector" / SUNSHINE_MANIFEST).is_file():
        parser.error("缺少景德镇阳光采购平台扩展，请先纳入 #10 工单的 Chrome 扩展版本。")

    package.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="collector-build-", dir=package.parent) as directory:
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
        staged.rename(package)
    print(f"Windows 交付入口：{package / (APP_NAME + '.exe')}")


if __name__ == "__main__":
    main()
