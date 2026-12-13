"""Gemini API로 arXiv 논문을 쉽게 요약한다.

사용 예:
    from summarize_paper import summarize_paper
    result = summarize_paper("논문 제목", "초록 ...")
    print(result["summary_one_line"])

직접 실행하면 arxiv_papers.csv의 첫 논문으로 테스트한다:
    python summarize_paper.py

API 키는 같은 폴더의 .env.local에 GEMINI_API_KEY=... 형식으로 둔다.
모델을 바꾸려면 .env.local에 GEMINI_MODEL=... 을 추가한다.
"""

import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field, ValidationError

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env.local")

# 2026-12 기준 신규 사용자가 쓸 수 있는 가장 싼 Gemini 텍스트 모델
# (입력 $0.25 / 출력 $1.50, 100만 토큰당. 더 싼 gemini-2.5-flash-lite는 신규 사용자에게 막혀 있음)
DEFAULT_MODEL = "gemini-3.1-flash-lite"
MODEL = os.getenv("GEMINI_MODEL", DEFAULT_MODEL)

ONE_LINE_MAX = 20  # 한 줄 요약 최대 글자 수 (공백 포함)
MAX_ATTEMPTS = 3   # 형식 검사에 실패하면 다시 요청하는 횟수


class PaperSummary(BaseModel):
    """Gemini가 반드시 지켜야 할 출력 형식. 이 스키마가 그대로 API에 전달된다."""

    summary_one_line: str = Field(
        description=f"논문의 핵심을 담은 한 줄 요약. 한국어, 공백 포함 {ONE_LINE_MAX}자 이내, 마침표 없는 명사형 문구."
    )
    summary_easy: str = Field(
        description="중학생도 이해할 수 있는 쉬운 설명. 한국어 3~4문장. 전문 용어는 쉬운 말로 풀거나 비유로 설명."
    )
    real_world: str = Field(
        description="이 연구가 현실에서 어디에 쓰일 수 있는지. 한국어 2~3줄, 각 줄은 '- '로 시작하고 줄바꿈(\\n)으로 구분."
    )
    limitations: str = Field(
        description="이 연구의 한계점. 한국어 1~2줄, 각 줄은 '- '로 시작하고 줄바꿈(\\n)으로 구분."
    )


SYSTEM_PROMPT = f"""당신은 어려운 과학 논문을 중학생에게 설명하는 과학 커뮤니케이터입니다.
사용자가 논문의 제목과 초록을 주면, 아래 규칙을 정확히 지켜 JSON 하나만 출력하세요.

[출력 형식]
아래 4개 키만 가진 JSON 객체. 키 이름과 순서를 바꾸지 말고, 다른 키나 설명 문장을 덧붙이지 마세요.
{{
  "summary_one_line": "...",
  "summary_easy": "...",
  "real_world": "...",
  "limitations": "..."
}}

[각 항목 규칙]
1. summary_one_line (한 줄 요약)
   - 공백 포함 {ONE_LINE_MAX}자 이내. 반드시 글자 수를 세어 확인하세요.
   - 마침표 없이 명사형으로 끝내세요. 예: "LLM으로 수학 증명을 짧게 다듬는 기법"
2. summary_easy (쉬운 설명)
   - 정확히 3~4문장. 모든 문장은 "~요" 체가 아닌 "~다" 체로 끝내세요.
   - 중학생이 아는 단어만 쓰세요. 전문 용어가 꼭 필요하면 괄호 안에 쉬운 말로 풀어 주세요.
   - 첫 문장은 "무엇을 연구했는지", 다음 문장들은 "어떻게 했고 무엇을 알아냈는지"를 설명하세요.
3. real_world (현실 적용)
   - 2~3줄. 각 줄은 "- "로 시작하고 줄바꿈(\\n)으로 구분하세요.
   - 실제 사람이나 산업이 이 연구를 어디에 쓸 수 있는지 구체적인 장면으로 쓰세요.
4. limitations (한계점)
   - 1~2줄. 각 줄은 "- "로 시작하고 줄바꿈(\\n)으로 구분하세요.
   - 초록에 적힌 한계를 우선 쓰고, 없으면 초록 내용으로 합리적으로 추론할 수 있는 한계만 쓰세요.

[공통 규칙]
- 모든 값은 한국어로 쓰세요. 모델·데이터셋 이름 같은 고유명사는 영어 그대로 둬도 됩니다.
- 초록에 없는 숫자나 사실을 지어내지 마세요.
- 마크다운(**굵게**, # 제목 등)과 이모지를 쓰지 마세요."""

