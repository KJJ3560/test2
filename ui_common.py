"""여러 Streamlit 페이지(app.py, dashboard.py, pages/*)가 함께 쓰는 화면 도우미.

- 분야 코드 → 한국어 이름
- CSV 파일 목록·정보
- arXiv 상세 페이지 정보(get_paper_info) 보여주기
- Gemini 요약 보여주기
"""

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv

from arxiv_crawler import CRAWL_DELAY, Fetcher, base_id, get_paper_info

HERE = Path(__file__).resolve().parent
SUMMARY_COLUMNS = ["summary_one_line", "summary_easy", "real_world", "limitations"]  # process_all_papers.py와 같음

CATEGORY_NAMES = {
    "cs.AI": "인공지능", "cs.CL": "자연어 처리", "cs.LG": "머신러닝", "cs.CV": "컴퓨터 비전",
    "cs.RO": "로보틱스", "cs.HC": "인간-컴퓨터 상호작용", "cs.MA": "멀티에이전트", "cs.SE": "소프트웨어 공학",
    "cs.CY": "컴퓨터와 사회", "cs.CR": "보안·암호", "cs.IR": "정보 검색", "cs.LO": "컴퓨터 논리",
    "cs.NE": "신경·진화 컴퓨팅", "cs.DB": "데이터베이스", "cs.DC": "분산 컴퓨팅", "cs.GT": "게임 이론",
    "cs.SI": "소셜 네트워크", "cs.SD": "사운드", "cs.MM": "멀티미디어", "cs.PL": "프로그래밍 언어",
    "stat.ML": "통계적 머신러닝", "eess.SY": "시스템·제어", "eess.AS": "음성·오디오", "eess.IV": "영상 처리",
    "math.OC": "최적화·제어", "q-bio.QM": "정량 생물학", "physics.soc-ph": "사회 물리",
}


def category_label(code: str) -> str:
    name = CATEGORY_NAMES.get(code)
    return f"{code} · {name}" if name else code



# ---------- 논문 상세 정보 (arXiv 상세 페이지 /abs/<id>) ----------

ID_RE = re.compile(r"(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)")


def parse_arxiv_id(text: str) -> str:
    """'1706.03762', 'arXiv:1706.03762v7', 'https://arxiv.org/abs/1706.03762' 등에서 ID만 꺼낸다."""
    m = ID_RE.search(text.strip())
    return m.group(1) if m else ""


@st.cache_resource
def shared_fetcher() -> tuple[Fetcher, threading.Lock]:
    """모든 사용자·새로고침이 하나의 Fetcher를 써서 arXiv 요청 간격(15초)을 함께 지킨다."""
    return Fetcher(), threading.Lock()


@st.cache_data(ttl=3600, show_spinner=False)
def load_paper_info(arxiv_id: str) -> dict:
    """상세 페이지의 모든 정보. 같은 논문은 1시간 동안 다시 요청하지 않는다."""
    fetcher, lock = shared_fetcher()
    with lock:
        return get_paper_info(arxiv_id, fetcher)


def license_label(url: str) -> str:
    m = re.search(r"creativecommons\.org/(?:licenses|publicdomain)/([a-z\-]+)/([\d.]+)", url)
    if m:
        return f"CC0 {m.group(2)}" if m.group(1) == "zero" else f"CC {m.group(1).upper()} {m.group(2)}"
    if "nonexclusive-distrib" in url:
        return "arXiv 비독점 배포 라이선스"
    return url or "정보 없음"


def fmt_time(iso: str, with_time: bool = False) -> str:
    """'2017-06-12T17:57:34Z' → '2017-06-12' (with_time이면 '2017-06-12 17:57 UTC')."""
    if not iso:
        return "-"
    return f"{iso[:10]} {iso[11:16]} UTC" if with_time and len(iso) >= 16 else iso[:10]


