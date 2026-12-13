"""🤖 AI 요약: Gemini로 한국어 쉬운 요약 (한 편 / CSV 파일 일괄)."""

import re
import time
from pathlib import Path

import streamlit as st

from arxiv_crawler import fetch_paper_details
from process_all_papers import load, summarize_all
from summarize_paper import MODEL, summarize_paper
from ui_common import HERE, api_key_ok, csv_files, csv_info, parse_arxiv_id, show_summary

FREE_DAILY_LIMIT = 500  # Gemini 무료 등급 하루 요청 수


class DailyQuotaExceeded(Exception):
    """하루 요청 한도를 넘으면 남은 논문도 모두 실패하므로 일괄 요약을 바로 멈춘다."""


def is_daily_quota(message: str) -> bool:
    return "RESOURCE_EXHAUSTED" in message and ("PerDay" in message or "per day" in message)


st.title("🤖 AI 요약")
st.caption(f"Gemini(`{MODEL}`)가 논문을 한국어로 쉽게 요약합니다: 한 줄 요약(20자 이내) · 쉬운 설명(중학생 수준) · "
           "현실 적용 · 한계점")
if not api_key_ok():
    st.error("GEMINI_API_KEY가 없습니다. 내 PC에서는 `.env.local`에 `GEMINI_API_KEY=...`, Streamlit Cloud에서는 Settings → Secrets에 `GEMINI_API_KEY = '...'`를 넣고 앱을 다시 실행하세요.")
    st.stop()

tab_one, tab_batch = st.tabs(["✍️ 한 편 요약", "📚 파일 일괄 요약"])

# ---------- 한 편 요약 ----------
with tab_one:
    how = st.radio("요약할 논문", ["arXiv ID로", "제목·초록 붙여넣기"], horizontal=True,
                   help="arXiv 밖의 논문은 제목과 초록을 붙여 넣으세요.")
    title = abstract = ""
    if how == "arXiv ID로":
        raw = st.text_input("arXiv ID 또는 URL", value=st.session_state.pop("summarize_id", ""),
                            placeholder="예: 1706.03762")
        arxiv_id = parse_arxiv_id(raw)
        if raw and not arxiv_id:
            st.warning("arXiv ID 형식이 아닙니다.")
    else:
        arxiv_id = ""
        title = st.text_input("논문 제목")
        abstract = st.text_area("초록", height=180)

    ready = bool(arxiv_id) or bool(title.strip() and abstract.strip())
    if st.button("요약하기", type="primary", disabled=not ready):
        try:
            if arxiv_id:
                with st.spinner(f"arXiv:{arxiv_id} 제목·초록 가져오는 중..."):
                    found = fetch_paper_details([arxiv_id])
                if not found:
                    st.error(f"arXiv:{arxiv_id} 논문을 찾지 못했습니다.")
                    st.stop()
                title, abstract = found[0]["title"], found[0]["abstract"]
            with st.spinner("Gemini가 요약하는 중... (보통 5~15초)"):
                result = summarize_paper(title, abstract)
        except Exception as e:
            st.error("하루 무료 한도(500번)를 다 썼습니다. 한국 시간 오후 5시쯤 초기화됩니다."
                     if is_daily_quota(str(e)) else f"요약 중 오류가 났습니다: {e}")
        else:
            st.session_state["single_result"] = {"title": title, "abstract": abstract, "id": arxiv_id, **result}

    res = st.session_state.get("single_result")
    if res:
        with st.container(border=True):
            st.markdown(f"#### {res['title']}")
            if res["id"]:
                st.caption(f"arXiv:{res['id']} · https://arxiv.org/abs/{res['id']}")
            show_summary(res)
            with st.expander("초록 (원문)"):
                st.write(res["abstract"])

