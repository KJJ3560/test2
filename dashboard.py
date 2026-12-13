"""arXiv 논문 대시보드 (Streamlit).

수집한 논문 CSV를 불러와 날짜별 논문 수, 분야, 저자, 제목 키워드를 살펴보고
논문 목록을 검색·필터링한다. 사이드바에서 새 목록을 바로 수집할 수도 있다.
논문을 고르거나 ID를 입력하면 arXiv 상세 페이지의 모든 정보(버전 이력, 라이선스 등)를 보여준다.

실행:
    streamlit run dashboard.py
"""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from arxiv_crawler import collect_arxiv_ids, fetch_paper_details, save_papers_csv
from ui_common import (HERE, SUMMARY_COLUMNS, category_label, csv_files, parse_arxiv_id,
                       render_paper_info)

DEFAULT_URL = "https://arxiv.org/list/cs.AI/recent"
ACCENT = "#257de0"                 # 단일 계열 막대 색 (모든 차트 공통)
GRID = "rgba(128,128,128,0.18)"    # 밝은/어두운 테마 모두에서 은은한 격자선
TOP_N = 15


STOPWORDS = set("""
a an the of for and or in on at to with without from by via into onto over under as is are be
its their our we towards toward using use based through across beyond between within than vs
can do does how what when why which while not no new large small more less via-a
""".split())

st.set_page_config(page_title="arXiv 논문 대시보드", page_icon="📊", layout="wide")


# ---------- 데이터 불러오기 ----------

CODE_RE = re.compile(r"\(([a-z\-]+(?:\.[A-Za-z\-]+)?)\)")


def split_categories(value: str) -> list[str]:
    """'cs.AI, cs.LG'(상세 수집 형식)와 'Artificial Intelligence (cs.AI); ...'(목록 수집 형식)를 모두 처리."""
    if not value:
        return []
    codes = CODE_RE.findall(value)
    return codes or [c.strip() for c in value.split(",") if c.strip()]


def pick(raw: pd.DataFrame, *names: str) -> pd.Series:
    """여러 후보 열 중 처음 있는 열을 돌려준다. 하나도 없으면 빈 문자열."""
    for name in names:
        if name in raw.columns:
            return raw[name].fillna("").astype(str)
    return pd.Series("", index=raw.index)


def normalize(raw: pd.DataFrame) -> pd.DataFrame:
    """크롤러의 두 CSV 형식(상세/목록)을 대시보드용 한 형식으로 맞춘다."""
    df = pd.DataFrame(index=raw.index)
    df["arxiv_id"] = pick(raw, "arxiv_id")
    df["title"] = pick(raw, "title")
    df["authors"] = pick(raw, "authors").map(lambda s: [a.strip() for a in s.split(",") if a.strip()])
    df["abstract"] = pick(raw, "abstract")
    df["comments"] = pick(raw, "comments")
    df["categories"] = pick(raw, "categories", "subjects").map(split_categories)
    primary = pick(raw, "primary_category", "primary_subject").map(split_categories)
    df["primary"] = [p[0] if p else (c[0] if c else "") for p, c in zip(primary, df["categories"])]

    date = pd.to_datetime(pick(raw, "published", "submitted_date"), errors="coerce")
    if date.isna().all() and "list_date" in raw.columns:  # 초록 없이 목록만 수집한 파일
        date = pd.to_datetime(raw["list_date"], format="%a, %d %b %Y", errors="coerce")
    df["date"] = date.dt.normalize()

    df["n_authors"] = df["authors"].map(len)
    df["abs_url"] = pick(raw, "abs_url").where(lambda s: s != "", "https://arxiv.org/abs/" + df["arxiv_id"])
    df["pdf_url"] = pick(raw, "pdf_url").where(lambda s: s != "", "https://arxiv.org/pdf/" + df["arxiv_id"])
    for col in SUMMARY_COLUMNS:  # process_all_papers.py가 만든 Gemini 요약 (없으면 빈 문자열)
        df[col] = pick(raw, col)
    return df.drop_duplicates("arxiv_id").reset_index(drop=True)


@st.cache_data(show_spinner="CSV 불러오는 중...")
def load(path: str, mtime: float) -> pd.DataFrame:  # mtime: 파일이 바뀌면 캐시를 새로 만든다
    return normalize(pd.read_csv(path, dtype=str, keep_default_na=False))



# ---------- 차트 ----------

def style(fig: go.Figure, height: int, x_title: str = "", y_title: str = "") -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=8, r=16, t=8, b=8), showlegend=False,
        bargap=0.25, hoverlabel=dict(font_size=13),
    )
    fig.update_xaxes(title=x_title, gridcolor=GRID, zeroline=False)
    fig.update_yaxes(title=y_title, gridcolor=GRID, zeroline=False)
    return fig