USER_TEMPLATE = """다음 논문을 규칙에 맞춰 요약하세요.

[제목]
{title}

[초록]
{abstract}"""

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError(f"GEMINI_API_KEY가 없습니다. {HERE / '.env.local'}에 GEMINI_API_KEY=... 를 넣어 주세요.")
        _client = genai.Client(api_key=api_key)
    return _client


def _generate(client: genai.Client, contents, config, retries: int = 5):
    """서버 혼잡(503)·요청 한도 초과(429) 같은 일시적 오류는 점점 길게 기다리며 다시 시도한다."""
    for attempt in range(1, retries + 1):
        try:
            return client.models.generate_content(model=MODEL, contents=contents, config=config)
        except errors.APIError as e:
            if e.code not in (429, 500, 503, 504) or attempt == retries:
                raise
            wait = min(5 * 2 ** (attempt - 1), 60)  # 5, 10, 20, 40초
            print(f"  [일시적 오류 {e.code}] {wait}초 후 다시 시도 ({attempt}/{retries - 1})", file=sys.stderr)
            time.sleep(wait)


def _format_problems(s: PaperSummary) -> list[str]:
    """스키마로는 강제되지 않는 길이·줄 수 규칙을 코드로 검사한다."""
    problems = []
    if len(s.summary_one_line) > ONE_LINE_MAX:
        problems.append(f"summary_one_line이 {len(s.summary_one_line)}자입니다. {ONE_LINE_MAX}자 이내로 줄이세요.")
    for key, lo, hi in (("real_world", 2, 3), ("limitations", 1, 2)):
        lines = [l for l in getattr(s, key).splitlines() if l.strip()]
        if not lo <= len(lines) <= hi:
            problems.append(f"{key}가 {len(lines)}줄입니다. {lo}~{hi}줄로 쓰세요.")
    return problems


def summarize_paper(title: str, abstract: str) -> dict:
    """논문 제목과 초록을 받아 쉬운 요약 딕셔너리를 돌려준다.

    반환값 키: summary_one_line, summary_easy, real_world, limitations
    """
    if not title.strip() or not abstract.strip():
        raise ValueError("title과 abstract는 비어 있으면 안 됩니다.")

    client = _get_client()
    contents = [types.Content(role="user", parts=[types.Part(text=USER_TEMPLATE.format(title=title.strip(), abstract=abstract.strip()))])]
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_schema=PaperSummary,  # JSON 스키마로 출력 형식을 강제
        temperature=0.2,  # 매번 비슷한 스타일로 나오도록 낮게
    )

    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = _generate(client, contents, config)
        try:
            summary = PaperSummary.model_validate_json(response.text)
        except (ValidationError, TypeError) as e:
            feedback = f"출력이 JSON 형식에 맞지 않습니다: {e}"
        else:
            last = summary
            problems = _format_problems(summary)
            if not problems:
                return summary.model_dump()
            feedback = "규칙 위반: " + " ".join(problems)

        if attempt == MAX_ATTEMPTS:
            print(f"  [포기] {feedback}", file=sys.stderr)
            break
        # 위반 내용을 알려 주고 다시 요청
        contents += [
            types.Content(role="model", parts=[types.Part(text=response.text or "")]),
            types.Content(role="user", parts=[types.Part(text=feedback + " 규칙을 지켜 JSON 전체를 다시 출력하세요.")]),
        ]
        print(f"  [재시도 {attempt}/{MAX_ATTEMPTS - 1}] {feedback}", file=sys.stderr)

    if last is None:
        raise RuntimeError("Gemini가 올바른 JSON을 돌려주지 않았습니다.")
    # 길이 규칙만 못 맞춘 경우: 마지막 결과를 쓰되, 한 줄 요약은 잘라내지 않고 짧은 후보를 따로 받아 고른다
    result = last.model_dump()
    if len(result["summary_one_line"]) > ONE_LINE_MAX:
        result["summary_one_line"] = shorten_one_line(title, result["summary_easy"], result["summary_one_line"])
    return result


