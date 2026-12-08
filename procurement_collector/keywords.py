"""Load the bundled keywords and persist edits for the Windows user."""

from pathlib import Path
from tempfile import TemporaryDirectory

DEFAULT_KEYWORD_FILE = Path(__file__).resolve().parent.parent / "关键字.md"


def default_keywords() -> tuple[str, ...]:
    text = DEFAULT_KEYWORD_FILE.read_text(encoding="utf-8-sig")
    return tuple(word.strip() for word in text.split("、") if word.strip())


def load_keywords(path: Path) -> tuple[str, ...]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return default_keywords()
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def save_keywords(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        draft = Path(directory) / path.name
        draft.write_text(text, encoding="utf-8")
        draft.replace(path)