def hbar(counts: pd.Series, x_title: str) -> go.Figure:
    """상위 항목 가로 막대 (큰 값이 위)."""
    counts = counts.sort_values()
    fig = go.Figure(go.Bar(
        x=counts.values, y=counts.index, orientation="h",
        marker=dict(color=ACCENT, cornerradius=4),
        hovertemplate="%{y}<br>%{x:,}편<extra></extra>",
    ))
    style(fig, height=max(280, 26 * len(counts) + 40), x_title=x_title)
    fig.update_yaxes(showgrid=False, ticksuffix="  ")
    return fig


DAILY_WINDOW = 14  # 날짜 차트에 보여줄 최근 일수


def daily_counts(df: pd.DataFrame) -> tuple[pd.Series, int]:
    """최근 DAILY_WINDOW일의 날짜별 논문 수와, 그보다 오래된(차트에서 뺀) 논문 수를 돌려준다.

    /recent 목록에는 예전에 제출됐다가 교차 등록·개정된 논문도 섞여 있어
    전체 기간을 그리면 막대가 몇 달에 걸쳐 흩어진다.
    """
    dates = df["date"].dropna()
    start = dates.max() - pd.Timedelta(days=DAILY_WINDOW - 1)
    recent = dates[dates >= start]
    daily = recent.value_counts().reindex(pd.date_range(start, dates.max()), fill_value=0)
    return daily, len(dates) - len(recent)


def daily_chart(daily: pd.Series) -> go.Figure:
    fig = go.Figure(go.Bar(
        x=daily.index, y=daily.values,
        marker=dict(color=ACCENT, cornerradius=4),
        hovertemplate="%{x|%Y-%m-%d (%a)}<br>%{y:,}편<extra></extra>",
    ))
    style(fig, height=300, y_title="논문 수")
    fig.update_xaxes(showgrid=False, tickformat="%m/%d", dtick="D1")
    return fig


def author_count_chart(df: pd.DataFrame, cap: int = 15) -> go.Figure:
    counts = df["n_authors"].clip(upper=cap).value_counts().sort_index()
    labels = [f"{n}+" if n == cap else str(n) for n in counts.index]
    fig = go.Figure(go.Bar(
        x=labels, y=counts.values,
        marker=dict(color=ACCENT, cornerradius=4),
        hovertemplate="저자 %{x}명<br>%{y:,}편<extra></extra>",
    ))
    style(fig, height=320, x_title="논문당 저자 수", y_title="논문 수")
    fig.update_xaxes(showgrid=False, type="category")
    return fig


def title_keywords(titles: pd.Series) -> pd.Series:
    words = Counter()
    for title in titles:
        tokens = re.findall(r"[a-z][a-z0-9\-]+", title.lower())
        words.update({t for t in tokens if t not in STOPWORDS and len(t) > 2})  # 한 제목에서 한 번만 센다
    return pd.Series(dict(words.most_common(TOP_N)), dtype=int)


def show_chart(fig: go.Figure) -> None:
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})


# ---------- 사이드바: 데이터 선택·수집 ----------

with st.sidebar:
    st.title("📊 arXiv 대시보드")

    # 통합 앱(app.py)에서는 📥 논문 수집 페이지가 있으니 숨기고, dashboard.py 단독 실행 때만 보여 준다
    in_app = st.session_state.get("in_app", False)
    if not in_app:
        with st.expander("🔄 새로 수집하기"):
            url = st.text_input("목록 페이지 URL", DEFAULT_URL)
            limit = st.number_input("최대 논문 수 (0 = 전체)", min_value=0, value=0, step=100)
            if st.button("수집 시작", type="primary", width="stretch"):
                m = re.search(r"/list/([^/?#]+)", url)
                if not m:
                    st.error("arXiv 목록 페이지 URL을 입력하세요. 예: " + DEFAULT_URL)
                else:
                    with st.status("수집 중...", expanded=True) as status:
                        st.write("목록 페이지에서 arXiv ID 수집")
                        ids = collect_arxiv_ids(url, limit=int(limit) or None)
                        st.write(f"ID {len(ids):,}개 → 상세 정보 수집 (100편씩, 3초 간격)")
                        bar = st.progress(0.0)
                        papers = fetch_paper_details(
                            ids, on_progress=lambda done, total, msg: bar.progress(done / max(total, 1), text=msg))
                        path = HERE / f"arxiv_{m.group(1)}_details_{datetime.now():%Y%m%d_%H%M}.csv"
                        save_papers_csv(papers, str(path))
                        status.update(label=f"{len(papers):,}편 저장 완료", state="complete")
                    st.session_state["pending_file"] = path.name
                    st.rerun()

    files = csv_files()
    if not files:
        st.info("논문 CSV가 없습니다. " + ("📥 논문 수집 페이지에서" if in_app else "위의 '새로 수집하기'로") + " 먼저 수집하세요.")
        st.stop()

    names = [p.name for p in files]
    if st.session_state.get("pending_file") in names:  # 방금 수집한 파일을 자동 선택
        st.session_state["data_file"] = st.session_state.pop("pending_file")
    elif "data_file" not in st.session_state and st.query_params.get("file") in names:
        st.session_state["data_file"] = st.query_params["file"]  # 주소로 파일 지정: ?file=paper.csv
    file_name = st.selectbox("데이터 파일", names, key="data_file")
    st.query_params["file"] = file_name  # 지금 보는 파일을 주소에 남겨 북마크·공유할 수 있게

