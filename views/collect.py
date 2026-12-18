"""📥 논문 수집: 카테고리 최신 논문 또는 arXiv ID로 수집 (중복 방지) + 수집 통계."""

import re
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from arxiv_crawler import (API_BATCH, API_DELAY, SEARCH_MAX, SEARCH_PAGE, build_search_query, crawl_papers,
                           load_existing, split_sources)
from crawl_latest import keywords
from ui_common import CATEGORY_NAMES, HERE, ID_RE, category_label

st.title("📥 논문 수집")
st.caption("arXiv에서 논문 정보(제목·저자·초록·분야 등)를 모아 CSV로 저장합니다. "
           "이미 저장된 논문은 건너뛰고 새 논문만 추가합니다.")

PRESETS = ["cs.AI", "cs.CL", "cs.LG", "cs.CV", "cs.RO", "cs.HC", "cs.MA", "cs.SE", "cs.CR", "stat.ML"]

# ---------- 입력 ----------
MODES = ["카테고리의 최신 논문", "키워드·기간 검색", "arXiv ID 직접 입력"]
mode = st.radio("무엇을 모을까요?", MODES, horizontal=True)


def pick_categories(label: str, default: list[str], key: str) -> list[str]:
    """프리셋 여러 개 선택 + 직접 입력한 코드(쉼표 구분)를 합친다."""
    chosen = st.multiselect(label, PRESETS, default=default, key=key,
                            format_func=lambda c: category_label(c) if c in CATEGORY_NAMES else c)
    extra = st.text_input("다른 카테고리 (선택, 쉼표로 구분)", key=f"{key}_extra",
                          placeholder="예: physics.optics, math.OC" + (" 또는 목록 URL" if key == "list" else ""))
    return list(dict.fromkeys(chosen + split_sources(extra)))


query, sort, ids = None, "submitted", None
query_error = ""
left, right = st.columns(2)
with left:
    if mode == MODES[0]:
        cats = pick_categories("카테고리 (여러 개 가능)", ["cs.AI"], key="list")
        source = ",".join(cats)
        limit = st.number_input("카테고리마다 가져올 논문 수 (0 = 목록 전체, 최근 5일 정도)",
                                min_value=0, value=0, step=10,
                                help="최신 논문부터 셉니다. cs.AI는 전체가 약 1,600편입니다. "
                                     "여러 카테고리에 함께 올라온 논문은 한 번만 저장합니다.")
    elif mode == MODES[1]:
        kw = st.text_input("키워드 (쉼표로 여러 개, 제목·초록에서 찾음)", placeholder="예: LLM agent, tool use",
                           help="`ti:`, `au:`, `abs:`, `cat:` 같은 arXiv 검색식을 그대로 써도 됩니다. "
                                "예: `ti:transformer AND au:vaswani`")
        match_all = st.radio("키워드 조건", ["하나라도 포함", "모두 포함"], horizontal=True) == "모두 포함"
        cats = pick_categories("카테고리로 좁히기 (비우면 전체 분야)", [], key="search")
        today = date.today()
        period = st.date_input("제출일 범위 (선택)", value=(today - timedelta(days=7), today),
                               max_value=today, help="비우면 기간 제한 없이 찾습니다.")
        date_from, date_to = (list(period) + [None, None])[:2] if isinstance(period, (tuple, list)) else (period, None)
        sort = st.selectbox("정렬", ["submitted", "relevance", "updated"],
                            format_func={"submitted": "최신 제출순", "relevance": "관련도순",
                                         "updated": "최근 수정순"}.get)
        limit = st.number_input("가져올 최대 논문 수", min_value=1, max_value=SEARCH_MAX, value=200, step=50,
                                help=f"검색 결과는 {SEARCH_PAGE}편씩 {API_DELAY}초 간격으로 받습니다. "
                                     "검색 결과에 상세 정보가 들어 있어 따로 상세 조회를 하지 않습니다.")
        try:
            query = build_search_query(kw, cats, date_from, date_to, match_all=match_all)
            st.caption(f"검색식: `{query}`")
        except ValueError as e:
            query_error = str(e)
            st.warning(query_error)
        source = "search"
    else:
        raw = st.text_area("arXiv ID (여러 개는 줄바꿈·쉼표로 구분)", height=130,
                           placeholder="1706.03762\narXiv:2301.00001\nhttps://arxiv.org/abs/2612.17333")
        ids = list(dict.fromkeys(m.group(1) for m in ID_RE.finditer(raw)))
        st.caption(f"인식한 ID {len(ids)}개" + (f": {', '.join(ids[:8])}{' …' if len(ids) > 8 else ''}" if ids else ""))
        source, limit = "ids", 0

with right:
    output = st.text_input("저장할 파일", value="paper.csv")
    update = st.checkbox("기존 파일에 새 논문만 추가 (중복 방지)", value=True,
                         help="끄면 기존 파일을 지우고 처음부터 다시 모읍니다.")
    out_ok = bool(re.fullmatch(r"[\w.\-]+\.csv", output))
    if not out_ok:
        st.error("파일 이름은 영문·숫자·`_` `-` `.`만 쓰고 `.csv`로 끝나야 합니다.")
    elif (HERE / output).exists():
        try:
            n = len(load_existing(str(HERE / output)))
            st.info(f"`{output}`에 이미 {n:,}편이 있습니다. "
                    + ("새 논문만 크롤링해 위에 추가합니다." if update else "⚠️ 전부 새로 받아 **덮어씁니다**."))
        except ValueError as e:
            st.error(str(e))
            out_ok = False
    else:
        st.info(f"`{output}` 파일을 새로 만듭니다.")
    st.caption(f"arXiv 규칙에 맞춰 목록 페이지는 15초, API는 {API_DELAY}초 간격으로 요청합니다. "
               f"상세 정보는 {API_BATCH}편씩 묶어 가져오므로 1,600편도 1분 안팎입니다.")

