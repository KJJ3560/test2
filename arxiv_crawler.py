"""arXiv 최근 논문 크롤러.

1. 카테고리 목록 페이지(/list/<카테고리>/recent)에서 arXiv ID를 수집하고
2. arXiv 공식 API로 논문 상세 정보(제목·저자·초록·날짜·분야 등)를 크롤링해
3. DataFrame으로 바꿔 CSV로 저장한다. (메인 함수: crawl_papers)

목록 페이지 대신 arXiv API 검색(키워드·카테고리·제출일 범위)으로도 모을 수 있다 (search_papers).
일시적 오류(429·5xx)는 지수 백오프로 다시 시도하고, API 응답에서 빠진 논문은 한 번 더 조회한다.

목록 페이지는 robots.txt의 Crawl-delay(15초), API는 이용 규칙(3초)에 맞춰 요청 사이에 기다린다.

결과는 기본으로 paper.csv에 저장한다. 파일이 이미 있으면 저장된 arxiv_id는 건너뛰고
새 논문만 크롤링해 기존 데이터에 추가한다 (중복 방지). --overwrite면 전부 새로 받는다.

사용 예:
    python arxiv_crawler.py                                   # cs.AI 최근 논문 → paper.csv (새 논문만 추가)
    python arxiv_crawler.py --overwrite                       # paper.csv를 전부 새로 크롤링
    python arxiv_crawler.py -c cs.CL -n 100 -o cl.csv         # cs.CL 최근 논문 100편
    python arxiv_crawler.py -c https://arxiv.org/list/cs.LG/recent -o lg.csv
    python arxiv_crawler.py -c cs.AI,cs.CL,cs.LG              # 여러 카테고리를 한 번에 (중복은 한 번만)
    python arxiv_crawler.py -q "LLM agent, tool use" -c cs.AI --from 2026-12-01 -n 300   # 키워드·기간 검색
    python arxiv_crawler.py -q "ti:transformer AND au:vaswani" --sort relevance        # API 검색식 그대로
    python arxiv_crawler.py --ids 2612.17333,2612.17306       # ID를 직접 지정
    python arxiv_crawler.py --ids-file ids.txt                # ID 파일 (한 줄에 하나)
    python arxiv_crawler.py --info 2301.00001                 # 논문 한 편의 모든 정보를 딕셔너리로 출력
"""

import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://arxiv.org"
CRAWL_DELAY = 15  # arXiv robots.txt의 Crawl-delay (초)
PAGE_SIZES = (25, 50, 2000)  # 목록 페이지가 받아주는 show 값 (그 외 값은 400 오류)
USER_AGENT = "Educational Crawler (contact: mongol16@naver.com)"
HEADERS = {"User-Agent": USER_AGENT}


MAX_BACKOFF = 120  # 재시도 대기의 상한 (초)


class Fetcher:
    """요청 간격(Crawl-delay)을 지키며 페이지를 가져온다.

    429(요청 과다)·5xx·연결 오류는 점점 길게 기다리며(지수 백오프) 다시 시도하고,
    서버가 Retry-After 헤더를 주면 그 시간만큼 기다린다. 그 밖의 4xx는 바로 포기한다.
    """

    def __init__(self, delay: float = CRAWL_DELAY):
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self._last_request = 0.0
        self._sleep = time.sleep  # 테스트에서 바꿔 끼울 수 있게

    def _backoff(self, attempt: int, resp: requests.Response | None) -> float:
        """attempt번째 실패 뒤 기다릴 시간. Retry-After(초)가 있으면 그것을 따른다."""
        retry_after = resp.headers.get("Retry-After", "") if resp is not None else ""
        if retry_after.strip().isdigit():
            return min(float(retry_after), MAX_BACKOFF)
        return min(max(self.delay, 5) * 2 ** (attempt - 1), MAX_BACKOFF)

    def get(self, url: str, params: dict | None = None, retries: int = 4) -> str:
        for attempt in range(1, retries + 1):
            wait = self.delay - (time.monotonic() - self._last_request)
            if wait > 0:
                self._sleep(wait)
            self._last_request = time.monotonic()
            try:
                resp = self.session.get(url, params=params, timeout=30)
                resp.raise_for_status()
                return resp.text
            except requests.RequestException as e:
                print(f"  요청 실패 ({attempt}/{retries}): {e}", file=sys.stderr)
                status = getattr(e.response, "status_code", None)
                client_error = status is not None and 400 <= status < 500 and status != 429
                if attempt == retries or client_error:  # 4xx는 다시 시도해도 같은 결과
                    raise
                pause = self._backoff(attempt, e.response)
                print(f"  {pause:.0f}초 기다린 뒤 다시 시도합니다.", file=sys.stderr)
                self._sleep(pause)
        raise RuntimeError("unreachable")


def clean(text: str) -> str:
    """연속 공백·줄바꿈을 한 칸으로 정리한다."""
    return re.sub(r"\s+", " ", text).strip()


def field(dd, css_class: str) -> str:
    """dd 안의 'Title:', 'Comments:' 같은 항목에서 라벨을 뺀 값을 돌려준다."""
    div = dd.find("div", class_=css_class)
    if div is None:
        return ""
    descriptor = div.find("span", class_="descriptor")
    if descriptor:
        descriptor.extract()
    return clean(div.get_text(" ")).replace(" ;", ";")


