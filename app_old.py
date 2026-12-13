"""arXiv 논문 수집·요약 도우미 (Streamlit UI).

실행:
    streamlit run app.py
"""

import os
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from arxiv_crawler import CRAWL_DELAY, Fetcher, crawl
from process_all_papers import SUMMARY_COLUMNS, load, summarize_all
from summarize_paper import MODEL, summarize_paper

HERE = Path(__file__).resolve().parent

CATEGORIES = {
    "cs.AI": "인공지능",
    "cs.CL": "자연어 처리",
    "cs.LG": "머신러닝",
    "cs.CV": "컴퓨터 비전",
    "cs.RO": "로보틱스",
    "cs.HC": "인간-컴퓨터 상호작용",
    "stat.ML": "통계적 머신러닝",
    "q-bio.QM": "정량 생물학",
}

st.set_page_config(page_title="arXiv 논문 요약 도우미", page_icon="📄", layout="wide")


# ---------- 공통 도우미 ----------

def csv_files() -> list[str]:
    return sorted(p.name for p in HERE.glob("*.csv"))


def read_csv(name: str) -> pd.DataFrame:
    return pd.read_csv(HERE / name, dtype={"arxiv_id": str})


def has_summary(df: pd.DataFrame) -> bool:
    return set(SUMMARY_COLUMNS) <= set(df.columns)


def show_summary(result: dict) -> None:
    """요약 딕셔너리(또는 행)를 보기 좋게 표시한다."""
    st.markdown(f"#### 💡 {result['summary_one_line']}")
    st.markdown("**쉬운 설명**")
    st.write(result["summary_easy"])
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**🌍 현실 적용**")
        st.markdown(result["real_world"])
    with col2:
        st.markdown("**⚠️ 한계점**")
        st.markdown(result["limitations"])


# ---------- 사이드바 ----------

with st.sidebar:
    st.title("📄 arXiv 요약 도우미")
    st.caption("최근 논문을 모아 한국어로 쉽게 요약합니다.")
    st.divider()
    if os.getenv("GEMINI_API_KEY"):
        st.success("Gemini API 키 확인됨")
    else:
        st.error("GEMINI_API_KEY가 없습니다. .env.local 파일을 확인하세요.")
    st.markdown(f"**요약 모델:** `{MODEL}`")
    st.divider()
    st.markdown(
        "**사용 순서**\n"
        "1. **논문 수집**: arXiv에서 최근 논문과 초록 가져오기\n"
        "2. **일괄 요약**: 수집한 논문 전체를 Gemini로 요약\n"
        "3. **결과 보기**: 요약을 검색하고 읽기, CSV 다운로드\n\n"
        "논문 한 편만 빠르게 요약하려면 **직접 요약** 탭을 쓰세요."
    )
    st.caption("작업이 진행되는 동안 다른 버튼을 누르면 작업이 중단됩니다. "
               "일괄 요약은 다시 실행하면 이어서 처리합니다.")

tab_crawl, tab_batch, tab_view, tab_single = st.tabs(["📥 논문 수집", "🤖 일괄 요약", "📚 결과 보기", "✍️ 직접 요약"])


# ---------- 1. 논문 수집 ----------

with tab_crawl:
    st.subheader("arXiv 최근 논문 수집")
    st.caption("arXiv 카테고리의 최근 5일 정도의 논문 목록을 가져옵니다.")

    col1, col2 = st.columns(2)
    with col1:
        options = list(CATEGORIES) + ["직접 입력"]
        choice = st.selectbox("카테고리", options, format_func=lambda c: f"{c} ({CATEGORIES[c]})" if c in CATEGORIES else c)
        category = st.text_input("카테고리 코드", placeholder="예: physics.optics") if choice == "직접 입력" else choice
        limit = st.number_input("가져올 논문 수", min_value=1, max_value=2000, value=10, step=5)
    with col2:
        with_abstract = st.checkbox("초록도 수집 (요약하려면 필요)", value=True)
        output_name = st.text_input("저장할 파일 이름", value="arxiv_papers.csv")
        if with_abstract:
            minutes = limit * CRAWL_DELAY / 60
            st.info(f"arXiv 규칙상 논문 1편당 {CRAWL_DELAY}초씩 기다립니다. 예상 소요 시간: 약 {minutes:.0f}분 {limit * CRAWL_DELAY % 60:.0f}초")

    if st.button("수집 시작", type="primary", disabled=not category or not output_name.endswith(".csv")):
        progress = st.progress(0.0, text="논문 목록을 가져오는 중...")

        def on_progress(done: int, total: int, message: str) -> None:
            progress.progress(done / total, text=message)

        try:
            papers = crawl(category.strip(), int(limit), with_abstract, Fetcher(), on_progress)
        except Exception as e:
            st.error(f"수집 중 오류가 났습니다: {e}")
        else:
            if not papers:
                st.warning(f"논문을 찾지 못했습니다. 카테고리 코드('{category}')를 확인하세요.")
            else:
                df = pd.DataFrame(papers)
                df.to_csv(HERE / output_name, index=False, encoding="utf-8-sig")
                progress.progress(1.0, text="완료")
                st.success(f"{len(df)}편을 `{output_name}`에 저장했습니다. **일괄 요약** 탭에서 요약하세요.")
                st.dataframe(df[["arxiv_id", "title", "authors", "list_date"]], hide_index=True, use_container_width=True)


