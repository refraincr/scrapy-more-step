"""Stage Chrome, the Sunshine extension and the UI Automation reader for the desktop app."""

from argparse import ArgumentParser
from pathlib import Path
from shutil import copytree

from procurement_collector.sunshine_browser import EXTENSION_DIRECTORY
from procurement_collector.sunshine_uia import COMPONENT, build_reader


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("chrome_directory", type=Path, help="Chrome for Testing directory containing chrome.exe")
    parser.add_argument("package_directory", type=Path, help="Windows desktop package directory")
    args = parser.parse_args()
    chrome: Path = args.chrome_directory.resolve()
    package: Path = args.package_directory.resolve()
    if not (chrome / "chrome.exe").is_file():
        parser.error(f"找不到 Chrome for Testing（{chrome / 'chrome.exe'}）")
    if package.is_relative_to(chrome):
        parser.error("Windows 交付目录必须位于 Chrome for Testing 目录之外。")
    if any((package / name).exists() for name in ("browser", COMPONENT, EXTENSION_DIRECTORY.name)):
        parser.error("交付目录已包含浏览器、扩展或读取组件，请使用新的目录。")
    package.mkdir(parents=True, exist_ok=True)
    build_reader(package / COMPONENT)
    copytree(chrome, package / "browser")
    copytree(EXTENSION_DIRECTORY, package / EXTENSION_DIRECTORY.name)


if __name__ == "__main__":
    main()
