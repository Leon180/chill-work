"""抓一手來源，解析成 Item。網路 I/O 只經 `http_get`，測試注入假的。

每種 kind 一個 parser；parser 只解析、不判斷「有沒有變」（那是 state.py 的事）。
解析不了就丟 FetchError——呼叫端負責 fail-closed，這裡不吞錯。
"""
from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Callable, Optional

HttpGet = Callable[[str], str]


class FetchError(Exception):
    """抓取或解析失敗。訊息要含原始錯誤全文，會原樣進報告。"""


@dataclass(frozen=True)
class Item:
    source: str
    item_id: str
    title: str
    url: str
    published: Optional[str]  # ISO 8601（UTC）或 None
    text: str
    hydrated: bool = True  # html_links 的條目先只有連結，要另抓全文

    @property
    def key(self) -> str:
        return f"{self.source}::{self.item_id}"


def make_http_get(user_agent: str, timeout: float) -> HttpGet:
    def http_get(url: str) -> str:
        request = urllib.request.Request(url, headers={"User-Agent": user_agent})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            raise FetchError(f"HTTP {error.code} {error.reason} <- {url}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise FetchError(f"{type(error).__name__}: {error} <- {url}") from error
    return http_get


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth == 0 and data.strip():
            self.parts.append(data.strip())


def html_to_text(raw_html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(raw_html)
    return normalize_space(" ".join(extractor.parts))


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _to_iso(value: str, fmt: Optional[str] = None) -> Optional[str]:
    try:
        if fmt:
            parsed = datetime.strptime(value.strip(), fmt).replace(tzinfo=timezone.utc)
        else:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def parse_github_releases(src: dict, body: str) -> list[Item]:
    try:
        releases = json.loads(body)
    except json.JSONDecodeError as error:
        raise FetchError(f"releases JSON 解析失敗：{error}") from error
    if not isinstance(releases, list):
        raise FetchError(f"releases 回應不是陣列：{body[:300]}")
    return [
        Item(source=src["id"], item_id=str(rel["tag_name"]),
             title=str(rel.get("name") or rel["tag_name"]), url=str(rel["html_url"]),
             published=_to_iso(rel.get("published_at") or ""), text=str(rel.get("body") or ""))
        for rel in releases
        if isinstance(rel, dict) and rel.get("tag_name") and not rel.get("draft")
    ]


def _split_sections(body: str, heading: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, list[str]]] = []
    for line in body.splitlines():
        if line.startswith(heading):
            sections.append((line[len(heading):].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(title, "\n".join(lines).strip()) for title, lines in sections]


def parse_markdown_sections(src: dict, body: str) -> list[Item]:
    link = src.get("link") or re.sub(r"\.md$", "", src["url"])
    items = []
    for title, text in _split_sections(body, src["heading"]):
        published = _to_iso(title, "%B %d, %Y") if src.get("dated") else None
        items.append(Item(source=src["id"], item_id=title, title=title, url=link,
                          published=published, text=text))
    return items


_LLMS_LINE = re.compile(r"^\s*-\s*\[(?P<title>[^\]]+)\]\((?P<url>[^)]+)\)\s*(?:-\s*(?P<desc>.*))?$")


def parse_llms_index(src: dict, body: str) -> list[Item]:
    items = []
    for line in body.splitlines():
        match = _LLMS_LINE.match(line)
        if match:
            items.append(Item(source=src["id"], item_id=match["url"], title=match["title"],
                              url=match["url"], published=None, text=line.strip()))
    return items


def parse_html_links(src: dict, body: str) -> list[Item]:
    seen: dict[str, None] = {}
    for path in re.findall(src["link_pattern"], body):
        seen.setdefault(path, None)
    return [Item(source=src["id"], item_id=path, title=path.rsplit("/", 1)[-1],
                 url=src["base"] + path, published=None, text=path, hydrated=False)
            for path in seen]


_ATOM = {"a": "http://www.w3.org/2005/Atom"}


def parse_arxiv(src: dict, body: str) -> list[Item]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as error:
        raise FetchError(f"arXiv Atom 解析失敗：{error}") from error
    items = []
    for entry in root.findall("a:entry", _ATOM):
        raw_id = (entry.findtext("a:id", "", _ATOM) or "").strip()
        match = re.search(r"abs/([^v\s]+)(v\d+)?$", raw_id)
        if not match:
            continue
        title = normalize_space(entry.findtext("a:title", "", _ATOM))
        summary = normalize_space(entry.findtext("a:summary", "", _ATOM))
        items.append(Item(source=src["id"], item_id=match.group(1), title=title,
                          url=f"https://arxiv.org/abs/{match.group(1)}",
                          published=_to_iso(entry.findtext("a:published", "", _ATOM)),
                          text=f"{title}\n\n{summary}"))
    return items


def source_url(src: dict) -> str:
    kind = src["kind"]
    if kind == "github_releases":
        return f"https://api.github.com/repos/{src['repo']}/releases?per_page=30"
    if kind == "arxiv":
        query = urllib.parse.quote(src["query"])
        return ("https://export.arxiv.org/api/query?search_query=" + query
                + f"&sortBy=submittedDate&sortOrder=descending&max_results={int(src.get('max_results', 25))}")
    return src["url"]


PARSERS = {
    "github_releases": parse_github_releases,
    "markdown_sections": parse_markdown_sections,
    "llms_index": parse_llms_index,
    "html_links": parse_html_links,
    "arxiv": parse_arxiv,
}


def fetch_source(src: dict, http_get: HttpGet) -> list[Item]:
    parser = PARSERS.get(src.get("kind"))
    if parser is None:
        raise FetchError(f"未知的來源 kind：{src.get('kind')!r}（{src.get('id')}）")
    try:
        return parser(src, http_get(source_url(src)))
    except (KeyError, TypeError) as error:
        raise FetchError(f"{src.get('id')} 解析時欄位缺漏：{type(error).__name__}: {error}") from error


def hydrate(item: Item, http_get: HttpGet) -> Item:
    """html_links 的新條目：抓文章頁取全文與日期。失敗就丟 FetchError。"""
    if item.hydrated:
        return item
    raw = http_get(item.url)
    titles = re.findall(r"<title>(.*?)</title>", raw, flags=re.S)
    dates = re.findall(r'"datePublished"\s*:\s*"([^"]+)"', raw)
    text = html_to_text(raw)
    if not text:
        raise FetchError(f"文章頁抽不出文字：{item.url}")
    return replace(item, title=normalize_space(titles[0]) if titles else item.title,
                   published=_to_iso(dates[0]) if dates else None, text=text, hydrated=True)


def fetch_full_text(item: Item, kind: str, http_get: HttpGet) -> tuple[str, bool]:
    """深入分析用的全文。arXiv 抓 HTML 全文；其他來源條目本身就是全文。

    回傳 (text, original_read)。arXiv 全文抓不到時退回摘要並標 original_read=False。
    """
    if kind != "arxiv":
        return item.text, item.hydrated
    try:
        return html_to_text(http_get(f"https://arxiv.org/html/{item.item_id}")), True
    except FetchError:
        return item.text, False
