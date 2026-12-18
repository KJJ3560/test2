"""arxiv_crawler의 ID 수집·상세 정보 수집 함수 테스트.

사용법:
    python test_crawler.py           # 오프라인 테스트 + 실제 arXiv 접속 테스트
    python test_crawler.py --offline # 네트워크 없이 파싱만 테스트
"""

import csv
import os
import sys
import tempfile
from datetime import date

import pandas as pd
import requests
from bs4 import BeautifulSoup

import arxiv_crawler

from arxiv_crawler import (DETAIL_COLUMNS, USER_AGENT, Fetcher, build_search_query, clean, collect_arxiv_ids,
                           crawl_papers, extract_paper_info, fetch_paper_details, papers_to_dataframe,
                           parse_abs_page, parse_api_entries, parse_list_ids, read_ids_file, save_papers_csv,
                           search_papers)

LIST_URL = "https://arxiv.org/list/cs.AI/recent"
ABS_URL = "https://arxiv.org/abs/2301.00001"

SAMPLE_LIST_HTML = """
<div class="paging">Total of 3 entries</div>
<dl id="articles">
  <dt><a href="/abs/2301.00001" title="Abstract">arXiv:2301.00001</a></dt>
  <dd>Comments: extends arXiv:2201.11111</dd>
  <dt><a href="/abs/cs/0601001" title="Abstract">arXiv:cs/0601001v2</a></dt>
  <dd></dd>
  <dt><a href="/abs/2612.09999" title="Abstract">arXiv:2612.09999v3</a></dt>
  <dd></dd>
</dl>
"""

SAMPLE_API_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2301.00001v2</id>
    <updated>2023-01-05T00:00:00Z</updated>
    <published>2023-01-01T00:00:00Z</published>
    <title>A  Sample
      Title</title>
    <summary>Sample abstract.</summary>
    <author><name>Alice Kim</name></author>
    <author><name>Bob Lee</name></author>
    <arxiv:comment>10 pages</arxiv:comment>
    <link title="pdf" href="https://arxiv.org/pdf/2301.00001v2" rel="related"/>
    <arxiv:primary_category term="cs.AI"/>
    <category term="cs.AI"/>
    <category term="cs.LG"/>
  </entry>
  <entry>
    <id>http://arxiv.org/api/errors#incorrect_id_format_for_bad</id>
    <title>Error</title>
  </entry>
</feed>
"""


SAMPLE_ABS_HTML = """
<meta name="citation_arxiv_id" content="1706.03762"/>
<div id="abs">
  <h1 class="title mathjax"><span class="descriptor">Title:</span>Attention Is All
    You Need</h1>
  <div class="authors"><span class="descriptor">Authors:</span>
    <a href="#">Ashish Vaswani</a>, <a href="#">Noam Shazeer</a></div>
  <blockquote class="abstract mathjax"><span class="descriptor">Abstract:</span> The dominant models.</blockquote>
  <div class="metatable"><table>
    <tr><td class="tablecell label">Comments:</td><td class="tablecell comments mathjax">15 pages</td></tr>
    <tr><td class="tablecell label">Subjects:</td><td class="tablecell subjects">
      <span class="primary-subject">Computation and Language (cs.CL)</span>; Machine Learning (cs.LG)</td></tr>
    <tr><td class="tablecell label">Journal&nbsp;reference:</td><td class="tablecell jref">NeurIPS 2017</td></tr>
    <tr><td class="tablecell label">Related DOI:</td><td class="tablecell doi">
      <a href="https://doi.org/10.1/x">https://doi.org/10.1/x</a><div>Focus to learn more</div></td></tr>
    <tr><td class="tablecell label">Cite as:</td><td class="tablecell arxivid">
      <span class="arxivid"><a href="#">arXiv:1706.03762</a> [cs.CL]</span></td></tr>
    <tr><td class="tablecell label"></td><td class="tablecell arxividv">(or arXiv:1706.03762v2 [cs.CL] for this version)</td></tr>
    <tr><td class="tablecell label"></td><td class="tablecell arxivdoi"><a href="https://doi.org/10.48550/arXiv.1706.03762">doi</a></td></tr>
    <tr><td class="tablecell label">Data:</td><td class="tablecell newthing">something new</td></tr>
  </table></div>
</div>
<div class="submission-history">From: Llion Jones [<a href="#">view email</a>]<br/>
  <strong><a href="/abs/1706.03762v1">[v1]</a></strong> Mon, 12 Jun 2017 17:57:34 UTC (1,102 KB)<br/>
  <strong>[v2]</strong> Wed, 2 Aug 2023 00:41:18 UTC (1,124 KB)<br/></div>