df_all = load(str(HERE / file_name), (HERE / file_name).stat().st_mtime)
if df_all.empty:
    st.warning("이 파일에는 논문이 없습니다.")
    st.stop()

# ---------- 사이드바: 필터 ----------

with st.sidebar:
    st.divider()
    st.subheader("필터")
    query = st.text_input("검색어", placeholder="제목·초록·저자에서 찾기")

    all_cats = Counter(c for cats in df_all["categories"] for c in cats)
    cat_options = [c for c, _ in all_cats.most_common()]
    chosen_cats = st.multiselect("분야 (하나라도 포함)", cat_options, format_func=category_label)

    dates = df_all["date"].dropna()
    date_range = None
    if not dates.empty and dates.min() < dates.max():
        date_range = st.date_input("제출일", (dates.min().date(), dates.max().date()),
                                   min_value=dates.min().date(), max_value=dates.max().date())

df = df_all
if query:
    q = query.lower()
    haystack = (df["title"] + " " + df["abstract"] + " " + df["authors"].map(", ".join) + " "
                + df["summary_one_line"] + " " + df["summary_easy"]).str.lower()  # 한국어 요약으로도 검색
    df = df[haystack.str.contains(q, regex=False)]
if chosen_cats:
    # astype(bool): 결과가 비면 map이 object 타입을 돌려 '열 선택'으로 해석되는 것을 막는다
    df = df[df["categories"].map(lambda cats: any(c in chosen_cats for c in cats)).astype(bool)]
if isinstance(date_range, tuple) and len(date_range) == 2:  # 날짜 하나만 고른 중간 상태는 무시
    start, end = (pd.Timestamp(d) for d in date_range)
    df = df[df["date"].between(start, end) | df["date"].isna()]

# ---------- 본문 ----------

st.title("arXiv 논문 대시보드")
st.caption(f"`{file_name}` · 전체 {len(df_all):,}편 중 {len(df):,}편 표시")

if df.empty:
    st.warning("조건에 맞는 논문이 없습니다. 필터를 바꿔 보세요.")
    st.stop()

unique_authors = len({a for authors in df["authors"] for a in authors})
k1, k2, k3, k4 = st.columns(4)
k1.metric("논문 수", f"{len(df):,}편")
k2.metric("고유 저자 수", f"{unique_authors:,}명")
k3.metric("논문당 평균 저자", f"{df['n_authors'].mean():.1f}명")
k4.metric("교차 등록 비율", f"{(df['categories'].map(len) > 1).mean():.0%}",
          help="두 개 이상의 분야에 함께 등록된 논문 비율")

tab_overview, tab_list, tab_detail = st.tabs(["📈 개요", "📄 논문 목록", "🔍 논문 상세 조회"])

with tab_overview:
    if df["date"].notna().any():
        daily, older = daily_counts(df)
        st.subheader("날짜별 논문 수 (최초 제출일 기준)")
        if older:
            st.caption(f"최근 {DAILY_WINDOW}일만 표시. 그 이전에 제출됐다가 교차 등록·개정으로 "
                       f"목록에 오른 {older:,}편은 차트에서 뺐습니다.")
        show_chart(daily_chart(daily))

    left, right = st.columns(2)
    with left:
        st.subheader(f"분야 Top {TOP_N}")
        cat_counts = pd.Series(Counter(c for cs in df["categories"] for c in cs))
        everywhere = cat_counts[cat_counts == len(df)].index.tolist()  # 모든 논문에 있는 분야는 비교 의미가 없다
        note = f" · 모든 논문에 있는 {', '.join(everywhere)} 제외" if everywhere and len(cat_counts) > len(everywhere) else ""
        st.caption("교차 등록 포함, 논문이 등록된 모든 분야 기준" + note)
        if note:
            cat_counts = cat_counts.drop(everywhere)
        show_chart(hbar(cat_counts.nlargest(TOP_N).rename(index=category_label), "논문 수"))
    with right:
        st.subheader(f"제목 키워드 Top {TOP_N}")
        st.caption("불용어를 뺀 단어, 한 제목당 한 번씩 셈")
        show_chart(hbar(title_keywords(df["title"]), "논문 수"))

    left, right = st.columns(2)
    with left:
        st.subheader(f"논문을 많이 낸 저자 Top {TOP_N}")
        authors = pd.Series(Counter(a for au in df["authors"] for a in au)).nlargest(TOP_N)
        show_chart(hbar(authors, "논문 수"))
    with right:
        st.subheader("논문당 저자 수 분포")
        show_chart(author_count_chart(df))

