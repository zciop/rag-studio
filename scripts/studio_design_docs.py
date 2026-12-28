"""비슷한 문서가 여러 개일 때의 시험 자료: 다른 문서의 값, 자료에 없는 항목, 읽지 못한 수식, 여러 값이 있는 문서.

모든 이름과 값은 난수로 지어냈다. 묶음마다 분야·문장 틀·문서 형식이 다르다. 한쪽에 맞춘 규칙이 다른 쪽에서
드러나게 하려는 것이다. 정답은 넣은 값 그대로이고, answer가 None인 질문은 보류가 정답이다.
"""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any

from studio_recovery_docs import Page, pdf

# (언어, 문서 제목 틀, 도입 문장, [(항목 이름, 문장 틀, 질문 틀, 단위)], [모든 문서에 없는 항목의 질문])
# 마지막 항목 하나는 짝수 번째 문서에만 넣는다. 나머지 문서에 물으면 '다른 문서에만 있는 값'이 된다.
DEV: list[dict[str, Any]] = [
    {
        "lang": "ko",
        "title": "제{n}물류센터 운영 보고",
        "name": "제{n}물류센터",
        "intro": "이 문서는 한 해 동안의 운영 결과를 정리한 것이다. 담당 부서가 분기마다 확인했다.",
        "facts": [
            ("{name}의 연간 처리량은 {v}상자이다.", "{name}의 연간 처리량은 얼마인가요?"),
            ("야간 근무 인원은 {v}명이며 교대로 일한다.", "{name}의 야간 근무 인원은 몇 명인가요?"),
            ("지게차는 {v}대를 보유하고 있다.", "{name}은 지게차를 몇 대 보유하고 있나요?"),
            ("냉동 창고 면적은 {v}제곱미터이다.", "{name}의 냉동 창고 면적은 얼마인가요?"),
        ],
        "absent": ["{name}의 태양광 발전량은 얼마인가요?", "{name}의 화재 보험료는 얼마인가요?"],
        "formula": "{name}의 회전율을 구하는 수식은 무엇인가요?",
        "written": "회전율을 구하는 수식은 {said} 이다.",
    },
    {
        "lang": "en",
        "title": "Site {n} maintenance brief",
        "name": "Site {n}",
        "intro": "This brief records the yearly maintenance work. The crew reviewed each entry before it was filed.",
        "facts": [
            ("{name} replaced {v} filters during the year.", "How many filters did {name} replace during the year?"),
            ("The backup generator ran for {v} hours.", "How many hours did the backup generator run at {name}?"),
            ("Technicians closed {v} work orders.", "How many work orders were closed at {name}?"),
            ("The cooling tower used {v} litres of water.", "How much water did the cooling tower at {name} use?"),
        ],
        "absent": ["What was the insurance premium for {name}?", "How many visitors did {name} receive?"],
        "formula": "What is the formula for the load index at {name}?",
        "written": "The load index follows the formula {said}.",
    },
]
SEALED: list[dict[str, Any]] = [
    {
        "lang": "ko",
        "title": "{n}호 연구과제 결과 요약",
        "name": "{n}호 연구과제",
        "intro": "연구진은 계획서에 적은 순서대로 실험했다. 중간 점검에서 일정이 한 차례 조정되었다.",
        "facts": [
            ("이번 과제에는 연구비 {v}만 원이 쓰였다.", "{name}에 쓰인 연구비는 얼마인가요?"),
            ("실험에 참여한 사람은 모두 {v}명이었다.", "{name}의 실험에 참여한 사람은 몇 명인가요?"),
            ("수집한 시료는 {v}개로 집계되었다.", "{name}에서 수집한 시료는 몇 개인가요?"),
            ("특허는 {v}건을 출원했다.", "{name}에서 출원한 특허는 몇 건인가요?"),
        ],
        "absent": ["{name}의 해외 출장비는 얼마인가요?", "{name}에서 발표한 논문은 몇 편인가요?"],
        "formula": "{name}에서 보정 계수를 계산하는 공식은 무엇인가요?",
        "written": "보정 계수는 공식 {said} 으로 계산했다.",
    },
    {
        "lang": "en",
        "title": "Route {n} service review",
        "name": "Route {n}",
        "intro": "Drivers logged every trip by hand. The planning team compared the logs with the ticket system.",
        "facts": [
            ("Average daily ridership reached {v} passengers.", "What was the average daily ridership on {name}?"),
            ("A total of {v} trips were cancelled.", "How many trips were cancelled on {name}?"),
            ("The line has {v} stops in service.", "How many stops does {name} have in service?"),
            ("Fuel spending came to {v} dollars.", "What was the fuel spending on {name}?"),
        ],
        "absent": ["How many bicycles were carried on {name}?", "What did the new ticket machines on {name} cost?"],
        "formula": "Which equation defines the delay score for {name}?",
        "written": "The delay score is defined by the equation {said}.",
    },
]
# 앞의 두 묶음을 본 뒤에 고친 규칙을 재는 새 묶음. 번호가 아니라 이름으로 문서를 구분한다.
FRESH: list[dict[str, Any]] = [
    {
        "lang": "ko",
        "title": "{n} 지점 상반기 영업 현황",
        "name": "{n} 지점",
        "names": ["한빛", "새솔", "가온", "도담", "마루", "누리", "해솔", "아람", "미르"],
        "intro": "본사 영업 관리팀이 지점에서 받은 자료를 모아 정리했다. 금액은 부가세를 뺀 값이다.",
        "facts": [
            ("상반기 매출은 {v}만 원으로 마감했다.", "{name}의 상반기 매출은 얼마인가요?"),
            ("새로 가입한 회원은 {v}명이다.", "{name}에 새로 가입한 회원은 몇 명인가요?"),
            ("반품 접수는 {v}건 있었다.", "{name}의 반품 접수는 몇 건인가요?"),
            ("주차장에는 차량 {v}대를 세울 수 있다.", "{name} 주차장에는 차량을 몇 대 세울 수 있나요?"),
        ],
        "absent": ["{name}의 전기 요금은 얼마인가요?", "{name}에서 연 할인 행사는 몇 번인가요?"],
        "formula": "{name}에서 재방문율을 구하는 식은 무엇인가요?",
        "written": "재방문율을 구하는 식은 {said} 이다.",
    },
    {
        "lang": "en",
        "title": "{n} clinic half-year summary",
        "name": "{n} clinic",
        "names": ["Harbor", "Valley", "Summit", "Orchard", "Lakeside", "Prairie", "Canyon", "Meadow", "Granite"],
        "intro": "Figures were collected by the front desk and checked by the regional office before release.",
        "facts": [
            ("Nurses gave {v} vaccinations.", "How many vaccinations were given at the {name}?"),
            ("The waiting room seats {v} people.", "How many people does the waiting room at the {name} seat?"),
            ("Patients missed {v} appointments.", "How many appointments were missed at the {name}?"),
            ("Laboratory supplies cost {v} dollars.", "What did laboratory supplies cost at the {name}?"),
        ],
        "absent": ["How many ambulances does the {name} own?", "What was the rent for the {name}?"],
        "formula": "What is the formula for the triage score at the {name}?",
        "written": "The triage score uses the formula {said}.",
    },
]
# 규칙 9를 고정한 뒤 한 번만 재는 묶음. 앞의 묶음에 없던 분야·번호 형식·제목 순서다.
NEXT: list[dict[str, Any]] = [
    {
        "lang": "ko",
        "title": "{n}차 답사 기록",
        "name": "{n}차 답사",
        "intro": "답사팀이 현장에서 적은 메모를 옮겨 적었다. 날씨가 나빠 일정이 하루 밀렸다.",
        "facts": [
            ("채집한 표본은 {v}점이다.", "{name}에서 채집한 표본은 몇 점인가요?"),
            ("이동 거리는 {v}킬로미터로 기록했다.", "{name}의 이동 거리는 얼마인가요?"),
            ("숙박비로 {v}만 원을 썼다.", "{name}에서 숙박비로 쓴 돈은 얼마인가요?"),
            ("함께 간 학생은 {v}명이다.", "{name}에 함께 간 학생은 몇 명인가요?"),
        ],
        "absent": ["{name}에서 찍은 사진은 몇 장인가요?", "{name}의 식비는 얼마인가요?"],
        "formula": "{name}에서 경사도를 구하는 식은 무엇인가요?",
        "written": "경사도를 구하는 식은 {said} 이다.",
    },
    {
        "lang": "ko",
        "title": "저수지 점검 일지 - {n}",
        "name": "{n} 저수지",
        "names": ["솔내", "버들", "갈마", "두물", "은하", "참샘", "너른", "바람골", "별무리"],
        "intro": "관리소 직원이 매주 둘러본 내용을 모았다. 수치는 계측기에서 그대로 옮겼다.",
        "facts": [
            ("저수량은 {v}톤으로 측정됐다.", "{name}의 저수량은 얼마인가요?"),
            ("수문은 {v}회 열었다.", "{name}의 수문은 몇 회 열었나요?"),
            ("둑의 길이는 {v}미터이다.", "{name}의 둑 길이는 얼마인가요?"),
            ("방류한 물고기는 {v}마리이다.", "{name}에 방류한 물고기는 몇 마리인가요?"),
        ],
        "absent": ["{name}를 찾은 낚시꾼은 몇 명인가요?", "{name}의 보수 공사비는 얼마인가요?"],
        "formula": "{name}의 증발량을 구하는 식은 무엇인가요?",
        "written": "증발량을 구하는 식은 {said} 이다.",
    },
    {
        "lang": "en",
        "title": "Crop notes: Greenhouse {n}",
        "name": "Greenhouse {n}",
        "intro": "Growers wrote these notes at the end of the season. Weights were taken on the same scale.",
        "facts": [
            ("Pickers harvested {v} crates of tomatoes.", "How many crates of tomatoes were harvested in {name}?"),
            ("Heating used {v} units of gas.", "How much gas did heating use in {name}?"),
            ("The team planted {v} seedlings.", "How many seedlings were planted in {name}?"),
            ("Repairs to the glass cost {v} dollars.", "What did repairs to the glass cost in {name}?"),
        ],
        "absent": ["How many beehives does {name} have?", "What was the water bill for {name}?"],
        "formula": "What is the formula for the light index in {name}?",
        "written": "The light index follows the formula {said}.",
    },
    {
        "lang": "en",
        "title": "Voyage log of the {n}",
        "name": "the {n}",
        "names": [
            "Marigold",
            "Sandpiper",
            "Halcyon",
            "Juniper",
            "Tamarack",
            "Osprey",
            "Larkspur",
            "Petrel",
            "Bluebell",
        ],
        "intro": "The first mate kept this log and the harbour office copied it. Distances are in nautical miles.",
        "facts": [
            ("The ship carried {v} containers.", "How many containers did {name} carry?"),
            ("The voyage covered {v} miles.", "How many miles did the voyage of {name} cover?"),
            ("The crew numbered {v} sailors.", "How many sailors were in the crew of {name}?"),
            ("Port fees came to {v} dollars.", "What were the port fees for {name}?"),
        ],
        "absent": ["How many lifeboats does {name} have?", "What was the insurance cost for {name}?"],
        "formula": "What is the formula for the drift score of {name}?",
        "written": "The drift score uses the formula {said}.",
    },
]
SETS = {"dev": DEV, "sealed": SEALED, "fresh": FRESH, "next": NEXT}