if mode == MODES[1]:
    ready = out_ok and query is not None
elif ids is None:
    ready = out_ok and bool(source.strip())
else:
    ready = out_ok and bool(ids)
start = st.button("수집 시작", type="primary", disabled=not ready)

# ---------- 실행 ----------
if start:
    with st.status("수집 중...", expanded=True) as status:
        if query:
            step1 = "arXiv 검색으로 논문 수집 (상세 정보 포함)"
        elif ids is None:
            step1 = f"목록 페이지에서 최신 논문 ID 수집 ({source})"
        else:
            step1 = f"입력한 ID {len(ids)}개 확인"
        st.write("① " + step1 + (" → 기존 파일과 비교해 새 논문만 고르기" if update else ""))
        stage = "검색 결과 수집" if query else "상세 정보 크롤링"
        bar = st.progress(0.0, text=f"{stage} 대기 중")

        def on_progress(done: int, total: int, msg: str) -> None:
            bar.progress(min(done / max(total, 1), 1.0), text=f"② {stage} {done}/{total}편")

        try:
            df, path = crawl_papers(ids=ids, source=source.strip(), limit=int(limit) or None,
                                    output=str(HERE / output), update=update, on_progress=on_progress,
                                    query=query, sort=sort)
        except Exception as e:
            status.update(label="수집 실패", state="error")
            st.error(f"수집 중 오류가 났습니다: {e}")
            st.stop()
        new_ids = df.attrs.get("new_ids", [])
        bar.progress(1.0, text=f"② {stage} 완료")
        st.write(f"③ 저장: `{output}` (전체 {len(df):,}편)" if new_ids else "③ 새 논문이 없어 파일을 그대로 두었습니다.")
        status.update(label=f"완료: 새 논문 {len(new_ids):,}편 추가, 전체 {len(df):,}편", state="complete")
    st.session_state["collect_result"] = {"output": output, "new_ids": new_ids, "total": len(df)}

# ---------- 결과와 통계 ----------
result = st.session_state.get("collect_result")
if result and (HERE / result["output"]).exists():
    df = load_existing(str(HERE / result["output"]))
    new = df[df["arxiv_id"].isin(result["new_ids"])]

    st.divider()
    head, button = st.columns([4, 1], vertical_alignment="bottom")
    head.subheader(f"수집 결과 · `{result['output']}`")
    if button.button("📊 대시보드에서 보기", width="stretch"):
        st.session_state["pending_file"] = result["output"]
        st.switch_page("dashboard.py")

    if not result["new_ids"]:
        st.info("이번에 새로 추가된 논문은 없습니다. 아래 통계는 파일 전체 기준입니다.")

    def col(data: pd.DataFrame, name: str) -> pd.Series:
        """열이 없는 예전 형식 파일도 다룰 수 있게, 없으면 빈 문자열."""
        return data[name] if name in data.columns else pd.Series("", index=data.index)

    scopes = ([("이번에 추가한 논문", new)] if len(new) else []) + [("파일 전체", df)]
    for tab, (label, data) in zip(st.tabs([f"{label} ({len(data):,}편)" for label, data in scopes]), scopes):
        with tab:
            n_authors = col(data, "authors").map(lambda s: len([a for a in str(s).split(",") if a.strip()]))
            m1, m2, m3 = st.columns(3)
            m1.metric("총 논문 수", f"{len(data):,}편")
            m2.metric("논문당 평균 저자 수", f"{n_authors.mean():.1f}명",
                      help=f"최소 {n_authors.min()}명, 최대 {n_authors.max()}명")
            primary = col(data, "primary_category").replace("", pd.NA).dropna().value_counts()
            m3.metric("가장 많은 주 분야", category_label(primary.index[0]) if len(primary) else "-",
                      help=f"{primary.iloc[0]:,}편" if len(primary) else None)

            kw_col, list_col = st.columns([1, 2])
            with kw_col:
                st.markdown("**가장 많이 나온 키워드 Top 10**")
                st.caption("제목·초록 기준, 그 단어가 나온 논문 수")
                kw = pd.DataFrame(keywords(col(data, "title") + " " + col(data, "abstract"), 10),
                                  columns=["키워드", "논문 수"])
                st.dataframe(kw, hide_index=True, width="stretch", column_config={
                    "논문 수": st.column_config.ProgressColumn(format="%d편", min_value=0,
                                                              max_value=int(kw["논문 수"].max()) if len(kw) else 1)})
            with list_col:
                st.markdown("**논문 목록**")
                st.dataframe(
                    pd.DataFrame({"arXiv ID": col(data, "arxiv_id"), "제출일": col(data, "published"),
                                  "제목": col(data, "title"), "저자 수": n_authors,
                                  "주 분야": col(data, "primary_category")}),
                    hide_index=True, width="stretch", height=380,
                )
