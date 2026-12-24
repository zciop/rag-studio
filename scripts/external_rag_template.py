"""내 RAG를 Studio에 연결하는 틀. 이 파일을 복사해 answer()만 바꾼다. 추가 설치가 필요 없다.

Studio는 질문을 한 줄씩 보내고 답을 한 줄씩 받는다. 정답과 정답 위치는 보내지 않는다.
연결할 때 실행 명령은 두 줄이다: 파이썬 경로, 이 파일의 전체 경로.
"""

import json
import sys


def answer(question: str) -> dict:
    """RAG를 부르고 결과를 돌려준다. documents가 없으면 검색 지표는 '해당 없음'이 된다."""
    return {
        "answer": f"질문을 받았어요: {question}",
        "status": "answered",  # 모르면 "abstained"
        "documents": [],  # [{"name": "규정.md", "quote": "원문 그대로의 문장"}]
    }


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        print(json.dumps(answer(json.loads(line)["question"]), ensure_ascii=False), flush=True)