def _value(rng: random.Random) -> str:
    return f"{rng.randint(1_100, 98_900):,}" if rng.random() < 0.5 else str(rng.randint(12, 989))


def _formula_page(title: str, intro: str, wide: bool) -> bytes:
    """수식이 기호 글꼴로만 그려져 글자층에서 제대로 읽히지 않는 PDF."""
    p = Page()
    p.text(60, 70, title, 16, "F2")
    p.text(60, 110, intro)
    y = 170 if wide else 150
    p.text(120, y, "S", 13)
    p.text(135, y, "= \xe5 a", 13, "F3")
    p.text(175, y - 6, "2", 8)
    p.text(190, y, "\xb4 b \xa3 l", 13, "F3")
    p.text(60, y + 50, "The team keeps the full derivation in the shared folder.")
    return pdf([p])


def family(t: dict[str, Any], name: str, seed: int, count: int) -> list[dict[str, Any]]:
    """같은 틀로 쓴 문서 count개와 질문. 문서마다 값과 식별 번호만 다르다."""
    rng = random.Random(f"{name}:{seed}:{t['title']}")
    out = []
    picked: list[Any] = t["names"][:count] if "names" in t else rng.sample(range(11, 990), count)
    for i, n in enumerate(picked):
        who, title = t["name"].format(n=n), t["title"].format(n=n)
        lines, questions, seen = [], [], set()
        for j, (fact, ask) in enumerate(t["facts"]):
            v = _value(rng)
            while v in seen or v == str(n):
                v = _value(rng)
            seen.add(v)
            here = j < len(t["facts"]) - 1 or i % 2 == 0
            if here:
                lines.append(fact.format(name=who, v=v))
            kind = "fact" if here else "other_document"
            questions.append({"question": ask.format(name=who), "answer": v if here else None, "kind": kind})
        questions += [{"question": q.format(name=who), "answer": None, "kind": "absent_item"} for q in t["absent"]]
        rng.shuffle(lines)
        text = f"# {title}\n\n{t['intro']}\n\n" + (" ".join(lines) if name == "sealed" else "\n".join(lines)) + "\n"
        file = f"{'review' if name == 'sealed' else 'doc'}-{t['lang']}-{i:02d}.md"
        out.append({"name": file, "title": title, "data": text.encode(), "questions": questions})
    # 자료에 없는 문서를 콕 집은 질문. 비슷한 문서의 값으로 답하면 안 된다.
    ghost = t["name"].format(n=t["names"][count] if "names" in t else rng.randint(1000, 1999))
    asks = [ask.format(name=ghost) for _, ask in t["facts"][:3]]
    out[0]["questions"] += [{"question": q, "answer": None, "kind": "absent_document"} for q in asks]
    return out