class OneLineCandidates(BaseModel):
    candidates: list[str] = Field(
        description=f"같은 뜻의 한 줄 요약 후보 5개. 각각 한국어, 공백 포함 {ONE_LINE_MAX}자 이내, 마침표 없는 명사형 문구."
    )


SHORTEN_PROMPT = f"""논문의 한 줄 요약이 너무 깁니다. 같은 뜻을 담은 더 짧은 한 줄 요약 후보 5개를 만드세요.
- 각 후보는 공백 포함 {ONE_LINE_MAX}자 이내여야 합니다. 15자 안팎이면 가장 좋습니다.
- 마침표 없이 명사형으로 끝내세요. 단어 중간에서 끊긴 문구는 안 됩니다.
- '인공지능' 대신 'AI'처럼 짧은 표현을 쓰고, 꾸밈말을 덜어 내세요.
- 서로 다른 표현으로 5개를 만들고, JSON {{"candidates": [...]}} 하나만 출력하세요."""


def shorten_one_line(title: str, summary_easy: str, too_long: str, attempts: int = 3) -> str:
    """너무 긴 한 줄 요약을 ONE_LINE_MAX자 이내로 다시 만든다.

    Gemini에게 짧은 후보 5개를 받아 규칙에 맞는 것 중 가장 긴(정보가 많은) 것을 고른다.
    그래도 실패하면 단어 경계에서 줄인다 (단어 중간에서 끊지 않는다).
    """
    client = _get_client()
    config = types.GenerateContentConfig(
        system_instruction=SHORTEN_PROMPT, response_mime_type="application/json",
        response_schema=OneLineCandidates, temperature=0.4,
    )
    prompt = f"[제목]\n{title}\n\n[쉬운 설명]\n{summary_easy}\n\n[너무 긴 한 줄 요약 ({len(too_long)}자)]\n{too_long}"
    for _ in range(attempts):
        response = _generate(client, prompt, config)
        try:
            candidates = OneLineCandidates.model_validate_json(response.text).candidates
        except (ValidationError, TypeError):
            continue
        fitting = [c.strip().rstrip(".") for c in candidates if 0 < len(c.strip().rstrip(".")) <= ONE_LINE_MAX]
        if fitting:
            return max(fitting, key=len)
    # 최후의 수단: 단어 경계에서 줄인다
    words, short = too_long.split(), ""
    for w in words:
        if len(f"{short} {w}".strip()) > ONE_LINE_MAX:
            break
        short = f"{short} {w}".strip()
    return short or too_long[:ONE_LINE_MAX]


if __name__ == "__main__":
    import pandas as pd

    csv_path = HERE / "arxiv_papers.csv"
    df = pd.read_csv(csv_path, dtype={"arxiv_id": str})
    if "abstract" not in df.columns:
        sys.exit("CSV에 abstract 열이 없습니다. 크롤러를 --abstract 옵션으로 실행하세요.")

    paper = df.iloc[0]
    print(f"모델: {MODEL}")
    print(f"논문: [{paper['arxiv_id']}] {paper['title']}\n")

    result = summarize_paper(paper["title"], paper["abstract"])
    print(json.dumps(result, ensure_ascii=False, indent=2))
