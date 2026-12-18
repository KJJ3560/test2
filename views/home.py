"""🏠 홈: 데이터 현황과 기능 안내."""

import streamlit as st

from ui_common import api_key_ok, category_label, files_table, paper_status, recent_papers

st.title("📄 arXiv 논문 도우미")
st.caption("arXiv 최신 논문을 모으고, 살펴보고, Gemini로 쉽게 요약합니다. 왼쪽 메뉴나 아래 카드에서 시작하세요.")

# ---------- 지금 데이터 ----------
table = files_table()
status = paper_status()
share = status["summarized"] / status["crawled"] if status["crawled"] else 0

c1, c2, c3 = st.columns(3)
c1.metric("📚 크롤링된 논문", f"{status['crawled']:,}편",
          help=f"CSV 파일 {len(table)}개를 합쳐 arXiv ID 기준으로 중복 없이 센 수")
c2.metric("✅ 요약 완료", f"{status['summarized']:,}편", help=f"크롤링된 논문의 {share:.0%}")
c3.metric("⏳ 요약 대기", f"{status['pending']:,}편",
          help="아직 Gemini 요약이 없는 논문. 🤖 AI 요약 페이지에서 요약할 수 있습니다.")
if status["crawled"]:
    st.progress(share, text=f"요약 진행률 {share:.0%}")
if not api_key_ok():
    st.warning("⚠️ GEMINI_API_KEY가 없어 AI 요약을 쓸 수 없습니다. 내 PC에서는 `.env.local`, Streamlit Cloud에서는 Settings → Secrets에 넣으세요.")

# ---------- 최근 논문 ----------
st.subheader("🆕 최근 논문")
recent = recent_papers(8)
if recent.empty:
    st.info("아직 수집한 논문이 없습니다. 📥 논문 수집에서 시작하세요.")
else:
    st.caption("모은 논문 중 제출일이 가장 최근인 8편")
    cols = st.columns(2)
    for i, (_, p) in enumerate(recent.iterrows()):
        n_authors = len([a for a in str(p["authors"]).split(",") if a.strip()])
        with cols[i % 2].container(border=True):
            st.markdown(f"**📄 [{p['title']}](https://arxiv.org/abs/{p['base']})**")
            meta = [f"📅 {p['date']:%Y-%m-%d}"]
            if p["category"]:
                meta.append(f"🏷️ {category_label(p['category'])}")
            if n_authors:
                meta.append(f"👥 저자 {n_authors}명")
            meta.append("✅ 요약됨" if p["summary"] else "⏳ 요약 대기")
            st.caption(" · ".join(meta))
            if p["summary"]:
                st.markdown(f"💡 {p['summary']}")

# ---------- 기능 카드 ----------
st.subheader("무엇을 할까요?")
cards = [
    ("views/collect.py", "📥 논문 수집", "여러 카테고리의 최신 논문, 키워드·기간 검색, arXiv ID로 논문을 모아 "
     "CSV로 저장합니다. 이미 저장된 논문은 건너뛰고, 수집이 끝나면 저자 수·키워드 통계를 보여 줍니다."),
    ("dashboard.py", "📊 대시보드", "모은 논문을 날짜·분야·저자·키워드 차트로 보고, 검색·필터로 원하는 논문을 찾습니다."),
    ("views/lookup.py", "🔍 논문 상세 조회", "arXiv ID 하나로 버전 이력, 제출자, 라이선스, DOI까지 모든 정보를 봅니다."),
    ("views/summarize.py", "🤖 AI 요약", "Gemini로 한 줄 요약·쉬운 설명·현실 적용·한계점을 만듭니다. "
     "한 편씩 또는 CSV 파일 전체를 요약할 수 있습니다."),
    ("views/data.py", "🗂️ 데이터 관리", "CSV 파일을 미리 보고 내려받거나, 키워드로 논문을 골라 새 파일로 저장합니다."),
]
cols = st.columns(3)
for i, (path, title, desc) in enumerate(cards):
    with cols[i % 3].container(border=True, height=170):
        st.page_link(path, label=f"**{title}**")
        st.caption(desc)

# ---------- 추천 순서 ----------
st.subheader("처음이라면 이 순서로")
st.markdown(
    "1. **📥 논문 수집** — 카테고리(예: cs.AI)를 고르거나 키워드·기간으로 검색하고 *수집 시작* → `paper.csv`에 저장\n"
    "2. **📊 대시보드** — 어떤 분야·키워드가 많은지 차트로 확인\n"
    "3. **🗂️ 데이터 관리** — 관심 키워드(예: agent)로 논문을 골라 새 파일로 저장\n"
    "4. **🤖 AI 요약** — 그 파일을 Gemini로 일괄 요약 → 대시보드에서 한국어 요약과 함께 보기"
)

with st.expander("📁 데이터 파일 현황"):
    st.dataframe(table, hide_index=True, width="stretch")

with st.expander("💡 알아 두면 좋은 점"):
    st.markdown(
        "- **arXiv 요청 규칙**: 목록·상세 페이지는 15초에 한 번, API는 3초에 한 번만 요청하도록 자동으로 기다립니다.\n"
        "- **Gemini 무료 등급**: 하루 500번까지 요청할 수 있습니다. 논문 한 편 요약에 보통 1~3번 요청합니다. "
        "한도를 넘으면 한국 시간 오후 5시쯤 초기화되고, 일괄 요약은 다시 실행하면 이어서 처리합니다.\n"
        "- **작업 중 다른 버튼을 누르면** 진행 중인 작업이 멈춥니다. 그때까지의 결과는 저장되어 있습니다.\n"
        "- 명령줄로도 쓸 수 있습니다: `python arxiv_crawler.py`, `python arxiv_crawler.py -q \"LLM agent\" --from 2026-12-01`, "
        "`python process_all_papers.py -i 파일.csv`"
    )