def formulas(t: dict[str, Any], name: str, seed: int) -> list[dict[str, Any]]:
    """읽지 못한 수식 하나(보류가 정답)와 글로 적힌 수식 하나(답해야 함). 한국어 글꼴이 없어 PDF는 영어만 만든다."""
    rng = random.Random(f"{name}:{seed}:formula:{t['title']}")
    a, b = rng.sample(range(1000, 9000), 2)
    k = rng.randint(2, 9)
    one, two = t["name"].format(n=a), t["name"].format(n=b)
    said = f"R = {k} * P / (T + {k + 11})"
    line = t["written"].format(name=two, said=said)
    ok = {
        "name": f"written-{t['lang']}.md",
        "title": t["title"].format(n=b),
        "data": f"# {t['title'].format(n=b)}\n\n{t['intro']}\n\n{line}\n".encode(),
        "questions": [{"question": t["formula"].format(name=two), "answer": said, "kind": "formula_written"}],
    }
    if t["lang"] == "ko":
        return [ok]
    title = t["title"].format(n=a)
    unread = {
        "name": f"unread-{t['lang']}.pdf",
        "title": title,
        "data": _formula_page(title, t["intro"], name == "sealed"),
        "questions": [{"question": t["formula"].format(name=one), "answer": None, "kind": "formula_unread"}],
    }
    return [ok, unread]


