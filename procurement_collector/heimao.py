"""Read the public 黑猫 electronic procurement search and notice pages."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from http.client import HTTPException
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

SOURCE = "黑猫电子招采"
QUERY = "景德镇"
HOST = "www.hmjtztb.com"
SEARCH_URL = f"https://{HOST}/search.jspx?{urlencode({'q': QUERY})}"

FetchHtml = Callable[[str], str]
PUBLICATION_DATE = re.compile(r"发布时间\s*[：:]\s*(\d{4}-\d{2}-\d{2})")
PROJECT_LABEL = r"(?:(?:[一二三四五六七八九十]+|\d+)[、.．]\s*)?(?:采购)?项目名称"
PROJECT_NAME = re.compile(rf"{PROJECT_LABEL}\s*[：:]\s*(.+)")
PROJECT_CELL = re.compile(rf"{PROJECT_LABEL}\s*[：:]?")


class SiteError(Exception):
    """The source did not return the expected notice or search page."""


@dataclass(frozen=True)
class Notice:
    title: str
    published: date
    category: str
    link: str


def fetch_html(url: str) -> str:
    request = Request(url, headers={"User-Agent": "ProcurementNoticeCollector/0.1"})
    with urlopen(request, timeout=15) as response:
        body: bytes = response.read()
        return body.decode(response.headers.get_content_charset() or "utf-8")


def _site_link(page_url: str, href: str) -> str:
    parts = urlsplit(urljoin(page_url, href.strip()))
    if parts.scheme != "https" or parts.netloc.lower() not in (HOST, f"{HOST}:443"):
        raise SiteError(f"站点链接地址异常：{href}")
    return urlunsplit(("https", HOST, parts.path, parts.query, ""))


def _load(fetch: FetchHtml, url: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(fetch(url), "html.parser")
    except (OSError, HTTPException, UnicodeError) as error:
        raise SiteError(f"无法读取 {url}（{error}）") from error


def _parse_notice(row: Tag, page_url: str) -> Notice:
    title_link = row.select_one(":scope > a[href]")
    date_match = PUBLICATION_DATE.search(row.get_text(" ", strip=True))
    category = row.find(string=re.compile(r"^\s*所属栏目\s*[：:]"))
    category_link = category.parent.find("a") if category and category.parent else None
    if title_link is None or date_match is None or category_link is None:
        raise SiteError("检索结果缺少公告标题、发布时间或所属栏目")
    try:
        published = date.fromisoformat(date_match[1])
    except ValueError as error:
        raise SiteError(f"检索结果的发布时间无效：{date_match[1]}") from error
    return Notice(
        title_link.get_text(" ", strip=True),
        published,
        category_link.get_text(" ", strip=True),
        _site_link(page_url, str(title_link["href"])),
    )


def read_project_names(fetch: FetchHtml, url: str) -> tuple[str, ...]:
    content = _load(fetch, url).select_one(".Content")
    if content is None:
        raise SiteError(f"未找到黑猫公告详情：{url}")
    table_names = []
    for cell in content.select("td, th"):
        if PROJECT_CELL.fullmatch(cell.get_text().strip()):
            value_cell = cell.find_next_sibling(["td", "th"])
            if value_cell and (name := value_cell.get_text().strip()):
                table_names.append(name)

    # Preserve inline markup in names while keeping adjacent fields on separate lines.
    for node in content.find_all(string=True):
        if type(node) is NavigableString:
            node.replace_with(re.sub(r"\s+", " ", str(node)))
    for block in content.select("div, p, li, td, th"):
        block.insert_before("\n")
        block.insert_after("\n")
    for line_break in content.find_all("br"):
        line_break.replace_with("\n")
    names = [
        match[1].strip()
        for line in content.get_text().splitlines()
        if (match := PROJECT_NAME.fullmatch(line.strip()))
    ]
    return tuple(dict.fromkeys(names + table_names))


def read_notices(
    fetch: FetchHtml, max_pages: int, report: Callable[[str], None]
) -> Iterator[Notice | SiteError]:
    url = SEARCH_URL
    visited = set()
    for page_number in range(1, max_pages + 1):
        report(f"{SOURCE} · {QUERY} · 第 {page_number} 页（最多 {max_pages} 页）")
        visited.add(url)
        page = _load(fetch, url)
        listings = page.select_one(".res_list .List2 > ul")
        if listings is None:
            raise SiteError("未找到黑猫检索结果列表")
        for row in listings.find_all("li", recursive=False):
            try:
                notice = _parse_notice(row, url)
            except SiteError as error:
                yield error
            else:
                yield notice

        if page_number == max_pages:
            break
        pagination = page.select_one(".res_list .fenye")
        if pagination is None:
            raise SiteError("未找到黑猫检索结果分页")
        next_link = pagination.find("a", string=re.compile(r"^\s*下一页\s*$"), href=True)
        if next_link is None:
            break
        url = _site_link(url, str(next_link["href"]))
        parts = urlsplit(url)
        if (
            url in visited
            or not re.fullmatch(r"/search(?:_\d+)?\.jspx", parts.path)
            or parse_qs(parts.query) != {"q": [QUERY]}
        ):
            raise SiteError(f"黑猫检索结果的下一页链接无效：{url}")