def parse_list_page(html: str) -> tuple[list[dict], int]:
    """목록 페이지를 파싱해 (논문 목록, 전체 논문 수)를 돌려준다."""
    soup = BeautifulSoup(html, "lxml")

    total = 0
    paging = soup.find("div", class_="paging")
    if paging:
        m = re.search(r"Total of (\d+) entries", paging.get_text())
        if m:
            total = int(m.group(1))

    papers = []
    for dl in soup.select("dl#articles"):
        # 날짜 제목 예: "Mon, 7 Dec 2026 (showing first 25 of 219 entries )"
        h3 = dl.find("h3")
        list_date = clean(h3.get_text().split("(")[0]) if h3 else ""

        for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
            abs_link = dt.find("a", title="Abstract")
            if abs_link is None:
                continue
            arxiv_id = abs_link.get("id") or abs_link["href"].rsplit("/", 1)[-1]

            authors_div = dd.find("div", class_="list-authors")
            authors = [clean(a.get_text()) for a in authors_div.find_all("a")] if authors_div else []

            primary = dd.find("span", class_="primary-subject")

            papers.append({
                "arxiv_id": arxiv_id,
                "title": field(dd, "list-title"),
                "authors": ", ".join(authors),
                "primary_subject": clean(primary.get_text()) if primary else "",
                "subjects": field(dd, "list-subjects"),
                "comments": field(dd, "list-comments"),
                "journal_ref": field(dd, "list-journal-ref"),
                "list_date": list_date,
                "abs_url": f"{BASE_URL}/abs/{arxiv_id}",
                "pdf_url": f"{BASE_URL}/pdf/{arxiv_id}",
            })
    return papers, total


# 태그 텍스트의 "arXiv:2301.00001" 형태. 새 형식(YYMM.NNNNN)과 옛 형식(cs/0601001)을 모두 잡고,
# 버전 접미사(v2 등)는 ID에 넣지 않는다.
ARXIV_TEXT_RE = re.compile(r"arXiv:\s*(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?")


def parse_list_ids(html: str) -> tuple[list[str], int]:
    """목록 페이지에서 arXiv ID만 뽑아 (ID 목록, 전체 논문 수)를 돌려준다.

    각 논문 항목(<dt>) 안 태그 텍스트에서 "arXiv:2301.00001" 형태를 찾는다.
    <dd>의 코멘트 등에 언급된 다른 논문 ID는 섞이지 않도록 <dt>만 본다.
    """
    soup = BeautifulSoup(html, "lxml")

    total = 0
    paging = soup.find("div", class_="paging")
    if paging:
        m = re.search(r"Total of (\d+) entries", paging.get_text())
        if m:
            total = int(m.group(1))

    ids = []
    for dt in soup.select("dl#articles dt"):
        m = ARXIV_TEXT_RE.search(dt.get_text(" "))
        if m:
            ids.append(m.group(1))
    return ids, total


def collect_arxiv_ids(category: str, limit: int | None = None, fetcher: Fetcher | None = None,
                      listing: str = "recent") -> list[str]:
    """카테고리 목록 페이지(/list/<category>/<listing>)에서 arXiv ID를 수집한다.

    category: 'cs.AI' 같은 카테고리 이름, 또는 목록 페이지 URL 그대로
              (예: 'https://arxiv.org/list/cs.AI/recent'. 이때 listing은 무시)
    limit:    최대 개수. None이면 목록 전체
    listing:  'recent'(최근 5일), 'new'(오늘 신규) 또는 '2026-12' 같은 연-월
    중복은 빼고 목록에 나온 순서를 유지한다.
    """
    fetcher = fetcher or Fetcher()
    if category.startswith(("http://", "https://")):
        url = category.split("?", 1)[0].split("#", 1)[0].rstrip("/")  # skip·show는 함수가 직접 붙인다
        if "/list/" not in url:
            raise ValueError(f"arXiv 목록 페이지 URL이 아닙니다: {category}")
    else:
        url = f"{BASE_URL}/list/{category}/{listing}"
    want = limit if limit is not None else PAGE_SIZES[-1]
    page_size = next((s for s in PAGE_SIZES if s >= want), PAGE_SIZES[-1])

    ids: list[str] = []
    seen: set[str] = set()
    skip = 0
    while limit is None or len(ids) < limit:
        html = fetcher.get(url, params={"skip": skip, "show": page_size})
        page, total = parse_list_ids(html)
        if not page:
            break
        for arxiv_id in page:
            if arxiv_id not in seen:
                seen.add(arxiv_id)
                ids.append(arxiv_id)
        skip += len(page)
        if not total or skip >= total:
            break

    return ids[:limit] if limit is not None else ids


def split_sources(source: str) -> list[str]:
    """'cs.AI, cs.CL cs.LG' → ['cs.AI', 'cs.CL', 'cs.LG']. 쉼표·공백으로 구분하고 중복은 뺀다."""
    return list(dict.fromkeys(s for s in re.split(r"[\s,]+", source.strip()) if s))


def collect_from_sources(source: str, limit: int | None = None, fetcher: Fetcher | None = None,
                         listing: str = "recent") -> list[str]:
    """여러 카테고리(또는 목록 URL)에서 ID를 모아 중복 없이 합친다.

    source: 'cs.AI' 하나 또는 'cs.AI,cs.CL'처럼 여러 개. limit은 카테고리마다 적용한다.
    교차 등록(cross-list)된 논문은 여러 목록에 나오지만 한 번만 들어간다.
    Fetcher를 함께 써서 카테고리가 바뀌어도 요청 간격(15초)을 지킨다.
    """
    sources = split_sources(source)
    if not sources:
        raise ValueError("카테고리 또는 목록 URL을 입력하세요.")
    fetcher = fetcher or Fetcher()
    ids: list[str] = []
    for src in sources:
        found = collect_arxiv_ids(src, limit=limit, fetcher=fetcher, listing=listing)
        if not found:
            print(f"  {src}: 논문을 찾지 못했습니다. 카테고리 이름을 확인하세요.", file=sys.stderr)
        elif len(sources) > 1:
            print(f"  {src}: {len(found):,}개")
        ids.extend(found)
    return list(dict.fromkeys(ids))