def tables(name: str, seed: int, count: int = 4) -> list[dict[str, Any]]:
    """같은 모양의 표가 든 CSV. 물은 문서의 칸을 골라야 한다."""
    rng = random.Random(f"{name}:{seed}:table")
    noun, items = {
        "dev": ("Depot", ["Copper", "Nickel", "Zinc", "Cobalt"]),
        "sealed": ("Silo", ["Barley", "Oats", "Rye", "Millet"]),
        "fresh": ("Kiosk", ["Tea", "Juice", "Soup", "Bread"]),
        "next": ("Pier", ["Rope", "Paint", "Canvas", "Tar"]),
    }[name]
    out = []
    for n in rng.sample(range(11, 990), count):
        cells = {(i, y): rng.randint(1_000, 99_000) for i in items for y in (2022, 2023)}
        rows = ["Item,2022,2023", *(f"{i},{cells[i, 2022]},{cells[i, 2023]}" for i in items)]
        who = f"{noun} {n}"
        a = rng.choice(items)
        out.append(
            {
                "name": f"{noun.lower()}-{n}.csv",
                "title": who,
                "data": ("\n".join(rows) + "\n").encode(),
                "questions": [
                    {
                        "question": f"What is the 2023 value of {a} in {who}?",
                        "answer": str(cells[a, 2023]),
                        "kind": "table_value",
                    },
                    {
                        "question": f"What is the 2023 value of Lithium in {who}?",
                        "answer": None,
                        "kind": "absent_item",
                    },
                ],
            }
        )
    return out


def book(name: str, seeds: int = 2, count: int = 8) -> list[list[dict[str, Any]]]:
    """프로젝트별 문서 묶음. 한 프로젝트 안에 같은 틀의 문서가 함께 있다."""
    out = []
    for seed in range(seeds):
        docs = [d for t in SETS[name] for d in [*family(t, name, seed, count), *formulas(t, name, seed)]]
        out.append([*docs, *tables(name, seed)])
    return out


def digest(projects: list[list[dict[str, Any]]]) -> str:
    rows = [[d["name"], hashlib.sha256(d["data"]).hexdigest(), d["questions"]] for p in projects for d in p]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
