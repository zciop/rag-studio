"""P4-01 분야 추정: 단서가 충분할 때만 정하고, 까닭을 원문 위치로 남긴다."""

import pytest

from rag_studio.runtime import domain_profile as dp

DEV = {
    "policy": "제1조(목적) 이 규정은 휴가 사용을 정한다.\n제2조 위반한 경우 과태료를 부과한다.\n부칙: 2026년 개정 내용은 공포한 날부터 시행한다.",
    "finance": "3분기 매출은 120억원, 영업이익은 14억원이다. 부채 비율은 낮아졌고 배당은 주주총회에서 정한다.",
    "technical": "설치 전에 전원을 끄세요. 펌웨어를 올린 뒤 서버 설정을 확인하고, 오류 코드가 보이면 다시 시작하세요.",
    "medical": "환자는 하루 두 번 복용한다. 부작용이나 이상 증상이 있으면 투여를 멈추고 진료를 받는다.",
    "education": "이 강의의 학습 목표를 읽고 과제를 내세요. 시험 범위는 교재 3단원까지이며 3학점입니다.",
    "research": "선행 연구를 바탕으로 가설을 세우고 실험군과 대조군을 비교했다. 참고문헌은 끝에 둔다.",
}
DEV_EN = {
    "policy": "Pursuant to this regulation, the provision on eligibility applies. Any penalty follows clause 4.",
    "finance": "Revenue grew 4% while net income fell. Cash flow covered the dividend paid to shareholders.",
    "technical": "Configure the server after installation. The firmware logs an error code when the voltage drops.",
    "medical": "Patients with the disease received treatment. Dosage was lowered when adverse symptoms appeared.",
}


@pytest.mark.parametrize(("domain", "text"), [*DEV.items(), *DEV_EN.items()])
def test_domain_is_estimated_with_original_locations(domain: str, text: str):
    got = dp.estimate(text)
    assert (got["domain"], got["status"]) == (domain, "estimated")
    assert got["evidence"]
    for e in got["evidence"]:
        assert text[e["char_start"] : e["char_end"]] == e["quote"]
        assert e["term"].casefold() in e["quote"].casefold()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "캠핑 정원은 12명입니다. 담당자는 매주 현장을 점검합니다.",
        "매출 " * 50,  # 낱말 하나를 되풀이해도 분야가 되지 않는다
        DEV["finance"] + DEV["medical"],  # 두 분야가 비슷하게 섞이면 고르지 않는다
        "The capitalist rapids passed by.",  # api처럼 낱말 속에 든 글자는 세지 않는다
    ],
)
def test_unclear_material_stays_unknown(text: str):
    got = dp.estimate(text)
    assert got["domain"] == got["status"] == dp.UNKNOWN and got["evidence"] == []