# ---------- 파일 일괄 요약 ----------
with tab_batch:
    files = [p for p in csv_files() if csv_info(str(p), p.stat().st_mtime)["has_abstract"]]
    if not files:
        st.info("초록이 들어 있는 CSV가 없습니다. 먼저 **📥 논문 수집**에서 논문을 모으세요.")
        st.stop()

    names = [p.name for p in files]
    c1, c2 = st.columns(2)
    with c1:
        # 요약 결과 파일(…_summary.csv)이 아닌 원본을 기본으로
        default = next((i for i, n in enumerate(names) if not n.endswith("_summary.csv") and "summary" not in n), 0)
        input_name = st.selectbox("요약할 CSV", names, index=default)
        stem = Path(input_name).stem
        default_out = input_name if stem.endswith("_summary") else f"{stem}_summary.csv"
        output_name = st.text_input("결과 파일", value=default_out, key=f"out_{input_name}",
                                    help="결과 파일이 이미 있으면 요약된 논문은 건너뛰고 이어서 처리합니다.")
    with c2:
        delay = st.slider("논문 사이 대기 시간(초)", 0.0, 10.0, 2.0, 0.5, help="분당 요청 한도를 넘지 않도록 기다립니다.")

    out_ok = bool(re.fullmatch(r"[\w.\-]+\.csv", output_name))
    if not out_ok:
        st.error("결과 파일 이름은 영문·숫자·`_` `-` `.`만 쓰고 `.csv`로 끝나야 합니다.")
        st.stop()

    df = load(HERE / input_name, HERE / output_name)
    done = int((df["summary_one_line"] != "").sum())
    todo = len(df) - done
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("📚 전체 논문", f"{len(df):,}편")
    m2.metric("✅ 요약 완료", f"{done:,}편")
    m3.metric("⏳ 요약 대기", f"{todo:,}편")
    m4.metric("⏱️ 예상 시간", f"약 {todo * (delay + 6) / 60:.0f}분" if todo else "-",
              help="한 편에 보통 5~10초 + 대기 시간. 한 줄 요약이 길면 다시 요청해 더 걸립니다.")

    if todo * 2 > FREE_DAILY_LIMIT:
        st.warning(f"논문 한 편에 보통 1~3번 요청하므로 약 {todo * 2:,}번이 필요합니다. 무료 등급은 하루 "
                   f"{FREE_DAILY_LIMIT}번이라 중간에 멈출 수 있습니다. 멈추면 다음 날 다시 실행하세요 (이어서 처리).")
    out_path = HERE / output_name
    if out_path.exists() and time.time() - out_path.stat().st_mtime < 120:
        st.warning(f"`{output_name}`이 방금 전에 바뀌었습니다. 다른 곳(명령줄 등)에서 같은 파일을 요약 중이라면 "
                   "끝난 뒤에 실행하세요. 동시에 실행하면 서로의 결과를 덮어쓸 수 있습니다.")

    if todo == 0:
        st.success("모든 논문이 이미 요약되어 있습니다. 📊 대시보드에서 볼 수 있습니다.")
    if st.button("요약 시작", type="primary", disabled=todo == 0):
        st.caption("진행 중에 다른 버튼을 누르면 멈춥니다. 그때까지의 결과는 저장되어 있어 다시 누르면 이어서 처리합니다.")
        bar = st.progress(0.0, text="요약을 시작합니다...")
        log = st.container(height=320)
        start = time.monotonic()

        def on_progress(n: int, total: int, title: str, message: str) -> None:
            bar.progress(n / total, text=f"{n}/{total}편 ({n / total:.0%}) · {time.monotonic() - start:.0f}초 경과")
            failed = message.startswith(("실패", "건너뜀"))
            log.markdown(f"{'❌' if failed else '✅'} **{title[:80]}**  \n→ {message[:160]}")
            if failed and is_daily_quota(message):
                raise DailyQuotaExceeded

        try:
            succeeded, failed = summarize_all(df, out_path, delay, on_progress)
        except DailyQuotaExceeded:
            st.warning("Gemini 무료 등급의 하루 요청 한도(500번)를 다 써서 멈췄습니다. 지금까지의 결과는 저장되어 있습니다. "
                       "한국 시간 오후 5시쯤 한도가 초기화되면 **요약 시작**을 다시 누르세요 (이어서 처리).")
        else:
            st.success(f"성공 {succeeded}편, 실패·건너뜀 {len(failed)}편 ({time.monotonic() - start:.0f}초) → `{output_name}`")
            if failed:
                st.warning("실패한 논문은 **요약 시작**을 다시 누르면 재시도합니다.")

    if out_path.exists() and csv_info(str(out_path), out_path.stat().st_mtime)["summarized"]:
        if st.button("📊 결과를 대시보드에서 보기"):
            st.session_state["pending_file"] = output_name
            st.switch_page("dashboard.py")