def show_paper_info(info: dict) -> None:
    """get_paper_info() 딕셔너리를 화면에 보여준다."""
    st.markdown(f"### {info['title']}")
    st.caption(f"arXiv:{info['arxiv_id']}{info['version']} · 주 분야 {category_label(info['primary_category'])}")
    st.markdown("**저자** " + ", ".join(info["authors"]))

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("최초 제출", fmt_time(info["submitted"]))
    m2.metric("최근 수정", fmt_time(info["last_revised"]))
    m3.metric("버전", f"{len(info['versions'])}개")
    m4.metric("저자", f"{len(info['authors'])}명")

    st.markdown("**초록**")
    st.write(info["abstract"] or "_초록 없음_")

    left, right = st.columns([3, 2])
    with left:
        st.markdown("**서지 정보**")
        rows = [
            ("분야", ", ".join(map(category_label, info["categories"]))),
            ("코멘트", info["comments"]),
            ("학술지·학회", info["journal_ref"]),
            ("관련 DOI", info["doi"]),
            ("보고서 번호", info["report_number"]),
            ("MSC 분류", info["msc_classes"]),
            ("ACM 분류", info["acm_classes"]),
            ("인용 표기", info["cite_as"]),
            ("arXiv DOI", info["arxiv_doi"]),
            ("제출자", info["submitter"]),
            ("라이선스", license_label(info["license"])),
            *info.get("extra", {}).items(),
        ]
        st.dataframe(pd.DataFrame([r for r in rows if r[1]], columns=["항목", "내용"]),
                     hide_index=True, width="stretch")
    with right:
        st.markdown("**버전 이력**")
        versions = pd.DataFrame(info["versions"] or [], columns=["version", "date", "size"])
        st.dataframe(
            versions.assign(date=versions["date"].map(lambda d: fmt_time(d, with_time=True)))
                    .rename(columns={"version": "버전", "date": "제출 시각", "size": "크기"}),
            hide_index=True, width="stretch",
        )

    links = [("arXiv 페이지", info["abs_url"]), ("PDF", info["pdf_url"]),
             ("HTML", info["html_url"]), ("TeX 소스", info["source_url"])]
    links = [(label, url) for label, url in links if url]
    for col, (label, url) in zip(st.columns(len(links) + 2), links):
        col.link_button(label, url, width="stretch")

    with st.expander("원본 딕셔너리 보기 (JSON)"):
        st.json(info)
        st.download_button("⬇️ JSON 다운로드", json.dumps(info, ensure_ascii=False, indent=2).encode("utf-8"),
                           file_name=f"arxiv_{info['arxiv_id'].replace('/', '_')}.json",
                           mime="application/json", key=f"json_{info['arxiv_id']}")


def render_paper_info(arxiv_id: str) -> None:
    """상세 정보를 불러와 보여준다. 실패하면 이유를 알려준다."""
    try:
        with st.spinner(f"arXiv:{arxiv_id} 상세 페이지를 가져오는 중... (요청 간격 최대 {CRAWL_DELAY}초)"):
            info = load_paper_info(arxiv_id)
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        st.error(f"arXiv:{arxiv_id} 논문을 찾을 수 없습니다." if code == 404 else f"arXiv 응답 오류 ({code})")
        return
    except requests.RequestException as e:
        st.error(f"arXiv에 연결하지 못했습니다: {e}")
        return
    if not info["arxiv_id"] or not info["title"]:
        st.error(f"arXiv:{arxiv_id} 상세 페이지에서 논문 정보를 찾지 못했습니다.")
        return
    show_paper_info(info)


# ---------- CSV 파일 ----------

def csv_files() -> list[Path]:
    """논문 CSV 목록, 최신 파일 먼저."""
    return sorted(HERE.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)


@st.cache_data(show_spinner=False)
def csv_info(path: str, mtime: float) -> dict:
    """CSV 한 개의 요약 정보 (mtime이 바뀌면 다시 계산)."""
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    except Exception as e:  # 깨진 파일도 목록에는 보이게
        return {"rows": 0, "has_abstract": False, "summarized": 0, "ids": [], "summarized_ids": [], "error": str(e)}
    done = df["summary_one_line"] != "" if "summary_one_line" in df.columns else pd.Series(False, index=df.index)
    has_abstract = "abstract" in df.columns and bool((df["abstract"] != "").any())
    ids = df["arxiv_id"].map(base_id) if "arxiv_id" in df.columns else pd.Series("", index=df.index)
    return {"rows": len(df), "has_abstract": has_abstract, "summarized": int(done.sum()),
            "ids": [i for i in ids if i], "summarized_ids": [i for i in ids[done] if i], "error": ""}


