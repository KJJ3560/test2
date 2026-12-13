"""arXiv 카테고리의 최신 논문 N편을 크롤링해 CSV로 저장하고 간단한 통계를 보여준다.

통계: 총 논문 수, 논문당 평균 저자 수, 가장 많이 나온 키워드(제목·초록).

사용 예:
    python crawl_latest.py                       # cs.AI 최신 10편 → cs_ai_latest10.csv
    python crawl_latest.py -c cs.CL -n 20        # cs.CL 최신 20편 → cs_cl_latest20.csv
    python crawl_latest.py -o my.csv --top 15    # 저장 파일·키워드 개수 지정
"""

import argparse
import re
import sys
import time
from collections import Counter

import pandas as pd

from arxiv_crawler import collect_arxiv_ids, fetch_paper_details, papers_to_dataframe, save_papers_csv

# 키워드에서 뺄 흔한 영어 단어 (논문에 늘 나오는 말 포함)
STOPWORDS = set("""
a an the of for and or in on at to with without from by via into onto over under as is are was were be been
being it its this that these those their our we us they them he she his her you your i me my
can could may might must should would will shall do does did done have has had not no nor than then
such which who whom whose what when where why how while also both each other more most less least
many much some any all only own same so too very just about above below between through during before after
again further once here there out up down off use used using based new large small high low
across within beyond toward towards however thus therefore whether either neither per vs
show shows shown propose proposed present presents introduce introduces approach approaches method methods
paper study work results result model models framework task tasks existing performance different
one two three first second well like make makes made provide provides including include given
set sets establish establishes established build builds building built achieve achieves achieved
enable enables enabled improve improves improved improving require requires required allow allows
find finds found remain remains remaining across key often even still yet without rather instead
specific general current recent several various whose whereas among under along respectively
""".split())


def singular(word: str) -> str:
    """'agents' → 'agent', 'policies' → 'policy'. 'analysis', 'class', 'bus' 같은 단어는 그대로."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "is", "us")):
        return word[:-1]
    return word


def keywords(texts: pd.Series, top: int) -> list[tuple[str, int]]:
    """여러 글에서 많이 나온 단어(복수형은 단수로 합침). 한 논문 안에서는 한 번만 센다(논문 수 기준)."""
    counter = Counter()
    for text in texts:
        words = re.findall(r"[a-z][a-z0-9\-]+", str(text).lower())
        counter.update({singular(w.strip("-")) for w in words if w not in STOPWORDS and len(w) > 2})
    return [(w, c) for w, c in counter.most_common(top + len(STOPWORDS)) if w not in STOPWORDS][:top]


def main() -> None:
    parser = argparse.ArgumentParser(description="arXiv 최신 논문 N편을 크롤링해 CSV로 저장하고 통계를 보여줍니다.")
    parser.add_argument("-c", "--category", default="cs.AI", help="카테고리 또는 목록 URL. 기본값 cs.AI")
    parser.add_argument("-n", "--limit", type=int, default=10, help="가져올 논문 수. 기본값 10")
    parser.add_argument("-o", "--output", help="저장할 CSV. 기본값 <카테고리>_latest<N>.csv")
    parser.add_argument("--top", type=int, default=10, help="보여줄 키워드 개수. 기본값 10")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("-n은 1 이상이어야 합니다.")

    output = args.output or f"{args.category.lower().replace('.', '_')}_latest{args.limit}.csv"
    start = time.monotonic()

    # 1) 목록에서 최신 논문 ID 수집
    print(f"[1/3] {args.category} 목록에서 최신 논문 {args.limit}편의 ID 수집 중...")
    ids = collect_arxiv_ids(args.category, limit=args.limit)
    if not ids:
        sys.exit("논문을 찾지 못했습니다. 카테고리 이름을 확인하세요.")
    print(f"      ID {len(ids)}개: {', '.join(ids)}")

    # 2) 상세 정보 크롤링 (진행률 표시)
    print("[2/3] 상세 정보 크롤링 중...")

    def progress(done: int, total: int, _msg: str) -> None:
        bar = "█" * int(20 * done / total) + "░" * (20 - int(20 * done / total))
        print(f"      {bar} {done}/{total}편 ({done / total:.0%})")

    df = papers_to_dataframe(fetch_paper_details(ids, on_progress=progress))
    if df.empty:
        sys.exit("상세 정보를 가져오지 못했습니다.")

    # 3) CSV 저장
    print("[3/3] CSV 저장 중...")
    save_papers_csv(df, output)
    print(f"      완료 ({time.monotonic() - start:.1f}초)")

    # 통계
    n_authors = df["authors"].map(lambda s: len([a for a in s.split(",") if a.strip()]))
    print("\n" + "=" * 60)
    print(f" 📊 {args.category} 최신 논문 통계")
    print("=" * 60)
    print(f" 총 논문 수        : {len(df)}편")
    print(f" 논문당 평균 저자 수: {n_authors.mean():.1f}명  (최소 {n_authors.min()}명, 최대 {n_authors.max()}명)")

    print(f"\n 가장 많이 나온 키워드 Top {args.top} (제목·초록, 등장한 논문 수 기준)")
    for rank, (word, count) in enumerate(keywords(df["title"] + " " + df["abstract"], args.top), 1):
        print(f"  {rank:>2}. {word:<18} {'■' * count} {count}편")

    print("\n 논문 목록")
    for i, row in df.iterrows():
        print(f"  {i + 1:>2}. [{row['arxiv_id']}] {row['title'][:70]}  (저자 {n_authors[i]}명)")
    print("=" * 60)


if __name__ == "__main__":
    main()