# ---------- 2. 일괄 요약 ----------

with tab_batch:
    st.subheader("수집한 논문 전체 요약")
    candidates = [f for f in csv_files() if "abstract" in read_csv(f).columns]
    if not candidates:
        st.info("초록이 들어 있는 CSV가 없습니다. 먼저 **논문 수집** 탭에서 '초록도 수집'을 켜고 수집하세요.")
    else:
        col1, col2 = st.columns(2)
        with col1:
            default = candidates.index("arxiv_papers.csv") if "arxiv_papers.csv" in candidates else 0
            input_name = st.selectbox("요약할 CSV", candidates, index=default)
            summary_name = st.text_input("결과 파일 이름", value="papers_with_summary.csv")
        with col2:
            delay = st.slider("논문 사이 대기 시간(초)", 0.0, 10.0, 2.0, 0.5, help="API 요청 한도를 넘지 않도록 기다립니다.")

        input_df = load(HERE / input_name, HERE / summary_name)
        done = int((input_df["summary_one_line"] != "").sum())
        m1, m2, m3 = st.columns(3)
        m1.metric("전체 논문", len(input_df))
        m2.metric("이미 요약됨", done)
        m3.metric("요약할 논문", len(input_df) - done)

        if st.button("요약 시작", type="primary", disabled=done == len(input_df) or not summary_name.endswith(".csv")):
            progress = st.progress(0.0, text="요약을 시작합니다...")
            log = st.container(height=300)
            start = time.monotonic()

            def on_progress(n: int, total: int, title: str, message: str) -> None:
                progress.progress(n / total, text=f"{n}/{total}편 완료")
                icon = "❌" if message.startswith(("실패", "건너뜀")) else "✅"
                log.markdown(f"{icon} **{title}**  \n→ {message}")

            succeeded, failed = summarize_all(input_df, HERE / summary_name, delay, on_progress)
            st.success(f"성공 {succeeded}편, 실패·건너뜀 {len(failed)}편 ({time.monotonic() - start:.0f}초). "
                       f"`{summary_name}`에 저장했습니다. **결과 보기** 탭에서 확인하세요.")
            if failed:
                st.warning("실패한 논문은 **요약 시작**을 다시 누르면 재시도합니다.")
        elif done == len(input_df):
            st.success("모든 논문이 이미 요약되어 있습니다. **결과 보기** 탭에서 확인하세요.")


# ---------- 3. 결과 보기 ----------

with tab_view:
    st.subheader("요약 결과")
    summary_files = [f for f in csv_files() if has_summary(read_csv(f))]
    if not summary_files:
        st.info("요약된 CSV가 없습니다. **일괄 요약** 탭에서 먼저 요약하세요.")
    else:
        default = summary_files.index("papers_with_summary.csv") if "papers_with_summary.csv" in summary_files else 0
        view_name = st.selectbox("결과 파일", summary_files, index=default)
        df = pd.read_csv(HERE / view_name, dtype=str, keep_default_na=False)
        df = df[df["summary_one_line"] != ""]

        query = st.text_input("🔍 검색 (제목·저자·요약에서 찾기)")
        if query:
            fields = [c for c in ["title", "authors", *SUMMARY_COLUMNS] if c in df.columns]
            mask = df[fields].apply(lambda col: col.str.contains(query, case=False, regex=False)).any(axis=1)
            df = df[mask]

        st.caption(f"{len(df)}편")
        for _, row in df.iterrows():
            with st.container(border=True):
                st.markdown(f"**{row['title']}**")
                meta = [row.get("arxiv_id", ""), row.get("primary_subject", ""), row.get("submitted_date", "") or row.get("list_date", "")]
                st.caption(" · ".join(m for m in meta if m))
                st.markdown(f"💡 {row['summary_one_line']}")
                with st.expander("자세히 보기"):
                    show_summary(row)
                    st.markdown(f"**저자:** {row.get('authors', '')}")
                    if row.get("abstract"):
                        with st.popover("원문 초록"):
                            st.write(row["abstract"])
                    links = [f"[논문 페이지]({row['abs_url']})" if row.get("abs_url") else "",
                             f"[PDF]({row['pdf_url']})" if row.get("pdf_url") else ""]
                    st.markdown(" · ".join(l for l in links if l))

        st.download_button(
            "CSV 다운로드",
            df.to_csv(index=False).encode("utf-8-sig"),  # BOM 포함: 엑셀에서 한글 깨짐 방지
            file_name=f"summary_{datetime.now():%Y%m%d}.csv",
            mime="text/csv",
        )


# ---------- 4. 직접 요약 ----------

with tab_single:
    st.subheader("논문 한 편 직접 요약")
    st.caption("arXiv 밖의 논문도 제목과 초록만 붙여 넣으면 요약할 수 있습니다.")
    title = st.text_input("논문 제목")
    abstract = st.text_area("초록", height=200)
    if st.button("요약하기", type="primary", disabled=not (title.strip() and abstract.strip())):
        with st.spinner("Gemini가 요약하는 중..."):
            try:
                result = summarize_paper(title, abstract)
            except Exception as e:
                st.error(f"요약 중 오류가 났습니다: {e}")
            else:
                with st.container(border=True):
                    show_summary(result)