<div class="full-text"><ul>
  <li><a class="abs-button download-pdf" href="/pdf/1706.03762">View PDF</a></li>
  <li><a class="abs-button" href="https://arxiv.org/html/1706.03762v2">HTML (experimental)</a></li>
  <li><a class="abs-button download-eprint" href="/src/1706.03762">TeX Source</a></li></ul>
  <div class="abs-license"><a href="http://arxiv.org/licenses/nonexclusive-distrib/1.0/">view license</a></div></div>
"""


def test_extract_paper_info():
    info = extract_paper_info(SAMPLE_ABS_HTML)
    expected = {
        "arxiv_id": "1706.03762", "version": "v2", "title": "Attention Is All You Need",
        "authors": ["Ashish Vaswani", "Noam Shazeer"], "abstract": "The dominant models.",
        "submitted": "2017-06-12T17:57:34Z", "last_revised": "2023-08-02T00:41:18Z",
        "submitter": "Llion Jones", "primary_category": "cs.CL", "categories": ["cs.CL", "cs.LG"],
        "subjects": ["Computation and Language (cs.CL)", "Machine Learning (cs.LG)"],
        "comments": "15 pages", "journal_ref": "NeurIPS 2017", "doi": "https://doi.org/10.1/x",
        "arxiv_doi": "https://doi.org/10.48550/arXiv.1706.03762", "cite_as": "arXiv:1706.03762 [cs.CL]",
        "license": "http://arxiv.org/licenses/nonexclusive-distrib/1.0/",
        "pdf_url": "https://arxiv.org/pdf/1706.03762", "html_url": "https://arxiv.org/html/1706.03762v2",
        "source_url": "https://arxiv.org/src/1706.03762", "extra": {"Data": "something new"},
    }
    for key, value in expected.items():
        assert info[key] == value, f"{key}: {info[key]!r} != {value!r}"
    assert info["versions"] == [
        {"version": "v1", "date": "2017-06-12T17:57:34Z", "size": "1,102 KB"},
        {"version": "v2", "date": "2023-08-02T00:41:18Z", "size": "1,124 KB"},
    ], info["versions"]


def test_parse_list_ids():
    ids, total = parse_list_ids(SAMPLE_LIST_HTML)
    assert ids == ["2301.00001", "cs/0601001", "2612.09999"], ids
    assert total == 3, total
    assert "2201.11111" not in ids  # dd 코멘트 속 ID는 제외


def test_parse_api_entries():
    papers = parse_api_entries(SAMPLE_API_XML)
    assert list(papers) == ["2301.00001"], list(papers)  # 오류 항목은 제외
    p = papers["2301.00001"]
    assert p["version"] == "2"
    assert p["title"] == "A Sample Title"  # 공백·줄바꿈 정리
    assert p["authors"] == "Alice Kim, Bob Lee"
    assert p["published"] == "2023-01-01" and p["updated"] == "2023-01-05"
    assert p["primary_category"] == "cs.AI"
    assert p["categories"] == "cs.AI, cs.LG"
    assert p["comments"] == "10 pages"
    assert p["pdf_url"] == "https://arxiv.org/pdf/2301.00001v2"


def test_save_papers_csv():
    papers = list(parse_api_entries(SAMPLE_API_XML).values())
    with tempfile.TemporaryDirectory() as tmp:
        path = save_papers_csv(papers, os.path.join(tmp, "out.csv"))
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 1, rows
        assert list(rows[0]) == DETAIL_COLUMNS, list(rows[0])
        assert rows[0]["title"] == "A Sample Title"
        assert rows[0]["journal_ref"] == ""

        empty = save_papers_csv([], os.path.join(tmp, "empty.csv"))  # 0편이면 헤더만
        with open(empty, encoding="utf-8-sig") as f:
            assert f.read().strip() == ",".join(DETAIL_COLUMNS)


def test_papers_to_dataframe():
    df = papers_to_dataframe([{"arxiv_id": "1", "title": "T", "extra": "x"}, {"arxiv_id": "2"}])
    assert list(df.columns) == DETAIL_COLUMNS + ["extra"], list(df.columns)
    assert df.loc[1, "title"] == "" and df.loc[1, "extra"] == ""  # 빈 값은 ''
    assert papers_to_dataframe([]).empty


def test_read_ids_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "ids.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# 주석\n2612.17333\narXiv:2612.17306, 2612.17271  # 메모\n\n")
        assert read_ids_file(path) == ["2612.17333", "2612.17306", "2612.17271"]


def extract_title(soup: BeautifulSoup) -> str:
    """상세 페이지 본문의 <h1 class="title">에서 'Title:' 라벨을 뺀 논문 제목을 꺼낸다."""
    h1 = soup.find("h1", class_="title")
    if h1 is None:
        return ""
    label = h1.find("span", class_="descriptor")  # <span class="descriptor">Title:</span>
    if label:
        label.extract()
    return clean(h1.get_text(" "))


def test_crawl_papers_update():
    """중복 방지: 저장된 ID는 건너뛰고 새 논문만 크롤링해 기존 데이터에 추가한다."""
    calls = []

    def fake_fetch(ids, *args, **kwargs):  # 실제 API 대신 요청한 ID를 기록하고 가짜 결과를 돌려준다
        calls.append(list(ids))
        return [{"arxiv_id": i, "title": f"new {i}"} for i in ids]

    original = arxiv_crawler.fetch_paper_details
    arxiv_crawler.fetch_paper_details = fake_fetch
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "paper.csv")
            pd.DataFrame([
                {"arxiv_id": "2612.00001", "title": "old 1", "summary_one_line": "기존 요약"},
                {"arxiv_id": "2612.00002", "title": "old 2", "summary_one_line": ""},
            ]).to_csv(out, index=False, encoding="utf-8-sig")

            # 1) 새 논문(3, 4)만 크롤링. 2v2는 버전만 다른 같은 논문이라 건너뛴다
            df, path = crawl_papers(ids=["2612.00003", "2612.00001", "2612.00002v2", "2612.00004"], output=out)
            assert calls == [["2612.00003", "2612.00004"]], calls
            assert df.attrs["new_ids"] == ["2612.00003", "2612.00004"]
            saved = pd.read_csv(out, dtype=str, keep_default_na=False, encoding="utf-8-sig")
            assert saved["arxiv_id"].tolist() == ["2612.00003", "2612.00004", "2612.00001", "2612.00002"]
            assert saved.loc[2, "title"] == "old 1" and saved.loc[2, "summary_one_line"] == "기존 요약"  # 기존 데이터 유지
            assert saved.loc[0, "summary_one_line"] == ""  # 새 행의 추가 열은 빈칸

            # 2) 다시 실행: 새 논문이 없으면 요청도 저장도 하지 않는다
            calls.clear()
            mtime = os.path.getmtime(out)
            df2, _ = crawl_papers(ids=["2612.00001", "2612.00003"], output=out)
            assert calls == [] and os.path.getmtime(out) == mtime and len(df2) == 4

            # 3) update=False(--overwrite): 기존 파일을 무시하고 덮어쓴다
            crawl_papers(ids=["2612.00001"], output=out, update=False)
            assert calls == [["2612.00001"]]
            assert len(pd.read_csv(out, dtype=str)) == 1
    finally:
        arxiv_crawler.fetch_paper_details = original


def test_build_search_query():
    q = build_search_query("LLM agent, tool use", "cs.AI,cs.CL", "2026-12-01", "2026-12-15")
    assert q == ('((ti:"LLM agent" OR abs:"LLM agent") OR (ti:"tool use" OR abs:"tool use"))'
                 ' AND (cat:cs.AI OR cat:cs.CL) AND submittedDate:[202612010000 TO 202612152359]'), q
    assert build_search_query("a, b", match_all=True) == '((ti:"a" OR abs:"a") AND (ti:"b" OR abs:"b"))'
    assert build_search_query('"diffusion"', ["cs.CV"]) == '(ti:"diffusion" OR abs:"diffusion") AND cat:cs.CV'
    assert build_search_query("ti:agent AND au:kim") == "(ti:agent AND au:kim)"  # API 검색식은 그대로
    assert build_search_query(date_from=date(2026, 1, 1)).startswith("submittedDate:[202601010000 TO ")
    for bad in [dict(), dict(date_from="2026-12-10", date_to="2026-12-01"), dict(date_from="12/01")]:
        try:
            build_search_query(**bad)
        except ValueError:
            continue
        raise AssertionError(f"ValueError가 나야 합니다: {bad}")


def feed(ids: list[str], total: int) -> str:
    entries = "".join(f"<entry><id>http://arxiv.org/abs/{i}v1</id><title>T {i}</title></entry>" for i in ids)
    return ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
            f"<opensearch:totalResults>{total}</opensearch:totalResults>{entries}</feed>")


class FakeFetcher:
    """요청 파라미터를 기록하고 미리 정한 응답을 차례로 돌려준다."""

    def __init__(self, responses: list[str]):
        self.responses, self.calls = list(responses), []

    def get(self, url, params=None, retries=3):
        self.calls.append(dict(params or {}))
        return self.responses.pop(0)


def test_search_papers():
    # 페이지 나누기 + 중간의 일시적 빈 페이지는 다시 요청 + 전체 수에 닿으면 멈춤
    fake = FakeFetcher([feed(["2612.00001", "2612.00002"], 5), feed([], 5),
                        feed(["2612.00003", "2612.00004"], 5), feed(["2612.00005"], 5)])
    papers = search_papers("cat:cs.AI", fetcher=fake, page_size=2)
    assert [p["arxiv_id"] for p in papers] == [f"2612.0000{i}" for i in range(1, 6)], papers
    assert [c["start"] for c in fake.calls] == [0, 2, 2, 4], fake.calls
    assert fake.calls[0]["sortBy"] == "submittedDate" and fake.calls[0]["search_query"] == "cat:cs.AI"

    fake = FakeFetcher([feed(["2612.00001", "2612.00002", "2612.00003"], 100)])  # limit에서 멈춤
    assert len(search_papers("x", limit=3, fetcher=fake)) == 3 and fake.calls[0]["max_results"] == 3

    error = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/api/errors#bad</id>'
             "<summary>malformed query</summary></entry></feed>")
    try:
        search_papers("bad(", fetcher=FakeFetcher([error]))
        raise AssertionError("검색식 오류는 ValueError여야 합니다")
    except ValueError as e:
        assert "malformed query" in str(e)


def test_fetch_retries_missing():
    """API 응답에서 빠진 ID는 작은 묶음으로 한 번 더 조회한다."""
    fake = FakeFetcher([feed(["2612.00001"], 1), feed(["2612.00002"], 1)])
    papers = fetch_paper_details(["2612.00001", "2612.00002"], fetcher=fake)
    assert [p["arxiv_id"] for p in papers] == ["2612.00001", "2612.00002"]
    assert fake.calls[1]["id_list"] == "2612.00002", fake.calls


def test_fetcher_backoff():
    """429·5xx는 백오프하며 다시 시도하고(Retry-After 우선), 404는 바로 포기한다."""
    def response(status: int, headers: dict | None = None) -> requests.Response:
        r = requests.Response()
        r.status_code, r._content, r.url = status, b"ok", "https://x"
        r.headers.update(headers or {})
        return r

    class FakeSession:
        def __init__(self, statuses):
            self.queue = list(statuses)

        def get(self, *args, **kwargs):
            return self.queue.pop(0)

    sleeps = []
    f = Fetcher(delay=0)
    f._sleep = sleeps.append
    f.session = FakeSession([response(503), response(429, {"Retry-After": "7"}), response(200)])
    assert f.get("https://x") == "ok"
    assert sleeps == [5, 7], sleeps  # 1차: 기본 5초, 2차: Retry-After

    f.session = FakeSession([response(404), response(200)])
    try:
        f.get("https://x")
        raise AssertionError("404는 바로 예외여야 합니다")
    except requests.HTTPError:
        assert len(f.session.queue) == 1  # 다시 시도하지 않음


def test_crawl_papers_multi_and_search():
    """여러 카테고리는 합쳐서 중복 제거, 검색 모드는 상세 조회 없이 저장."""
    seen_sources, fetched = [], []
    originals = (arxiv_crawler.collect_arxiv_ids, arxiv_crawler.fetch_paper_details, arxiv_crawler.search_papers)
    arxiv_crawler.collect_arxiv_ids = lambda src, **kw: seen_sources.append(src) or \
        {"cs.AI": ["2612.00001", "2612.00002"], "cs.CL": ["2612.00002", "2612.00003"]}[src]
    arxiv_crawler.fetch_paper_details = lambda ids, **kw: fetched.append(list(ids)) or \
        [{"arxiv_id": i, "title": i} for i in ids]
    arxiv_crawler.search_papers = lambda q, **kw: [{"arxiv_id": "2612.00003", "title": "s3"},
                                                    {"arxiv_id": "2612.00009", "title": "s9"}]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "paper.csv")
            df, _ = crawl_papers(source="cs.AI, cs.CL", output=out)
            assert seen_sources == ["cs.AI", "cs.CL"]
            assert fetched == [["2612.00001", "2612.00002", "2612.00003"]], fetched

            fetched.clear()
            df, _ = crawl_papers(query="cat:cs.AI", output=out)
            assert fetched == []  # 검색 결과에 상세 정보가 있어 따로 조회하지 않는다
            assert df.attrs["new_ids"] == ["2612.00009"]  # 3은 이미 저장됨
            assert df["arxiv_id"].tolist()[0] == "2612.00009" and len(df) == 4
    finally:
        arxiv_crawler.collect_arxiv_ids, arxiv_crawler.fetch_paper_details, arxiv_crawler.search_papers = originals


def test_search_live():
    papers = search_papers(build_search_query("language model", "cs.CL"), limit=5)  # 요청 1번
    assert len(papers) == 5, papers
    for p in papers:
        assert "cs.CL" in p["categories"] and p["title"], p
        print(f"  {p['arxiv_id']}  {p['published']}  {p['title'][:60]}")


def test_fetch_abs_page_live():
    """requests로 논문 상세 페이지(/abs/2301.00001)를 가져와 BeautifulSoup로 제목을 추출한다."""
    # 1) User-Agent 헤더를 설정해 페이지 요청 (요청 1번)
    resp = requests.get(ABS_URL, headers={"User-Agent": USER_AGENT}, timeout=30)
    assert resp.status_code == 200, resp.status_code
    assert "text/html" in resp.headers.get("content-type", ""), resp.headers.get("content-type")
    assert resp.request.headers["User-Agent"] == USER_AGENT  # 실제로 보낸 헤더 확인

    # 2) BeautifulSoup로 HTML 파싱
    soup = BeautifulSoup(resp.text, "lxml")

    # 3) 논문 제목 추출 (본문 h1) + 메타 태그 값과 비교
    title = extract_title(soup)
    meta_title = soup.find("meta", attrs={"name": "citation_title"})
    assert title == "NFTrig", title
    assert meta_title is not None and title == meta_title["content"]

    authors = [a.get_text(strip=True) for a in soup.select("div.authors a")]
    detail = parse_abs_page(resp.text)  # 크롤러의 상세 페이지 파서도 함께 확인
    assert len(authors) == 6, authors
    assert detail["submitted_date"] == "2022-12-21", detail["submitted_date"]
    assert detail["abstract"].startswith("NFTrig is a web-based application"), detail["abstract"][:80]

    # 4) 결과 출력
    print(f"  요청 URL   : {resp.url}")
    print(f"  User-Agent : {resp.request.headers['User-Agent']}")
    print(f"  응답       : {resp.status_code} {resp.reason} · {len(resp.text):,}자")
    print(f"  페이지 제목: {clean(soup.title.get_text()) if soup.title else ''}")
    print(f"  논문 제목  : {title}")
    print(f"  저자       : {', '.join(authors)}")
    print(f"  제출일     : {detail['submitted_date']}")
    print(f"  초록       : {detail['abstract'][:100]}...")


def test_crawl_papers_live():
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out.csv")
        df, path = crawl_papers(ids=["2612.17333", "2612.17306", "2612.17333"], output=out)  # 중복 포함
        assert path == out and os.path.exists(out)
        assert df["arxiv_id"].tolist() == ["2612.17333", "2612.17306"]
        assert list(df.columns) == DETAIL_COLUMNS
        saved = pd.read_csv(out, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        assert saved["title"].tolist() == df["title"].tolist()


def test_live():
    ids = collect_arxiv_ids(LIST_URL, limit=10, fetcher=Fetcher(delay=0))  # 요청 1번
    assert len(ids) == 10, ids
    print(f"  수집한 ID: {ids}")

    papers = fetch_paper_details(ids)  # 요청 1번
    assert [p["arxiv_id"] for p in papers] == ids  # 입력 순서 유지
    for p in papers:
        assert p["title"] and p["authors"], p
        print(f"  {p['arxiv_id']}  {p['published']}  {p['title'][:60]}")


def main() -> None:
    tests = [test_parse_list_ids, test_parse_api_entries, test_save_papers_csv,
             test_papers_to_dataframe, test_read_ids_file, test_extract_paper_info, test_crawl_papers_update,
             test_build_search_query, test_search_papers, test_fetch_retries_missing, test_fetcher_backoff,
             test_crawl_papers_multi_and_search]
    if "--offline" not in sys.argv:
        tests += [test_fetch_abs_page_live, test_live, test_crawl_papers_live, test_search_live]

    failed = 0
    for test in tests:
        print(f"[실행] {test.__name__}")
        try:
            test()
            print("  통과")
        except Exception as e:
            failed += 1
            print(f"  실패: {type(e).__name__}: {e}")

    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
