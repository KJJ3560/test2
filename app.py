"""arXiv 논문 도우미 — 지금까지 만든 모든 기능을 한곳에서 쓰는 Streamlit 앱.

실행:
    streamlit run app.py

페이지:
    🏠 홈            데이터 현황과 기능 안내
    📥 논문 수집      카테고리·ID로 수집 (중복 방지), 수집 통계
    📊 대시보드       차트·목록·필터 (dashboard.py)
    🔍 논문 상세 조회  arXiv 상세 페이지의 모든 정보
    🤖 AI 요약        Gemini 한국어 쉬운 요약 (한 편 / 파일 일괄)
    🗂️ 데이터 관리    CSV 목록·미리보기·다운로드·키워드로 골라 저장
"""

import streamlit as st

from ui_common import api_key_ok

st.set_page_config(page_title="arXiv 논문 도우미", page_icon="📄", layout="wide")

PAGES = {
    "": [st.Page("views/home.py", title="홈", icon="🏠", default=True)],
    "논문 모으기": [
        st.Page("views/collect.py", title="논문 수집", icon="📥"),
        st.Page("views/lookup.py", title="논문 상세 조회", icon="🔍"),
    ],
    "살펴보기": [
        st.Page("dashboard.py", title="대시보드", icon="📊"),
        st.Page("views/summarize.py", title="AI 요약", icon="🤖"),
        st.Page("views/data.py", title="데이터 관리", icon="🗂️"),
    ],
}

page = st.navigation(PAGES)
st.session_state["in_app"] = True  # 대시보드가 통합 앱 안에서 도는지 알 수 있게

if not api_key_ok():  # 키가 있을 때는 따로 표시하지 않는다
    st.sidebar.caption("⚠️ GEMINI_API_KEY 없음 — `.env.local` 또는 Streamlit Cloud의 Secrets를 확인하세요 (AI 요약에만 필요)")

page.run()