API_URL = "https://export.arxiv.org/api/query"
API_DELAY = 3       # arXiv API 이용 규칙: 요청 사이 3초
API_BATCH = 100     # 한 번에 조회할 ID 수
RETRY_BATCH = 20    # 빠진 ID를 다시 조회할 때의 묶음 크기
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom",
           "opensearch": "http://a9.com/-/spec/opensearch/1.1/"}
ENTRY_ID_RE = re.compile(r"/abs/(.+?)(v\d+)?$")


def parse_api_entries(xml_text: str) -> dict[str, dict]:
    """arXiv API의 Atom XML을 파싱해 {arXiv ID: 상세 정보}를 돌려준다."""
    root = ET.fromstring(xml_text)

    def text(el, path: str) -> str:
        found = el.find(path, ATOM_NS)
        return clean(found.text) if found is not None and found.text else ""

    papers = {}
    for entry in root.findall("atom:entry", ATOM_NS):
        m = ENTRY_ID_RE.search(text(entry, "atom:id"))
        if m is None:  # 잘못된 ID면 API가 오류 항목(…/api/errors#…)을 돌려준다
            continue
        arxiv_id, version = m.group(1), (m.group(2) or "").lstrip("v")

        primary = entry.find("arxiv:primary_category", ATOM_NS)
        pdf_link = entry.find("atom:link[@title='pdf']", ATOM_NS)
        papers[arxiv_id] = {
            "arxiv_id": arxiv_id,
            "version": version,
            "title": text(entry, "atom:title"),
            "authors": ", ".join(clean(n.text or "") for n in entry.findall("atom:author/atom:name", ATOM_NS)),
            "abstract": text(entry, "atom:summary"),
            "published": text(entry, "atom:published")[:10],  # 최초 제출일 (YYYY-MM-DD)
            "updated": text(entry, "atom:updated")[:10],      # 최신 버전 날짜
            "primary_category": primary.get("term", "") if primary is not None else "",
            "categories": ", ".join(c.get("term", "") for c in entry.findall("atom:category", ATOM_NS)),
            "comments": text(entry, "arxiv:comment"),
            "journal_ref": text(entry, "arxiv:journal_ref"),
            "doi": text(entry, "arxiv:doi"),
            "abs_url": f"{BASE_URL}/abs/{arxiv_id}",
            "pdf_url": pdf_link.get("href") if pdf_link is not None else f"{BASE_URL}/pdf/{arxiv_id}",
        }
    return papers


def fetch_paper_details(arxiv_ids: list[str], fetcher: Fetcher | None = None,
                        batch_size: int = API_BATCH,
                        on_progress: Callable[[int, int, str], None] | None = None,
                        retry_missing: bool = True) -> list[dict]:
    """arXiv ID 목록으로 논문 상세 정보(제목, 저자, 초록, 날짜, 분류 등)를 가져온다.

    arXiv 공식 API로 batch_size개씩 묶어 조회하므로 상세 페이지를 하나씩 여는 것보다 훨씬 빠르다.
    입력한 ID 순서대로 돌려주며, 찾지 못한 ID는 결과에서 빠진다.
    retry_missing: 결과에 없는 ID를 작은 묶음으로 한 번 더 조회한다 (일시적 누락 대비).
    on_progress(완료 수, 전체 수, 메시지): 진행 상황을 UI 등에 알릴 때 사용.
    """
    fetcher = fetcher or Fetcher(delay=API_DELAY)
    ids = list(dict.fromkeys(arxiv_ids))  # 중복 제거, 순서 유지
    found: dict[str, dict] = {}

    for start in range(0, len(ids), batch_size):
        batch = ids[start:start + batch_size]
        done = start + len(batch)
        print(f"[상세] {start + 1}~{done} / {len(ids)}편 조회 중...")
        try:
            xml_text = fetcher.get(API_URL, params={"id_list": ",".join(batch), "max_results": len(batch)})
            found.update(parse_api_entries(xml_text))
        except (requests.RequestException, ET.ParseError) as e:
            print(f"  이 묶음은 건너뜁니다: {e}", file=sys.stderr)
        if on_progress:
            on_progress(done, len(ids), f"상세 정보 수집 중 ({done}/{len(ids)})")

    # API가 일시적으로 일부 항목을 빠뜨리거나 묶음 전체가 실패하는 일이 있어, 빠진 ID만 작은 묶음으로 한 번 더 조회한다
    missing = [i for i in ids if i not in found]
    if missing and retry_missing:
        print(f"[상세] 빠진 {len(missing)}편을 다시 조회합니다...")
        for start in range(0, len(missing), RETRY_BATCH):
            batch = missing[start:start + RETRY_BATCH]
            try:
                xml_text = fetcher.get(API_URL, params={"id_list": ",".join(batch), "max_results": len(batch)})
                found.update(parse_api_entries(xml_text))
            except (requests.RequestException, ET.ParseError) as e:
                print(f"  다시 조회 실패: {e}", file=sys.stderr)
        missing = [i for i in ids if i not in found]
    if missing:
        print(f"  상세 정보를 찾지 못한 ID {len(missing)}개: {', '.join(missing[:10])}"
              + (" ..." if len(missing) > 10 else ""), file=sys.stderr)
    return [found[i] for i in ids if i in found]


