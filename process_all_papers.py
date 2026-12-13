"""CSV의 모든 논문에 Gemini로 만든 한국어 쉬운 요약을 추가한다.

사용 예:
    python process_all_papers.py                                  # papers.csv → papers_with_summary.csv
    python process_all_papers.py -i arxiv_papers.csv              # 다른 입력 파일
    python process_all_papers.py -i arxiv_papers.csv -o out.csv --delay 3

- 논문마다 요약이 끝날 때마다 결과 파일을 저장하므로, 중간에 멈춰도 그때까지의 결과는 남는다.
- 결과 파일이 이미 있으면 요약이 채워진 논문은 건너뛰고 나머지만 이어서 처리한다.
- 한 논문이 실패해도 빈칸으로 두고 다음 논문으로 넘어간다 (다시 실행하면 빈칸만 재시도).
"""

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from summarize_paper import MODEL, summarize_paper

SUMMARY_COLUMNS = ["summary_one_line", "summary_easy", "real_world", "limitations"]


def load(input_path: Path, output_path: Path) -> pd.DataFrame:
    """입력 CSV를 읽고, 이전 결과 파일이 있으면 이미 만든 요약을 합친다."""
    df = pd.read_csv(input_path, dtype={"arxiv_id": str})
    missing = {"title", "abstract"} - set(df.columns)
    if missing:
        sys.exit(f"{input_path}에 {', '.join(sorted(missing))} 열이 없습니다. "
                 "크롤러를 --abstract 옵션으로 실행해 초록을 수집하세요.")

    for col in SUMMARY_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    df[SUMMARY_COLUMNS] = df[SUMMARY_COLUMNS].astype(object).fillna("").astype(str)

    if output_path.exists() and "arxiv_id" in df.columns:
        prev = pd.read_csv(output_path, dtype=str).fillna("")
        if "arxiv_id" in prev.columns and set(SUMMARY_COLUMNS) <= set(prev.columns):
            done = prev[prev["summary_one_line"] != ""].drop_duplicates("arxiv_id").set_index("arxiv_id")
            for col in SUMMARY_COLUMNS:
                restored = df["arxiv_id"].map(done[col])
                df[col] = restored.where(restored.notna(), df[col])
    return df


def save(df: pd.DataFrame, path: Path) -> None:
    # 임시 파일에 쓴 뒤 바꿔치기: 저장 도중 멈춰도 기존 결과 파일이 깨지지 않는다
    tmp = path.with_suffix(".tmp")
    df.to_csv(tmp, index=False, encoding="utf-8-sig")  # 엑셀에서 한글이 깨지지 않도록
    tmp.replace(path)


def summarize_all(df: pd.DataFrame, output_path: Path, delay: float = 2.0,
                  on_progress: Callable[[int, int, str, str], None] | None = None) -> tuple[int, list[str]]:
    """요약이 비어 있는 논문을 모두 요약해 df에 채우고, 한 편 끝날 때마다 output_path에 저장한다.

    on_progress(완료 수, 처리할 전체 수, 논문 제목, 결과 메시지)로 진행 상황을 알린다.
    반환값: (성공 수, 실패·건너뛴 논문 제목 목록)
    """
    todo = [i for i in range(len(df)) if not df.at[i, "summary_one_line"]]
    succeeded, failed = 0, []
    for n, i in enumerate(todo, 1):
        title = str(df.at[i, "title"])
        abstract = df.at[i, "abstract"]

        if pd.isna(abstract) or not str(abstract).strip():
            message = "건너뜀: 초록이 비어 있음"
            failed.append(title)
        else:
            try:
                result = summarize_paper(title, str(abstract))
            except Exception as e:  # 한 편이 실패해도 나머지는 계속 처리
                message = f"실패: {type(e).__name__}: {e}"
                failed.append(title)
            else:
                for col in SUMMARY_COLUMNS:
                    df.at[i, col] = result[col]
                save(df, output_path)
                succeeded += 1
                message = result["summary_one_line"]

        if on_progress:
            on_progress(n, len(todo), title, message)
        if n < len(todo) and message != "건너뜀: 초록이 비어 있음":
            time.sleep(delay)  # API 요청 한도(분당 요청 수) 고려

    save(df, output_path)
    return succeeded, failed


def main() -> None:
    parser = argparse.ArgumentParser(description="CSV의 모든 논문에 한국어 쉬운 요약을 추가합니다.")
    parser.add_argument("-i", "--input", default="papers.csv", help="입력 CSV (title, abstract 열 필요). 기본값 papers.csv")
    parser.add_argument("-o", "--output", default="papers_with_summary.csv", help="출력 CSV. 기본값 papers_with_summary.csv")
    parser.add_argument("--delay", type=float, default=2.0, help="논문 사이 대기 시간(초). 기본값 2")
    args = parser.parse_args()

    input_path, output_path = Path(args.input), Path(args.output)
    if not input_path.exists():
        sys.exit(f"입력 파일이 없습니다: {input_path}")

    df = load(input_path, output_path)
    total = len(df)
    todo = [i for i in range(total) if not df.at[i, "summary_one_line"]]
    print(f"모델: {MODEL} | 전체 {total}편 중 이미 요약됨 {total - len(todo)}편, 이번에 처리할 논문 {len(todo)}편\n")

    def report(n: int, total: int, title: str, message: str) -> None:
        short_title = title if len(title) <= 60 else title[:57] + "..."
        print(f"[{n}/{total}] ({n / total:.0%}) {short_title}\n    → {message}")

    succeeded, failed = 0, []
    start = time.monotonic()
    try:
        succeeded, failed = summarize_all(df, output_path, args.delay, report)
    except KeyboardInterrupt:
        save(df, output_path)
        print("\n중단했습니다. 지금까지의 결과는 저장되어 있고, 다시 실행하면 이어서 처리합니다.")
    elapsed = time.monotonic() - start
    print(f"\n완료: 성공 {succeeded}편, 실패·건너뜀 {len(failed)}편 ({elapsed:.0f}초) → {output_path}")
    for title in failed:
        print(f"  - {title}")
    if failed:
        print("실패한 논문은 같은 명령을 다시 실행하면 재시도합니다.")


if __name__ == "__main__":
    main()
