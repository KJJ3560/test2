"""요약 대기 논문을 모두 Gemini로 요약한다 (무료 등급 하루 한도를 넘으면 기다렸다가 이어서).

- 입력: paper.csv (크롤링한 전체 논문)
- 출력: paper_summary.csv (paper.csv + 요약 4개 열)
- 다른 CSV(paper_agent_summary.csv 등)에 이미 있는 요약은 그대로 가져와 다시 요약하지 않는다.
- 하루 요청 한도(500번)에 걸리면 지금까지 결과를 저장하고 멈춘다.
  --wait 옵션을 주면 한국 시간 17:02(한도 초기화 직후)까지 기다렸다가 매일 이어서 한다.
- 언제 멈춰도 다시 실행하면 이어서 처리한다.

실행:
    python summarize_pending.py
    python summarize_pending.py -i paper.csv -o paper_summary.csv --delay 2
    python summarize_pending.py --wait      # 한도에 걸려도 다음 날 이어서 끝까지
"""

import argparse
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from arxiv_crawler import base_id
from process_all_papers import SUMMARY_COLUMNS, load, save, summarize_all
from summarize_paper import MODEL, summarize_paper

HERE = Path(__file__).resolve().parent
RESET_AT = (17, 2)  # Gemini 하루 한도 초기화(태평양 자정 = 한국 17:00) 직후


class DailyQuotaExceeded(Exception):
    pass


def is_daily_quota(message: str) -> bool:
    return "RESOURCE_EXHAUSTED" in message and ("PerDay" in message or "per day" in message)


def log(msg: str) -> None:
    print(f"{datetime.now():%m-%d %H:%M:%S} {msg}", flush=True)


def borrow_existing(df: pd.DataFrame, output: Path) -> int:
    """다른 CSV에 이미 있는 요약을 arXiv ID로 찾아 채운다. 채운 수를 돌려준다."""
    found: dict[str, dict] = {}
    for path in HERE.glob("*.csv"):
        if path == output:
            continue
        try:
            other = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except Exception:
            continue
        if "arxiv_id" not in other.columns or not set(SUMMARY_COLUMNS) <= set(other.columns):
            continue
        for _, row in other[other["summary_one_line"] != ""].iterrows():
            found.setdefault(base_id(row["arxiv_id"]), {c: row[c] for c in SUMMARY_COLUMNS})
    filled = 0
    for i in df.index[df["summary_one_line"] == ""]:
        hit = found.get(base_id(str(df.at[i, "arxiv_id"])))
        if hit:
            for c in SUMMARY_COLUMNS:
                df.at[i, c] = hit[c]
            filled += 1
    return filled


def next_reset(now: datetime) -> datetime:
    reset = now.replace(hour=RESET_AT[0], minute=RESET_AT[1], second=0, microsecond=0)
    return reset if reset > now else reset + timedelta(days=1)


def wait_for_quota() -> None:
    """초기화 시각까지 기다린 뒤, 한 번 시험 요청해 한도가 풀렸는지 확인한다."""
    while True:
        until = next_reset(datetime.now())
        log(f"하루 한도 소진 → {until:%m-%d %H:%M}까지 대기")
        time.sleep(max(0.0, (until - datetime.now()).total_seconds()))
        try:
            summarize_paper("Test", "A short test abstract about language models.")
            log("한도 초기화 확인, 이어서 요약")
            return
        except Exception as e:
            if not is_daily_quota(str(e)):
                log(f"시험 요청 오류(한도 외): {e} → 그래도 이어서 시도")
                return


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-i", "--input", default="paper.csv")
    ap.add_argument("-o", "--output", default="paper_summary.csv")
    ap.add_argument("--delay", type=float, default=2.0)
    ap.add_argument("--wait", action="store_true", help="하루 한도에 걸리면 초기화까지 기다렸다가 이어서 한다")
    args = ap.parse_args()
    inp, out = HERE / args.input, HERE / args.output

    df = load(inp, out).reset_index(drop=True)
    borrowed = borrow_existing(df, out)
    save(df, out)
    pending = int((df["summary_one_line"] == "").sum())
    log(f"모델 {MODEL} | 전체 {len(df):,}편, 다른 파일에서 가져온 요약 {borrowed}편, 요약 대기 {pending:,}편 → {out.name}")

    round_no = 0
    while (df["summary_one_line"] == "").any():
        round_no += 1
        start = time.monotonic()

        def on_progress(n: int, total: int, title: str, message: str) -> None:
            done = int((df["summary_one_line"] != "").sum())
            log(f"[{n}/{total}] 전체 {done:,}/{len(df):,} | {title[:60]}\n    → {message[:150]}")
            if message.startswith("실패") and is_daily_quota(message):
                raise DailyQuotaExceeded

        try:
            ok, failed = summarize_all(df, out, args.delay, on_progress)
        except DailyQuotaExceeded:
            if not args.wait:
                left = int((df["summary_one_line"] == "").sum())
                log(f"하루 한도 소진 → 멈춤. 요약 {len(df) - left:,}/{len(df):,}편, 남은 {left:,}편 "
                    "(다시 실행하면 이어서 처리)")
                return
            wait_for_quota()
            continue
        log(f"{round_no}회차 끝: 성공 {ok}편, 실패 {len(failed)}편 ({time.monotonic() - start:.0f}초)")
        no_abstract = (df["summary_one_line"] == "") & (df["abstract"].fillna("").str.strip() == "")
        if failed and (df["summary_one_line"] == "").sum() > no_abstract.sum() and round_no < 4:
            log("실패한 논문 재시도 (1분 뒤)")
            time.sleep(60)
            continue
        break

    left = int((df["summary_one_line"] == "").sum())
    log(f"완료: 요약 {len(df) - left:,}/{len(df):,}편" + (f", 남은 {left}편(초록 없음 등)" if left else ""))


if __name__ == "__main__":
    main()