# ---------- 키워드·카테고리·기간 검색 (arXiv API search_query) ----------

SEARCH_PAGE = 200     # 검색 한 번에 받을 결과 수
SEARCH_MAX = 30000    # arXiv API가 한 검색에 돌려주는 결과의 상한
SORT_OPTIONS = {"submitted": "submittedDate", "updated": "lastUpdatedDate", "relevance": "relevance"}
# 사용자가 직접 쓴 API 검색식인지 알아보는 표시 (예: 'ti:transformer AND cat:cs.CL')
RAW_QUERY_RE = re.compile(r"\b(?:ti|au|abs|co|jr|cat|rn|id|all|submittedDate):")


def _to_date(value, name: str):
    """date/datetime 또는 'YYYY-MM-DD' 문자열 → date. 비어 있으면 None."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if hasattr(value, "year"):  # datetime.date
        return value
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"{name} 날짜는 YYYY-MM-DD 형식이어야 합니다: {value}") from None


def build_search_query(keywords: str | list[str] = "", categories: str | list[str] = "",
                       date_from=None, date_to=None, match_all: bool = False) -> str:
    """검색 조건을 arXiv API의 search_query 문자열로 만든다.

    keywords:   쉼표로 구분한 키워드·구문 (예: 'LLM agent, tool use'). 제목이나 초록에 나오면 찾는다.
                'ti:', 'au:', 'cat:' 같은 필드가 들어 있으면 API 검색식으로 보고 그대로 쓴다.
    categories: 'cs.AI,cs.CL' 또는 리스트. 그중 하나에 속하면 된다.
    date_from, date_to: 제출일 범위 (date 또는 'YYYY-MM-DD'). 한쪽만 줘도 된다.
    match_all:  True면 키워드를 모두 포함(AND), False면 하나라도 포함(OR).
    """
    parts = []

    if isinstance(keywords, str):
        raw = keywords.strip()
        if raw and RAW_QUERY_RE.search(raw):
            parts.append(f"({raw})")
            keywords = []
        else:
            keywords = raw.split(",")
    terms = [re.sub(r'["()]', " ", k).strip() for k in keywords]
    terms = [clean(t) for t in terms if t.strip()]
    if terms:
        clauses = [f'(ti:"{t}" OR abs:"{t}")' for t in terms]
        parts.append(clauses[0] if len(clauses) == 1 else "(" + (" AND " if match_all else " OR ").join(clauses) + ")")

    cats = split_sources(categories) if isinstance(categories, str) else [c.strip() for c in categories if c.strip()]
    if cats:
        cat_clause = " OR ".join(f"cat:{c}" for c in cats)
        parts.append(f"({cat_clause})" if len(cats) > 1 else cat_clause)

    start, end = _to_date(date_from, "시작"), _to_date(date_to, "끝")
    if start and end and start > end:
        raise ValueError(f"시작 날짜({start})가 끝 날짜({end})보다 늦습니다.")
    if start or end:
        lo = f"{start:%Y%m%d}0000" if start else "199101010000"  # arXiv 시작(1991년)
        hi = f"{end:%Y%m%d}2359" if end else f"{datetime.now():%Y%m%d}2359"
        parts.append(f"submittedDate:[{lo} TO {hi}]")

    if not parts:
        raise ValueError("키워드·카테고리·기간 중 하나 이상을 입력하세요.")
    return " AND ".join(parts)


def parse_search_feed(xml_text: str) -> tuple[list[dict], int]:
    """검색 결과 Atom XML → (논문 목록(결과 순서 유지), 전체 결과 수).

    검색식이 잘못되면 API가 오류 항목을 돌려주므로 ValueError로 알린다.
    """
    root = ET.fromstring(xml_text)
    for entry in root.findall("atom:entry", ATOM_NS):
        entry_id = entry.findtext("atom:id", "", ATOM_NS)
        if "/api/errors" in entry_id:
            raise ValueError(f"arXiv 검색식 오류: {clean(entry.findtext('atom:summary', '', ATOM_NS))}")
    total_text = root.findtext("opensearch:totalResults", "0", ATOM_NS).strip()
    return list(parse_api_entries(xml_text).values()), int(total_text) if total_text.isdigit() else 0


def search_papers(query: str, limit: int | None = None, sort: str = "submitted",
                  fetcher: Fetcher | None = None, page_size: int = SEARCH_PAGE,
                  on_progress: Callable[[int, int, str], None] | None = None) -> list[dict]:
    """arXiv API로 검색해 논문 상세 정보 목록을 돌려준다 (검색 결과에 상세 정보가 이미 들어 있음).

    query: build_search_query()로 만든 검색식 (또는 API 문법 그대로)
    limit: 최대 결과 수. None이면 검색 결과 전체 (최대 SEARCH_MAX)
    sort:  'submitted'(최신 제출순, 기본) · 'updated'(최근 수정순) · 'relevance'(관련도순)
    """
    if sort not in SORT_OPTIONS:
        raise ValueError(f"sort는 {', '.join(SORT_OPTIONS)} 중 하나여야 합니다: {sort}")
    fetcher = fetcher or Fetcher(delay=API_DELAY)
    want = min(limit or SEARCH_MAX, SEARCH_MAX)
    papers: dict[str, dict] = {}
    start, total, empty_tries = 0, None, 0

    while len(papers) < want:
        size = min(page_size, want - len(papers))
        print(f"[검색] {start + 1}번째부터 {size}편 요청 중..." + (f" (전체 {total:,}편)" if total else ""))
        xml_text = fetcher.get(API_URL, params={
            "search_query": query, "start": start, "max_results": size,
            "sortBy": SORT_OPTIONS[sort], "sortOrder": "descending"})
        page, page_total = parse_search_feed(xml_text)
        total = page_total if page_total else (total or 0)
        if not page:
            # API가 가끔 결과가 남았는데도 빈 페이지를 돌려준다 → 두 번까지 다시 요청
            if start < total and empty_tries < 2:
                empty_tries += 1
                continue
            break
        empty_tries = 0
        for p in page:
            papers.setdefault(p["arxiv_id"], p)
        start += len(page)
        if on_progress:
            goal = min(want, total) if total else want
            on_progress(min(len(papers), goal), goal, f"검색 결과 수집 중 ({len(papers)}/{goal})")
        if total and start >= total:
            break

    if total is not None:
        print(f"  검색 결과 전체 {total:,}편 중 {min(len(papers), want):,}편 수집")
    return list(papers.values())[:want]


DETAIL_COLUMNS = ["arxiv_id", "version", "title", "authors", "abstract", "published", "updated",
                  "primary_category", "categories", "comments", "journal_ref", "doi", "abs_url", "pdf_url"]


def papers_to_dataframe(papers: list[dict]) -> pd.DataFrame:
    """fetch_paper_details() 결과를 DataFrame으로 바꾼다.

    열 순서는 DETAIL_COLUMNS를 따르고, 그 밖의 키가 있으면 뒤에 붙인다. 빈 값은 ''로 채운다.
    """
    extra = [k for p in papers for k in p if k not in DETAIL_COLUMNS]
    columns = DETAIL_COLUMNS + list(dict.fromkeys(extra))
    return pd.DataFrame(papers, columns=columns).fillna("")


def save_papers_csv(papers: list[dict] | pd.DataFrame, path: str | None = None, name: str = "papers") -> str:
    """논문 상세 정보(목록 또는 DataFrame)를 CSV로 저장하고 저장 경로를 돌려준다.

    path: 저장할 파일 경로. 없으면 arxiv_<name>_<날짜시각>.csv (예: arxiv_cs.AI_20261213_1430.csv)
    논문이 0편이어도 헤더만 있는 파일을 만든다.
    """
    path = path or f"arxiv_{name}_{datetime.now():%Y%m%d_%H%M}.csv"
    df = papers if isinstance(papers, pd.DataFrame) else papers_to_dataframe(papers)
    # 임시 파일에 쓴 뒤 바꿔치기: 저장 도중 멈춰도 기존 파일(누적 데이터)이 깨지지 않는다
    tmp = f"{path}.tmp"
    df.to_csv(tmp, index=False, encoding="utf-8-sig")  # utf-8-sig: 엑셀에서 한글·특수문자 깨짐 방지
    os.replace(tmp, path)
    print(f"{len(df)}편 저장 완료 → {path}")
    return path


def base_id(arxiv_id: str) -> str:
    """'2612.17333v2' → '2612.17333'. 버전이 달라도 같은 논문으로 본다."""
    return re.sub(r"v\d+$", "", str(arxiv_id).strip())


def load_existing(path: str) -> pd.DataFrame:
    """이미 저장한 논문 CSV를 읽는다. 파일이 없으면 빈 DataFrame."""
    if not path or not os.path.exists(path):
        return pd.DataFrame(columns=DETAIL_COLUMNS)
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    if "arxiv_id" not in df.columns:
        raise ValueError(f"{path}에 arxiv_id 열이 없습니다. 다른 파일 이름을 쓰거나 --overwrite로 새로 만드세요.")
    return df


def source_name(source: str) -> str:
    """'cs.AI' 또는 'https://arxiv.org/list/cs.AI/recent' → 파일 이름에 쓸 'cs.AI'."""
    m = re.search(r"/list/([^/?#]+)", source)
    return m.group(1) if m else re.sub(r"[^\w.\-]", "_", source)


def crawl_papers(ids: list[str] | None = None, source: str = "cs.AI", limit: int | None = None,
                 output: str | None = None, save: bool = True, update: bool = True,
                 on_progress: Callable[[int, int, str], None] | None = None,
                 query: str | None = None, sort: str = "submitted") -> tuple[pd.DataFrame, str | None]:
    """수집한 arXiv ID로 논문 상세 정보를 크롤링해 DataFrame으로 만들고 CSV로 저장한다 (메인 함수).

    ids:    크롤링할 arXiv ID 목록. 없으면 query 검색 또는 source의 목록 페이지에서 수집한다
    query:  arXiv API 검색식 (build_search_query()로 만든다). 주면 source 대신 검색 결과를 모은다
    sort:   검색 결과 정렬 ('submitted' · 'updated' · 'relevance'), query가 있을 때만 쓴다
    source: 카테고리('cs.AI'), 여러 카테고리('cs.AI,cs.CL') 또는 목록 URL('https://arxiv.org/list/cs.AI/recent')
    limit:  확인할 최대 논문 수 (여러 카테고리면 카테고리마다). None이면 전체
    output: CSV 경로. 없으면 arxiv_<카테고리>_details_<날짜시각>.csv
    save:   False면 CSV를 만들지 않고 DataFrame만 돌려준다
    update: True(기본)이고 output 파일이 있으면 중복 방지 모드:
            저장된 arxiv_id는 건너뛰고 새 논문만 크롤링해 기존 데이터 앞에 붙여 저장한다.
            False면 기존 파일을 무시하고 모두 새로 크롤링해 덮어쓴다.
    on_progress: on_progress(완료 수, 전체 수, 메시지) — 상세 정보 크롤링 진행률 (UI용)

    반환: (전체 논문 DataFrame, 저장한 CSV 경로 또는 None)
          DataFrame.attrs["new_ids"]에 이번에 새로 추가한 ID 목록이 들어 있다.
    """
    existing = load_existing(output) if update and output else pd.DataFrame(columns=DETAIL_COLUMNS)
    known = {base_id(i) for i in existing["arxiv_id"]}
    if known:
        print(f"[0/3] 기존 파일 {output}: {len(known):,}편 저장되어 있음 → 새 논문만 크롤링")

    searched: list[dict] | None = None
    if ids is None and query:
        # 검색 결과에는 상세 정보가 이미 들어 있어 따로 상세 조회를 하지 않는다
        print(f"[1/3] arXiv 검색: {query}")
        searched = search_papers(query, limit=limit, sort=sort, on_progress=on_progress)
        ids = [p["arxiv_id"] for p in searched]
        name = "search"
    elif ids is None:
        print(f"[1/3] {source} 목록에서 arXiv ID 수집")
        ids = collect_from_sources(source, limit=limit)
        name = "+".join(source_name(s) for s in split_sources(source))
    else:
        ids = list(dict.fromkeys(i.strip() for i in ids if i and i.strip()))[:limit]
        name = "ids"
    new_ids = [i for i in ids if base_id(i) not in known]
    print(f"      ID {len(ids):,}개 중 이미 저장됨 {len(ids) - len(new_ids):,}개, 새 논문 {len(new_ids):,}개")

    if not new_ids:
        print("새로 추가할 논문이 없습니다. 파일을 그대로 둡니다.")
        existing.attrs["new_ids"] = []
        return existing, (output if known else None)

    if searched is not None:
        wanted = set(new_ids)
        new_df = papers_to_dataframe([p for p in searched if p["arxiv_id"] in wanted])
    else:
        print(f"[2/3] 새 논문 {len(new_ids):,}편 상세 정보 크롤링 (API {API_BATCH}편씩, {API_DELAY}초 간격)")
        new_df = papers_to_dataframe(fetch_paper_details(new_ids, on_progress=on_progress))
    added = new_df["arxiv_id"].tolist()

    # 새 논문을 위에, 기존 데이터를 아래에. 기존 파일의 추가 열(예: Gemini 요약)은 그대로 두고 새 행은 빈칸
    df = pd.concat([new_df, existing], ignore_index=True).fillna("")
    df = df[~df["arxiv_id"].map(base_id).duplicated()].reset_index(drop=True)
    df.attrs["new_ids"] = added

    if not save or not added:  # 새로 가져온 논문이 0편이면 파일을 건드리지 않는다
        return df, (output if known and not added else None)
    print(f"[3/3] CSV 저장 (기존 {len(known):,}편 + 새 논문 {len(added):,}편)")
    path = save_papers_csv(df, output, name=f"{name}_details")
    return df, path


def parse_abs_page(html: str) -> dict:
    """상세 페이지의 메타 태그에서 초록과 제출일을 꺼낸다."""
    soup = BeautifulSoup(html, "lxml")

    def meta(name: str) -> str:
        tag = soup.find("meta", attrs={"name": name})
        return clean(tag["content"]) if tag and tag.has_attr("content") else ""

    submitted = meta("citation_date")  # 예: 2026/12/04
    if submitted:
        submitted = submitted.replace("/", "-")
    return {"submitted_date": submitted, "abstract": meta("citation_abstract")}


# ---------- 논문 상세 페이지(/abs/<id>)의 모든 정보 ----------

SUBJECT_CODE_RE = re.compile(r"\(([^()]+)\)\s*$")          # "Machine Learning (cs.LG)" → cs.LG
VERSION_RE = re.compile(r"\[v(\d+)\]\s*(.+?UTC)\s*(?:\(([^)]*)\))?")  # "[v1] Mon, 12 Jun 2017 17:57:34 UTC (1,102 KB)"
METATABLE_KEYS = {  # 메타 표의 칸 class → 딕셔너리 키
    "comments": "comments", "subjects": "subjects", "jref": "journal_ref", "doi": "doi",
    "report-number": "report_number", "msc-classes": "msc_classes", "acm-classes": "acm_classes",
}


def text_without_label(el) -> str:
    """'Title:', 'Abstract:' 같은 라벨(span.descriptor)을 뺀 텍스트."""
    if el is None:
        return ""
    for label in el.find_all("span", class_="descriptor"):
        label.extract()
    return clean(el.get_text(" "))


def parse_version_date(text: str) -> str:
    """'Mon, 12 Jun 2017 17:57:34 UTC' → '2017-06-12T17:57:34Z'. 형식이 다르면 원문 그대로."""
    try:
        return datetime.strptime(text.strip(), "%a, %d %b %Y %H:%M:%S UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return text.strip()


def extract_paper_info(html: str) -> dict:
    """논문 상세 페이지 HTML에서 얻을 수 있는 모든 정보를 딕셔너리로 돌려준다.

    키: arxiv_id, version, title, authors, abstract, submitted, last_revised, versions,
        submitter, primary_category, categories, subjects, comments, journal_ref, doi,
        report_number, msc_classes, acm_classes, arxiv_doi, cite_as, license,
        abs_url, pdf_url, html_url, source_url (+ 표에 다른 항목이 있으면 extra)
    없는 항목은 '' 또는 빈 리스트로 채운다.
    """
    soup = BeautifulSoup(html, "lxml")

    def meta(name: str) -> str:
        tag = soup.find("meta", attrs={"name": name})
        return clean(tag["content"]) if tag and tag.has_attr("content") else ""

    arxiv_id = meta("citation_arxiv_id")
    info: dict = {
        "arxiv_id": arxiv_id,
        "version": "",
        "title": text_without_label(soup.find("h1", class_="title")) or meta("citation_title"),
        "authors": [clean(a.get_text()) for a in soup.select("div.authors a")],
        "abstract": text_without_label(soup.find("blockquote", class_="abstract")) or meta("citation_abstract"),
    }

    # 제출 이력: 버전별 날짜·크기, 제출자
    history = soup.find("div", class_="submission-history")
    history_text = clean(history.get_text(" ")) if history else ""
    versions = [{"version": f"v{n}", "date": parse_version_date(d), "size": size or ""}
                for n, d, size in VERSION_RE.findall(history_text)]
    submitter = re.search(r"From:\s*(.+?)\s*\[", history_text)
    info.update({
        "submitted": versions[0]["date"] if versions else "",
        "last_revised": versions[-1]["date"] if len(versions) > 1 else "",
        "versions": versions,
        "submitter": submitter.group(1) if submitter else "",
    })

    # 메타 표: Comments, Subjects, Journal reference, DOI, Cite as ...
    table: dict = {key: "" for key in METATABLE_KEYS.values()}
    extra: dict = {}
    cite_as, version_id, arxiv_doi = "", "", ""
    for row in soup.select("div.metatable tr"):
        cells = row.find_all("td")
        if len(cells) < 2:
            continue
        cell = cells[1]
        classes = set(cell.get("class", [])) - {"tablecell", "mathjax"}
        if "arxivid" in classes:
            cite_as = clean(cell.get_text(" "))
        elif "arxividv" in classes:
            m = re.search(r"arXiv:(\S+v\d+)", cell.get_text(" "))
            version_id = m.group(1) if m else ""
        elif "arxivdoi" in classes:
            link = cell.find("a")
            arxiv_doi = link["href"] if link else ""
        elif "doi" in classes:  # 관련 DOI: 링크 주소만 (툴팁 문구 제외)
            table["doi"] = ", ".join(a["href"] for a in cell.find_all("a", href=True) if "doi.org" in a["href"])
        elif classes & METATABLE_KEYS.keys():
            table[METATABLE_KEYS[next(iter(classes & METATABLE_KEYS.keys()))]] = clean(cell.get_text(" "))
        else:  # 처음 보는 항목도 버리지 않는다
            label = clean(cells[0].get_text()).rstrip(":")
            if label:
                extra[label] = clean(cell.get_text(" "))

    subjects = [clean(s) for s in table.pop("subjects").split(";") if clean(s)]
    categories = [m.group(1) for s in subjects if (m := SUBJECT_CODE_RE.search(s))]
    primary = soup.select_one("div.metatable span.primary-subject")
    primary_match = SUBJECT_CODE_RE.search(clean(primary.get_text())) if primary else None

    info["version"] = (version_id[len(arxiv_id):] if version_id.startswith(arxiv_id) else "") or \
                      (versions[-1]["version"] if versions else "")
    info.update({
        "primary_category": primary_match.group(1) if primary_match else (categories[0] if categories else ""),
        "categories": categories,
        "subjects": subjects,
        **table,
        "arxiv_doi": arxiv_doi,
        "cite_as": cite_as,
    })

    # 라이선스와 링크
    license_link = soup.select_one("div.abs-license a[href]")
    links = {a.get_text(strip=True): urljoin(BASE_URL, a["href"])
             for a in soup.select("div.full-text a.abs-button[href]")}
    info.update({
        "license": license_link["href"] if license_link else "",
        "abs_url": f"{BASE_URL}/abs/{arxiv_id}" if arxiv_id else "",
        "pdf_url": links.get("View PDF", meta("citation_pdf_url")),
        "html_url": next((u for t, u in links.items() if t.startswith("HTML")), ""),
        "source_url": next((u for t, u in links.items() if "Source" in t), ""),
    })
    if extra:
        info["extra"] = extra
    return info


def get_paper_info(arxiv_id: str, fetcher: Fetcher | None = None) -> dict:
    """arXiv ID(예: '2301.00001', 'arXiv:1706.03762v7')로 상세 페이지를 가져와 모든 정보를 딕셔너리로 돌려준다."""
    arxiv_id = re.sub(r"^arXiv:", "", arxiv_id.strip(), flags=re.I)
    fetcher = fetcher or Fetcher()
    return extract_paper_info(fetcher.get(f"{BASE_URL}/abs/{arxiv_id}"))


def crawl(category: str, limit: int, with_abstract: bool, fetcher: Fetcher,
          on_progress: Callable[[int, int, str], None] | None = None) -> list[dict]:
    """on_progress(완료 수, 전체 수, 메시지): 초록 수집 진행 상황을 UI 등에 알릴 때 사용."""
    url = f"{BASE_URL}/list/{category}/recent"
    # limit 이상인 가장 작은 허용값 (limit이 2000보다 크면 2000씩 여러 페이지)
    page_size = next((s for s in PAGE_SIZES if s >= limit), PAGE_SIZES[-1])
    papers: list[dict] = []
    skip = 0

    while len(papers) < limit:
        print(f"[목록] {category} {skip + 1}번째부터 {page_size}편 요청 중...")
        html = fetcher.get(url, params={"skip": skip, "show": page_size})
        page, total = parse_list_page(html)
        if not page:
            if skip == 0:
                print(f"논문을 찾지 못했습니다. 카테고리 이름('{category}')을 확인하세요.", file=sys.stderr)
            break
        papers.extend(page)
        skip += len(page)
        if total and skip >= total:
            break

    papers = papers[:limit]

    if with_abstract:
        n = len(papers)
        minutes = n * fetcher.delay / 60
        print(f"[초록] {n}편의 상세 페이지를 가져옵니다 (요청 간격 {fetcher.delay:.0f}초, 약 {minutes:.0f}분 소요).")
        for i, paper in enumerate(papers, 1):
            print(f"  ({i}/{n}) {paper['arxiv_id']}")
            if on_progress:
                on_progress(i - 1, n, f"초록 수집 중 ({i}/{n}) {paper['arxiv_id']}")
            try:
                paper.update(parse_abs_page(fetcher.get(paper["abs_url"])))
            except requests.RequestException:
                paper.update({"submitted_date": "", "abstract": ""})
        if on_progress:
            on_progress(n, n, "초록 수집 완료")

    return papers


def read_ids_file(path: str) -> list[str]:
    """한 줄에 하나(또는 쉼표·공백으로 구분)씩 적힌 ID 파일을 읽는다. 'arXiv:' 접두어는 떼고, #은 주석."""
    with open(path, encoding="utf-8-sig") as f:
        text = "\n".join(line.split("#", 1)[0] for line in f)
    return [re.sub(r"^arXiv:", "", t, flags=re.I) for t in re.split(r"[\s,]+", text) if t]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="arXiv 논문 ID를 수집하고 상세 정보(제목·저자·초록 등)를 크롤링해 CSV로 저장합니다.")
    parser.add_argument("-c", "--category",
                        help="카테고리(예: cs.AI, 여러 개는 cs.AI,cs.CL) 또는 목록 URL. 기본값 cs.AI. "
                             "검색 모드에서는 이 카테고리로 결과를 좁힌다")
    parser.add_argument("-n", "--limit", type=int,
                        help="가져올 최대 논문 수 (여러 카테고리면 카테고리마다). 기본값: 목록 전체, 검색은 200")
    search = parser.add_argument_group("검색 모드 (arXiv API 검색)")
    search.add_argument("-q", "--query",
                        help="키워드 (쉼표로 여러 개, 제목·초록에서 찾음) 또는 API 검색식 (예: 'ti:agent AND au:kim')")
    search.add_argument("--from", dest="date_from", metavar="YYYY-MM-DD", help="제출일 시작")
    search.add_argument("--to", dest="date_to", metavar="YYYY-MM-DD", help="제출일 끝")
    search.add_argument("--match-all", action="store_true", help="키워드를 모두 포함한 논문만 (기본: 하나라도 포함)")
    search.add_argument("--sort", choices=list(SORT_OPTIONS), default="submitted",
                        help="검색 결과 정렬. 기본값 submitted(최신 제출순)")
    parser.add_argument("--ids", help="크롤링할 ID를 직접 지정 (쉼표 구분, 예: 2612.17333,2612.17306)")
    parser.add_argument("--ids-file", help="크롤링할 ID가 적힌 텍스트 파일 (한 줄에 하나)")
    parser.add_argument("-o", "--output", default="paper.csv",
                        help="저장할 CSV 경로. 기본값 paper.csv. 파일이 있으면 새 논문만 크롤링해 추가")
    parser.add_argument("--overwrite", action="store_true",
                        help="기존 파일을 무시하고 전부 새로 크롤링해 덮어쓰기")
    parser.add_argument("--info", nargs="+", metavar="ID",
                        help="논문 상세 페이지의 모든 정보를 딕셔너리(JSON)로 출력 (예: --info 2301.00001)")
    parser.add_argument("--abstract", action="store_true", help=argparse.SUPPRESS)  # 예전 옵션: 이제 초록은 항상 포함
    args = parser.parse_args()

    if args.info:
        fetcher = Fetcher()
        for arxiv_id in args.info:
            print(json.dumps(get_paper_info(arxiv_id, fetcher), ensure_ascii=False, indent=2))
        return

    if args.limit is not None and args.limit < 1:
        parser.error("--limit은 1 이상이어야 합니다.")
    if args.ids and args.ids_file:
        parser.error("--ids와 --ids-file은 함께 쓸 수 없습니다.")

    searching = bool(args.query or args.date_from or args.date_to)
    if searching and (args.ids or args.ids_file):
        parser.error("검색(-q/--from/--to)과 --ids/--ids-file은 함께 쓸 수 없습니다.")

    ids = None
    if args.ids:
        ids = [i for i in re.split(r"[\s,]+", args.ids) if i]
    elif args.ids_file:
        ids = read_ids_file(args.ids_file)

    try:
        query = None
        limit = args.limit
        if searching:
            query = build_search_query(args.query or "", args.category or "", args.date_from, args.date_to,
                                       match_all=args.match_all)
            limit = limit or 200
        df, path = crawl_papers(ids=ids, source=args.category or "cs.AI", limit=limit, output=args.output,
                                update=not args.overwrite, query=query, sort=args.sort)
    except ValueError as e:
        parser.error(str(e))
    if df.empty:
        print("크롤링한 논문이 없습니다. 카테고리·URL·ID를 확인하세요.", file=sys.stderr)
        sys.exit(1)

    new_ids = set(df.attrs.get("new_ids", []))
    print(f"\n전체 {len(df):,}편 (이번에 추가 {len(new_ids):,}편) → {path or args.output}")
    if new_ids:
        print("\n[새로 추가한 논문]")
        new = df[df["arxiv_id"].isin(new_ids)]
        print(new[["arxiv_id", "published", "title"]].head(10).to_string(index=False, max_colwidth=70))
        if len(new) > 10:
            print(f"... 외 {len(new) - 10:,}편")


if __name__ == "__main__":
    main()
