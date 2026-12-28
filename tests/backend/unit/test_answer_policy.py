"""입증되지 않은 답변 규칙은 사람이 켤 때만 작동하고, 자동으로는 켜지거나 채택되지 않는다."""

from __future__ import annotations

from typing import Any

import pytest

from rag_studio.application import optimize_plan, pipelines, research_plan
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.errors import DomainError
from rag_studio.runtime import answer_policy
from rag_studio.runtime.nodes import REGISTRY, AnswerExtractiveP, validate_spec


def spec(**params: Any) -> dict[str, Any]:
    raw = pipelines.guided_template(embedder="hash")
    raw["nodes"].append({"id": "ans", "type": "answer.extractive", "params": params})
    last = next(n["id"] for n in raw["nodes"] if n["type"].startswith("retrieve."))
    raw["edges"] += [["q", "ans"], [last, "ans"]]
    raw["lanes"]["online"].append("ans")
    return raw


def test_every_experimental_rule_is_a_setting_that_starts_off():
    fields = AnswerExtractiveP.model_fields
    for rule in answer_policy.EXPERIMENTAL:
        assert fields[rule].default is False and "(실험)" in (fields[rule].title or "")
    assert not answer_policy.STANDARD & set(fields)  # 기본 규칙은 설정으로 끄지 않는다
    assert answer_policy.active(AnswerExtractiveP.model_validate({})) == answer_policy.STANDARD
    on = AnswerExtractiveP.model_validate({"other_topic": True})
    assert answer_policy.active(on) == answer_policy.STANDARD | {answer_policy.OTHER_TOPIC}


def test_turning_a_rule_on_is_a_different_configuration():
    assert PipelineSpec(**spec()).config_hash() != PipelineSpec(**spec(other_topic=True)).config_hash()


def test_automatic_candidates_never_turn_an_experimental_rule_on():
    raw = spec()
    assert not [e for e in validate_spec(pipelines.parse_spec(raw))]
    made = [
        c["spec"]
        for stage in ("embedding", "search", "rerank", "generation")
        for c in optimize_plan.candidates(raw, stage, 5, embedders=["hash"], cross_models=[])
    ]
    changed = [m for m in made if next(n for n in m["nodes"] if n["id"] == "ans")["params"]]
    assert len(made) > 5 and changed  # 답변 설정을 바꾸는 후보도 실제로 있어야 뜻이 있다
    assert all(not answer_policy.switched_on(m) for m in made)
    for names in research_plan.GENERATION_PARAMS.values():
        assert not answer_policy.EXPERIMENTAL & set(names)
    assert REGISTRY["answer.extractive"].params is AnswerExtractiveP


@pytest.mark.parametrize("rule", sorted(answer_policy.EXPERIMENTAL))
def test_a_candidate_that_adds_an_experimental_rule_is_refused(rule: str):
    with pytest.raises(DomainError) as e:
        pipelines.refuse_experimental(spec(), spec(**{rule: True}))
    assert e.value.code == "EXPERIMENTAL_NOT_ADOPTABLE" and e.value.details == {"rules": [rule]}
    with pytest.raises(DomainError):
        pipelines.refuse_experimental(None, spec(**{rule: True}))
    # 사람이 이미 켜 둔 규칙은 그대로 이어 간다
    pipelines.refuse_experimental(spec(**{rule: True}), spec(**{rule: True, "max_sentences": 1}))
