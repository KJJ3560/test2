"""🗂️ 데이터 관리: CSV 목록·미리보기·다운로드, 키워드로 논문을 골라 새 파일로 저장."""

import re
from pathlib import Path

import pandas as pd
import streamlit as st

from arxiv_crawler import save_papers_csv
from ui_common import HERE, files_table

st.title("🗂️ 데이터 관리")
st.caption("모아 둔 CSV 파일을 살펴보고, 내려받고, 키워드로 논문을 골라 새 파일로 저장합니다.")

table = files_table()
if table.empty:
    st.info("CSV 파일이 없습니다. 먼저 **📥 논문 수집**에서 논문을 모으세요.")
    st.stop()

st.markdown("**파일 목록** — 행을 클릭해 파일을 고르세요")
event = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                     column_config={"논문 수": st.column_config.NumberColumn(format="%d편")})
rows = event.selection.rows if event else []
name = table.iloc[rows[0]]["파일"] if rows else st.session_state.get("data_selected", table.iloc[0]["파일"])
if name not in table["파일"].values:
    name = table.iloc[0]["파일"]
st.session_state["data_selected"] = name

df = pd.read_csv(HERE / name, dtype=str, keep_default_na=False, encoding="utf-8-sig")

st.divider()
head, b1, b2 = st.columns([3, 1, 1], vertical_alignment="bottom")
head.subheader(f"`{name}` · {len(df):,}편 · 열 {len(df.columns)}개")
if b1.button("📊 대시보드에서 보기", width="stretch"):
    st.session_state["pending_file"] = name
    st.switch_page("dashboard.py")
b2.download_button("⬇️ 다운로드", df.to_csv(index=False).encode("utf-8-sig"), file_name=name,
                   mime="text/csv", width="stretch")

tab_preview, tab_filter = st.tabs(["👀 미리보기", "🔎 키워드로 골라 새 파일 만들기"])

with tab_preview:
    preferred = ["arxiv_id", "published", "submitted_date", "title", "authors", "primary_category",
                 "primary_subject", "summary_one_line"]
    default_cols = [c for c in preferred if c in df.columns][:6] or list(df.columns[:6])
    cols = st.multiselect("보여 줄 열", list(df.columns), default=default_cols)
    st.dataframe(df[cols] if cols else df, hide_index=True, width="stretch", height=420)

with tab_filter:
    fields_map = {"제목": "title", "초록": "abstract", "저자": "authors", "한 줄 요약": "summary_one_line"}
    available = [label for label, c in fields_map.items() if c in df.columns]
    c1, c2 = st.columns([2, 1])
    keyword = c1.text_input("키워드 (여러 개는 쉼표로 구분, 하나라도 들어 있으면 선택)", placeholder="예: agent, multi-agent")
    fields = c2.multiselect("찾을 곳", available, default=[f for f in ["제목"] if f in available])

    terms = [t.strip().lower() for t in keyword.split(",") if t.strip()]
    if terms and fields:
        haystack = df[[fields_map[f] for f in fields]].apply(lambda col: col.str.lower()).agg(" ".join, axis=1)
        mask = haystack.map(lambda text: any(t in text for t in terms))
        picked = df[mask]
        st.markdown(f"**{len(picked):,}편** / {len(df):,}편 ({len(picked) / max(len(df), 1):.0%})")
        if len(picked):
            show = [c for c in ["arxiv_id", "title", "primary_category"] if c in picked.columns]
            st.dataframe(picked[show], hide_index=True, width="stretch", height=260)

            slug = re.sub(r"[^\w\-]+", "_", terms[0]).strip("_") or "filtered"
            out = st.text_input("저장할 파일 이름", value=f"{Path(name).stem}_{slug}.csv", key=f"out_{name}_{slug}")
            out_ok = bool(re.fullmatch(r"[\w.\-]+\.csv", out)) and out != name
            if not out_ok:
                st.error("파일 이름은 영문·숫자·`_` `-` `.`만 쓰고 `.csv`로 끝나야 하며, 원본과 달라야 합니다.")
            elif (HERE / out).exists():
                st.warning(f"`{out}`이 이미 있습니다. 저장하면 덮어씁니다.")
            if st.button("💾 새 파일로 저장", type="primary", disabled=not out_ok):
                save_papers_csv(picked, str(HERE / out))
                st.success(f"`{out}`에 {len(picked):,}편을 저장했습니다. **🤖 AI 요약**에서 이 파일을 요약할 수 있습니다.")
    elif not fields:
        st.info("찾을 곳을 하나 이상 고르세요.")