def paper_status() -> dict:
    """모든 CSV를 합쳐 arXiv ID 기준으로 중복 없이 센 논문 수: 크롤링됨 / 요약 완료 / 요약 대기."""
    crawled, summarized = set(), set()
    for p in csv_files():
        info = csv_info(str(p), p.stat().st_mtime)
        crawled.update(info["ids"])
        summarized.update(info["summarized_ids"])
    crawled |= summarized
    return {"crawled": len(crawled), "summarized": len(summarized), "pending": len(crawled - summarized)}


def files_table() -> pd.DataFrame:
    rows = []
    for p in csv_files():
        stat = p.stat()
        info = csv_info(str(p), stat.st_mtime)
        rows.append({
            "파일": p.name,
            "논문 수": info["rows"],
            "초록": "있음" if info["has_abstract"] else "없음",
            "요약": f"{info['summarized']}/{info['rows']}" if info["summarized"] else "-",
            "크기": f"{stat.st_size / 1024:,.0f} KB",
            "수정 시각": datetime.fromtimestamp(stat.st_mtime).strftime("%m-%d %H:%M"),
        })
    return pd.DataFrame(rows, columns=["파일", "논문 수", "초록", "요약", "크기", "수정 시각"])


@st.cache_data(show_spinner=False)
def _recent_papers(signature: tuple, n: int) -> pd.DataFrame:
    """모든 CSV에서 제출일이 가장 최근인 논문 n편 (arXiv ID 중복 제거, 요약이 있는 파일의 요약을 붙임)."""
    frames, summaries = [], {}
    for path, _mtime in signature:
        try:
            df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except Exception:
            continue
        if "arxiv_id" not in df.columns or "title" not in df.columns:
            continue
        df["base"] = df["arxiv_id"].map(base_id)
        if "summary_one_line" in df.columns:
            done = df[df["summary_one_line"] != ""]
            summaries.update(zip(done["base"], done["summary_one_line"]))
        date_col = next((c for c in ("published", "submitted_date") if c in df.columns), None)
        if date_col:
            frames.append(pd.DataFrame({
                "base": df["base"], "title": df["title"], "date": pd.to_datetime(df[date_col], errors="coerce"),
                "category": df["primary_category"] if "primary_category" in df.columns else "",
                "authors": df["authors"] if "authors" in df.columns else "",
            }))
    if not frames:
        return pd.DataFrame(columns=["base", "title", "date", "category", "authors", "summary"])
    allp = pd.concat(frames).dropna(subset=["date"])
    allp = allp[allp["title"] != ""].sort_values("date", ascending=False).drop_duplicates("base")
    top = allp.head(n).copy()
    top["summary"] = top["base"].map(summaries).fillna("")
    return top


def recent_papers(n: int = 8) -> pd.DataFrame:
    return _recent_papers(tuple((str(p), p.stat().st_mtime) for p in csv_files()), n)


# ---------- Gemini 요약 보여주기 ----------

def api_key_ok() -> bool:
    load_dotenv(HERE / ".env.local")  # summarize_paper.py와 같은 파일 (이미 있는 환경 변수는 덮어쓰지 않음)
    return bool(os.getenv("GEMINI_API_KEY"))


def show_summary(result) -> None:
    """요약 딕셔너리(또는 DataFrame 행)를 보기 좋게 표시한다."""
    st.info(f"**💡 {result['summary_one_line']}**\n\n{result['summary_easy']}")
    c1, c2 = st.columns(2)
    c1.markdown("**🌍 현실 적용**\n\n" + result["real_world"])
    c2.markdown("**⚠️ 한계점**\n\n" + result["limitations"])
