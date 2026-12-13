"""🔍 논문 상세 조회: arXiv ID 하나로 상세 페이지의 모든 정보를 본다."""

import streamlit as st

from ui_common import parse_arxiv_id, render_paper_info

st.title("🔍 논문 상세 조회")
st.caption("arXiv ID나 주소를 넣으면 버전 이력, 제출자, 라이선스, DOI까지 상세 페이지의 모든 정보를 보여 줍니다. "
           "수집한 파일에 없는 논문도 조회할 수 있습니다.")

with st.form("lookup", border=False):
    c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
    raw = c1.text_input("arXiv ID 또는 URL", placeholder="예: 1706.03762, arXiv:2301.00001, https://arxiv.org/abs/2612.17333")
    go = c2.form_submit_button("조회", type="primary", width="stretch")

history: list[str] = st.session_state.setdefault("lookup_history", [])
if go:
    arxiv_id = parse_arxiv_id(raw)
    if not arxiv_id:
        st.warning("arXiv ID 형식이 아닙니다. 예: 1706.03762 또는 https://arxiv.org/abs/1706.03762")
    else:
        st.session_state["lookup_current"] = arxiv_id
        if arxiv_id in history:
            history.remove(arxiv_id)
        history.insert(0, arxiv_id)
        del history[8:]

if history:  # 최근 조회한 논문을 버튼으로 다시 열기
    cols = st.columns(len(history) + 1)
    cols[0].caption("최근 조회")
    for col, arxiv_id in zip(cols[1:], history):
        if col.button(arxiv_id, key=f"hist_{arxiv_id}", width="stretch"):
            st.session_state["lookup_current"] = arxiv_id

current = st.session_state.get("lookup_current")
if current:
    with st.container(border=True):
        render_paper_info(current)
    if st.button("🤖 이 논문 AI 요약하기"):
        st.session_state["summarize_id"] = current
        st.switch_page("views/summarize.py")
else:
    st.info("예시로 **1706.03762** (Attention Is All You Need, 7개 버전)를 조회해 보세요.")
