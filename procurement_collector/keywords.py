"""Load the bundled keywords and persist edits for the Windows user."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

DEFAULT_KEYWORD_FILE = Path(__file__).resolve().parent.parent / "关键字.md"


@dataclass(frozen=True)
class KeywordSettings:
    included: tuple[str, ...]
    excluded_phrases: tuple[str, ...] = ()


def trim_keywords(words: Iterable[str]) -> tuple[str, ...]:
    return tuple(word for value in words if (word := value.strip()))


def default_keywords() -> tuple[str, ...]:
    text = DEFAULT_KEYWORD_FILE.read_text(encoding="utf-8-sig")
    return trim_keywords(text.split("、"))


def load_keywords(path: Path) -> tuple[str, ...]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return default_keywords()
    return trim_keywords(text.splitlines())


def save_keywords(path: Path, text: str) -> None:
    _replace_text(path, text)


def load_keyword_settings(path: Path) -> KeywordSettings:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return KeywordSettings(load_keywords(path.with_suffix(".txt")))

    saved = json.loads(text)
    if not isinstance(saved, dict):
        raise ValueError("关键词设置格式无效")

    return KeywordSettings(_load_terms(saved.get("included")), _load_terms(saved.get("excluded_phrases")))


def _load_terms(words: object) -> tuple[str, ...]:
    if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
        raise ValueError("关键词设置格式无效")
    return trim_keywords(words)


def save_keyword_settings(path: Path, settings: KeywordSettings) -> None:
    saved = {"included": settings.included, "excluded_phrases": settings.excluded_phrases}
    _replace_text(path, json.dumps(saved, ensure_ascii=False, indent=2) + "\n")


def _replace_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        draft = Path(directory) / path.name
        draft.write_text(text, encoding="utf-8")
        draft.replace(path)