with tab_list:
    table = df.sort_values("date", ascending=False, na_position="last").reset_index(drop=True)
    view = pd.DataFrame({
        "제출일": table["date"].dt.date,
        "제목": table["title"],
        "저자": table["authors"].map(lambda a: ", ".join(a[:3]) + (f" 외 {len(a) - 3}명" if len(a) > 3 else "")),
        "주 분야": table["primary"],
        **({"한 줄 요약": table["summary_one_line"]} if table["summary_one_line"].ne("").any() else {}),
        "arXiv": table["abs_url"],
    })
    st.caption("행을 클릭하면 아래에 초록과 상세 정보가 나옵니다.")
    event = st.dataframe(
        view, hide_index=True, width="stretch", height=420,
        on_select="rerun", selection_mode="single-row",
        column_config={
            "제목": st.column_config.TextColumn(width="large"),
            "arXiv": st.column_config.LinkColumn(display_text=r"abs/(.+)$"),
        },
    )

    rows = event.selection.rows if event else []
    if rows:
        p = table.iloc[rows[0]]
        with st.container(border=True):
            st.markdown(f"### {p['title']}")
            date_text = p["date"].strftime("%Y-%m-%d") if pd.notna(p["date"]) else "날짜 정보 없음"
            st.caption(f"{p['arxiv_id']} · {date_text} · " + ", ".join(map(category_label, p["categories"])))
            st.markdown("**저자** " + ", ".join(p["authors"]))
            if p["comments"]:
                st.markdown(f"**코멘트** {p['comments']}")
            if p["summary_one_line"]:
                st.info(f"**💡 {p['summary_one_line']}**\n\n{p['summary_easy']}")
                s1, s2 = st.columns(2)
                s1.markdown("**🌍 현실 적용**\n\n" + p["real_world"])
                s2.markdown("**⚠️ 한계점**\n\n" + p["limitations"])
            with st.expander("초록 (원문)", expanded=not p["summary_one_line"]):
                st.write(p["abstract"] or f"_이 파일에는 초록이 없습니다. {'📥 논문 수집 페이지' if in_app else '새로 수집하기'}로 상세 정보를 수집하세요._")
            c1, c2, c3, _ = st.columns([1, 1, 2, 2])
            c1.link_button("arXiv 페이지", p["abs_url"], width="stretch")
            c2.link_button("PDF", p["pdf_url"], width="stretch")
            if c3.button("🔍 arXiv 상세 정보 불러오기", key=f"detail_{p['arxiv_id']}", width="stretch",
                         help="arXiv 상세 페이지에서 버전 이력·제출자·라이선스 등 모든 정보를 가져옵니다"):
                st.session_state["list_detail_id"] = p["arxiv_id"]

        if st.session_state.get("list_detail_id") == p["arxiv_id"]:
            with st.container(border=True):
                render_paper_info(p["arxiv_id"])

    export = table.assign(
        authors=table["authors"].map(", ".join),
        categories=table["categories"].map(", ".join),
        date=table["date"].dt.strftime("%Y-%m-%d"),
    ).drop(columns=["n_authors"])
    st.download_button(
        "⬇️ 필터한 결과 CSV 다운로드",
        export.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"filtered_{Path(file_name).stem}.csv", mime="text/csv",
    )

with tab_detail:
    st.caption("arXiv ID나 주소를 넣으면 상세 페이지에서 버전 이력, 제출자, 라이선스까지 모든 정보를 가져옵니다. "
               "수집한 파일에 없는 논문도 조회할 수 있습니다.")
    with st.form("lookup_form", border=False):
        c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
        raw_id = c1.text_input("arXiv ID 또는 URL", placeholder="예: 1706.03762, arXiv:2301.00001, https://arxiv.org/abs/2612.17333")
        submitted = c2.form_submit_button("조회", type="primary", width="stretch")
    if submitted:
        lookup_id = parse_arxiv_id(raw_id)
        if lookup_id:
            st.session_state["lookup_id"] = lookup_id
        else:
            st.warning("arXiv ID 형식이 아닙니다. 예: 1706.03762 또는 https://arxiv.org/abs/1706.03762")
    if st.session_state.get("lookup_id"):
        render_paper_info(st.session_state["lookup_id"])
