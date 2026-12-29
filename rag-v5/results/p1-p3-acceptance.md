# P1~P3 완료 조건 대조 (2026-12-29)

기준 코드: main `9fd4779`에 이 브랜치(`feat/v5-p1-p3-gaps`)의 수정을 더한 것. 외부 모델 호출 0회, 비용 0원.
조건은 공개 문서(`docs/P1_*.md`, `docs/P2_*.md`), `rag-v5/STATE.md`와 카드에서 뽑아 짧게 다시 적었다. 한 줄이 조건 하나다. 조건을 어디서 끊을지는 이 문서에서 정한 것이므로, 아래 비율은 이 표 안에서만 뜻이 있다.

- **충족**: 코드와 시험으로 확인했다. `(이번)`은 이 브랜치에서 채운 것이다.
- **남음**: 무료·로컬로 할 수 있지만 아직 하지 않았다.
- **막힘**: 실제 계정, 유료 호출, 실제 사용자·스캔, 다른 기기가 있어야 확인할 수 있다.
- **미달**: 쟀지만 목표에 못 미쳤다. 목표와 분모를 바꾸지 않고 그대로 둔다.

## 집계

| 묶음 | 조건 | 충족 | 남음 | 막힘 | 미달 |
|---|---|---|---|---|---|
| P1-01 | 10 | 9 | 0 | 1 | 0 |
| P1-02 | 10 | 8 | 1 | 1 | 0 |
| P1-03 | 8 | 6 | 1 | 1 | 0 |
| P2-01 | 8 | 4 | 0 | 1 | 3 |
| P2-01b | 6 | 4 | 0 | 1 | 1 |
| P2-02 | 7 | 6 | 0 | 1 | 0 |
| P3-01 | 11 | 9 | 0 | 1 | 1 |
| P3-02 | 5 | 4 | 0 | 1 | 0 |
| P3-03 | 5 | 4 | 0 | 1 | 0 |
| P3-04 | 7 | 5 | 1 | 1 | 0 |
| P3-05 | 6 | 5 | 1 | 0 | 0 |
| P3-06 | 6 | 5 | 0 | 1 | 0 |
| **합계** | **89** | **69** | **4** | **11** | **5** |

충족에는 시험용 응답(MOCK)으로만 확인한 조건이 들어 있다. 그런 줄에는 MOCK이라고 적었고, 실제 모델로 되는지는 막힘 줄에 따로 있다.

## P1-01 평가와 자동 최적화

| 조건 | 판정 | 근거 |
|---|---|---|
| 한 단계씩 바꾸고 탐색은 dev만 쓴다 | 충족 | `test_optimize.py::test_real_stages_change_one_thing_at_a_time`, `test_final_questions_are_used_once_and_never_in_search` |
| 마지막 후보 하나만 최종 문항에서 한 번 잰다 | 충족 | `test_optimize.py::test_stages_then_one_final_test_then_approval_and_rollback` |
| 확실한 개선이 아니면 기준을 유지한다 | 충족 | `test_optimize.py::test_small_or_uncertain_final_result_keeps_baseline` |
| 안전 퇴행이 있으면 막는다 | 충족 | `test_optimize.py::test_new_answers_to_unanswerable_questions_block_a_candidate`, `test_answer_errors_count_as_failures_and_lost_answers` |
| 승인해야 바뀌고 되돌릴 수 있다 | 충족 | 위 두 번째 줄의 시험, `step102-optimize.spec.ts` |
| 실패 0점, 미지원, 미실행을 섞지 않는다 | 충족 | `test_optimize.py::test_overall_f1_counts_abstention`, `test_step09.py::test_external_jsonl_answer_only_is_na` |
| 사람 점수를 자동 지표와 섞지 않는다 | 충족 | `test_optimize.py::test_human_score_is_stored_apart_from_automatic_metrics` |
| 언어가 다른 질문은 의미 검색만 쓴다 | 충족 | `test_optimize.py::test_cross_language_question_uses_dense_only` |
| 답변 규칙이 섞인 실험은 우열을 가리지 않고 이유를 보인다 | 충족 (이번) | `test_experiments.py::test_candidates_scored_under_different_answer_rules_are_not_compared`, `step120-mixed-rules.spec.ts` |
| 의미 채점과 여러 사람의 평가를 비교한 자료 | 막힘 | 실제 사람과 판정 모델이 필요하다 |

## P1-02 외부 자료와 외부 RAG

| 조건 | 판정 | 근거 |
|---|---|---|
| 바뀐 자료만 새 개정본이 되고 출처·해시를 남긴다 | 충족 | `test_feeds.py::test_web_pages_become_sources_with_origin_and_only_changes_are_stored` |
| 사라지거나 끊긴 응답이 자료를 지우지 않는다 | 충족 | `test_feeds.py::test_missing_page_keeps_the_document_and_says_so`, `test_cut_off_responses_are_not_stored` |
| 허용한 폴더 밖, 사설 주소, 막힌 이동은 읽지 않는다 | 충족 | `test_feeds.py::test_folder_reads_only_allowed_places_and_skips_unchanged_files`, `test_private_addresses_are_never_contacted` |
| 외부 수집은 설정과 동의가 모두 있어야 한다 | 충족 | `test_feeds.py::test_external_sync_needs_settings_consent_and_allowed_host` |
| 읽기 도구만 연결한다 | 충족 | `test_feeds.py::test_only_read_tools_are_accepted` |
| 외부 프로그램은 질문만 받고 기본은 꺼져 있다 | 충족 | `test_external_program.py::test_real_program_is_evaluated_with_only_the_question`, `test_programs_are_off_by_default_and_need_consent` |
| 원문과 정확히 맞는 근거만 위치로 인정한다 | 충족 | `test_external_program.py::test_quotes_must_match_one_place_exactly` |
| 실행 기록은 미리 본 내용만 보내고, 여러 명 평가는 익명으로 따로 센다 | 충족 | `test_external_program.py::test_trace_preview_hides_text_and_sending_needs_the_same_preview`, `test_crowd_review_is_anonymous_and_kept_apart` |
| 가져온 문서를 하나씩 지우는 화면 | 남음 | 화면도 API도 없다. 삭제 의미가 P4-08의 완전 삭제와 겹쳐 이번에 만들지 않았다 |
| 실제 Tavily·Composio·LangSmith·Toloka 연결 | 막힘 | 계정이 필요하다. 지금 시험은 이 PC의 시험 서버(MOCK)다 |

## P1-03 제품 화면과 독립 실행

| 조건 | 판정 | 근거 |
|---|---|---|
| 네 입구(파이썬·명령줄·HTTP·MCP)가 같은 결과를 낸다 | 충족 | `test_export_standalone.py::test_every_entrance_gives_the_same_ranks_places_and_answers` |
| 비교할 것이 없으면 검증됨으로 적지 않는다 | 충족 | `test_export_standalone.py::test_package_without_rag_py_is_not_reported_as_checked` |
| 모델을 받은 뒤에는 인터넷 없이 켜진다 | 충족 | `test_export_standalone.py::test_cached_model_file_is_read_without_the_network` |
| 화면을 영어로 모두 쓸 수 있다 | 충족 | `step104-product.spec.ts`, `step99-i18n-complete.spec.ts`, `i18n.test.tsx` |
| 잰 적 없는 목표를 통과로 보이지 않는다 | 충족 | `test_product_contract.py`, `step104-product.spec.ts` |
| 목록 하나만 실패해도 빈 목록처럼 보이지 않는다 | 충족 | `LoadProblems`, `step104-product.spec.ts` |
| 내려받는 보고서와 README까지 영어로 | 남음 | README 일부와 드문 실행 기록은 한국어다. 내보내기 파일은 다른 작업(P5) 담당이라 고치지 않았다 |
| macOS에서 앱 사용, 실제 화면 읽기 프로그램 | 막힘 | 기기와 실제 사용자가 필요하다 |

## P2-01 전체 벤치마크

수치는 `docs/P2_01_BENCHMARK.md`의 기록이다. 이번에 다시 재지 않았다.

| 조건 | 판정 | 근거 |
|---|---|---|
| 인용 위치 100% | 충족 | 추출형 1,855/1,855 |
| 핵심 사실 90% 이상 | 미달 | 한국어 256/300, 영어 241/300, 표 23~27/100 |
| 근거 없는 답 2% 이하 | 미달 | 한국어 5/100, 영어 89/200 |
| 자동 개선 성공 70% 이상 | 미달 | 6/10. 응답 시간을 최종 문항 전에 보는 수정은 뒤에 들어갔지만(`test_optimize.py::test_slow_winner_is_dropped_before_the_final_questions`) 같은 10가지로 다시 재지 않았다 |
| 필수 회귀 0 | 충족 | 보호 회귀 기록. 이번 실행은 아래 '회귀 확인' |
| 예산 초과 0 | 충족 | MOCK 제공자. `test_budget_reservations.py::test_two_projects_cannot_reserve_same_app_budget` |
| 목표와 실패 목록을 재기 전에 고정하고 표본이 빠지면 통과로 적지 않는다 | 충족 | `test_benchmark.py` |
| 로컬 7B 생성 모델의 답변 | 막힘 | CPU에서 60초 한도를 넘는다 |

## P2-01b 독해 게이트

| 조건 | 판정 | 근거 |
|---|---|---|
| 구성에서 켜고 질문·평가가 같은 게이트를 쓴다 | 충족 | `test_audit_reader_and_tags.py::test_node_setting_runs_the_reader_in_query_and_evaluation` |
| 닫히면 생성 모델을 부르지 않는다 | 충족 | `test_audit_reader_and_tags.py::test_closed_gate_skips_the_language_model` |
| 모델이 없으면 무엇을 설치할지 알린다 | 충족 | `test_audit_reader_and_tags.py::test_missing_model_says_what_to_install_instead_of_always_abstaining` |
| 추론이 실패하면 보류한다 | 충족 | `test_reader_onnx.py::test_gate_inference_failure_abstains` |
| 새 문항에서 핵심 사실 90%와 근거 없는 답 2%를 함께 채운다 | 미달 | 한국어 93.3%·4%, 영어 92.7%·5.5% |
| 변환 모델의 라이선스 확인 | 막힘 | 배포한 곳에 표기가 없다. 소유자 판단이 필요하고 기본은 꺼져 있다 |

## P2-02 실제 호출 준비

| 조건 | 판정 | 근거 |
|---|---|---|
| 직결 주소만 쓰고 제3자 라우터는 거절한다 | 충족 | `test_nemotron_vl_adapter.py::test_third_party_router_or_other_endpoints_are_not_direct` |
| 키는 이름만 저장하고 기록에 남기지 않는다 | 충족 | `test_nemotron_vl_adapter.py::test_nebius_preset_is_direct_opt_in_and_stores_env_name_only`, `test_audit_paid_calls.py::test_receipt_keeps_what_the_plan_promises_without_text_or_keys` |
| 관문 하나라도 막히면 호출 0회 | 충족 | `test_nemotron_vl_adapter.py::test_gates_block_before_any_network_call` |
| 보내기 전에 쪽·최대 비용·막는 이유를 보인다 | 충족 | `test_audit_paid_calls.py::test_preview_shows_cost_and_blockers_without_any_call` |
| 도중에 실패해도 읽은 쪽은 다시 보내지 않는다 | 충족 | `test_audit_paid_calls.py::test_paid_pages_survive_a_later_failure` |
| 금액을 모르는 호출이 있으면 다음 유료 호출을 막는다 | 충족 | `test_audit_paid_calls.py::test_unknown_charge_still_locks_until_the_owner_settles_it` |
| 실제 연결 확인, 판정자 측정, 답변 재측정, 스캔 표 비교 | 막힘 | 유료 호출이고 승인이 없다. 실호출 0회 |

## P3-01 숫자 근거

| 조건 | 판정 | 근거 |
|---|---|---|
| 연도 머리글이 바뀌면 어느 경로도 확정하지 않는다 | 충족 | `test_number_evidence_policy.py::test_swapped_year_headers_are_a_conflict_on_both_paths` |
| 행·열이 바뀐 값을 확정하지 않는다 | 충족 (이번 보강) | 이름이 같은 소계 두 줄: `test_number_evidence_boundaries.py::test_swapped_subtotal_rows_are_not_verified` |
| 통화·단위·배수·소수점·부호 | 충족 (이번 보강) | 퍼센트 표시가 빠져 있었다: `test_percent_sign_is_part_of_the_value`, `test_percent_cell_said_as_money_is_withheld` |
| 소계와 합계 | 충족 (이번) | 소계가 둘인 바른 표를 어긋났다고 하던 결함: `test_correct_scan_with_two_subtotals_adds_up`, `test_any_misread_value_in_a_subtotal_scan_is_never_verified` |
| 합쳐진 칸 | 충족 (이번) | 세로 묶음과 가로 연도 머리글: `test_merged_row_group_with_the_wrong_owner_is_not_answered`, `test_merged_year_header_with_the_wrong_width_is_review` |
| 글자층 없는 스캔 값은 확인 전에 쓰지 않는다 | 충족 | `test_cell_review.py::test_scanned_cell_is_answered_only_after_a_person_approves_it` (MOCK) |
| 모두 맞는 값은 확정하고 칸을 인용한다 | 충족 | `test_number_evidence_policy.py::test_matching_value_period_and_unit_is_verified_and_cited` |
| 추출형·생성형이 같은 정책을 쓴다 | 충족 (이번 보강) | 표에도 근거에도 없는 생성 숫자가 통과하던 결함: `test_generated_number_that_is_nowhere_in_the_evidence_is_withheld`. 배수·반올림은 막지 않는다: `test_compound_korean_amount_is_one_number` |
| 충돌은 양쪽을 보이고 승인할 수 없다 | 충족 | `test_cell_review.py::test_conflicting_cell_can_never_be_approved`, `HeldCells.test.tsx` |
| 새 문서에서 정답 수를 늘린다 | 미달 | 봉인 400문항 `기준+표 계산` 맞음 171 → 169, 틀림 210 → 179, 보류 19 → 52 |
| 실제 비전·생성 모델의 답으로 확인 | 막힘 | 유료 호출이 필요하다 |

## P3-02 실패 원인

| 조건 | 판정 | 근거 |
|---|---|---|
| 앞선 실패 114개를 문항별로 대조한다 | 충족 | `results/p3-02-failures-400.json` |
| 원인은 관찰에 기댄 가설로만 적는다 | 충족 | `test_failure_case.py::test_each_failure_kind_is_a_hypothesis_backed_by_observations` |
| 가설 → 실험 → 결과를 잇는다 | 충족 | `test_failure_case.py::test_wrong_answer_is_analysed_reproduced_and_tested` |
| 최종 시험 문항으로 고치지 않는다 | 충족 | `test_failure_case.py::test_test_split_is_never_used_for_experiments` |
| 자동 분류한 원인을 사람이 확인한 자료 | 막힘 | 실패 219개의 원인은 자동 분류다 |

## P3-03 인용에서 원본까지

| 조건 | 판정 | 근거 |
|---|---|---|
| 답부터 원본·칸·모델까지 실행 하나로 이어진다 | 충족 | `test_failure_case.py::test_evidence_chain_follows_one_run_from_source_to_claim`, `step111-evidence-loop.spec.ts` |
| 위치를 모르면 강조를 지어내지 않는다 | 충족 | `HeldCells.test.tsx`, `sourceLink.test.ts` |
| 지난 개정본임을 알린다 | 충족 | `CellComparison.test.tsx`(과거 버전은 보기만), `EvidenceChain.tsx` |
| 보류하면 이유와 필요한 자료를 알린다 | 충족 | `step110-held-cells.spec.ts` |
| 실제 스캔 문서로 전체 흐름 확인 | 막힘 | 실제 스캔과 판독 모델이 필요하다 |

## P3-04 영역 복구

| 조건 | 판정 | 근거 |
|---|---|---|
| 문서 종류마다 손실 위치와 이유를 찾는다 | 충족 | `test_region_recovery.py::test_each_loss_is_found_with_place_and_reason` |
| 표와 여러 단은 이 컴퓨터에서 복구한다 | 충족 (이번 보강) | 표 위의 단위 줄을 제목으로 읽어 단위와 제목을 함께 잃던 결함: `test_unit_line_above_a_table_is_kept_as_the_unit` |
| 고른 영역만 보내고 나머지는 그대로 둔다 | 충족 | `test_region_recovery.py::test_only_the_chosen_region_is_sent_and_other_text_stays` (MOCK) |
| 정상 문서는 판독기를 부르지 않는다 | 충족 | `test_region_recovery.py::test_normal_document_and_local_regions_never_reach_a_reader` |
| 읽은 값은 사람이 확인해야 답에 쓴다 | 충족 | `test_region_recovery.py::test_scan_is_held_until_a_person_approves_it`, `step112-recovery-routing.spec.ts` (MOCK) |
| 실패하거나 취소한 다시 읽기 뒤 앞 개정본으로 자동 복귀 | 남음 | 앞 개정본은 지워지지 않지만 '현재'는 읽지 못한 새 개정본을 가리킨다. 모든 다시 읽기에 공통된 동작이라 따로 정해야 한다 |
| 실제 스캔과 실제 모델 | 막힘 | 유료 호출이나 실제 자료가 필요하다 |

## P3-05 경로 고르기

| 조건 | 판정 | 근거 |
|---|---|---|
| 확실한 계산은 로컬에서 하고, 이유를 남긴다 | 충족 | `test_routing.py::test_only_plain_arithmetic_is_calculated`, `test_rag_is_skipped_only_when_it_is_clear` |
| 개인정보가 있으면 외부 전송 0회 | 충족 | `test_region_recovery.py::test_personal_data_near_the_region_is_never_sent`, `test_routing.py::test_personal_data_in_sources_blocks_the_larger_model` |
| 예산이 없으면 외부 전송 0회이고 로컬은 계속 된다 | 충족 (이번) | `test_region_recovery.py::test_spent_budget_sends_nothing_and_local_recovery_still_works` |
| 승인 뒤 취소·차단·한도 축소가 있으면 보내지 않는다 | 충족 (이번) | `test_region_recovery.py::test_change_after_approval_and_before_the_job_runs_sends_nothing` |
| 보류를 늘려 호출만 줄인 구성은 채택하지 않는다 | 충족 | `test_routing.py::test_saving_calls_by_holding_more_is_not_adopted` |
| 고른 구조가 실제로 더 나은지 평가 | 남음 | 자료 종류별 비교가 필요하다. 이번에 하지 않았다 |

## P3-06 실행 모드와 비교

| 조건 | 판정 | 근거 |
|---|---|---|
| 모드마다 부를 수 있는 제공자를 나누고, 모르는 값은 LOCAL로 본다 | 충족 | `test_region_recovery.py::test_run_mode_limits_which_provider_can_be_called` |
| 승인 없는 호출 0회 | 충족 | `test_region_recovery.py::test_external_reader_needs_confirmation_and_sends_one_region` (MOCK) |
| 같은 문서·문항으로 여러 조건을 비교하고 추정과 측정을 나눈다 | 충족 | `results/p3-06-recovery-{dev,val,sealed}.json` (판독은 MOCK) |
| 설정 값을 검사하고 키 값을 보이지 않는다 | 충족 | `step02.spec.ts`, `ModelsSettings.tsx`(환경 변수 이름만 받음) |
| 저장하지 않고 설정을 떠나면 묻는다 | 충족 (이번) | `UnsavedGuard.test.tsx`, `step120-unsaved-settings.spec.ts`. 프로젝트 설정과 앱의 일반·비용·보안·컴퓨팅. 제공자를 새로 적는 칸은 제외 |
| 같은 문항을 실제 모델로 측정 | 막힘 | 유료 호출이 필요하다 |

## 이번에 찾아 고친 결함

모두 지어낸 표로 재현했고, 고치기 전에 실패하는 시험을 먼저 썼다.

| 결함 | 고치기 전 | 고친 뒤 |
|---|---|---|
| 소계가 둘 이상인 바른 표 | 앞 소계를 다시 더해 어긋났다고 표시. 글자층이 없으면 표 대부분이 승인도 못 하는 '값 충돌' | 더한 줄을 찾아 맞으면 확인. 한 칸이라도 틀리면 확인하지 않음 |
| 이름이 같은 소계 두 줄이 바뀐 표 | 확인됨 | 값 충돌 |
| 합쳐진 묶음의 주인이 틀린 줄 | 확인됨. 다른 묶음의 값으로 답함 | 원문 같은 줄에 다른 이름이 있으면 충돌, 분명하지 않으면 사람이 확인 |
| 합쳐진 연도 머리글의 너비를 틀리게 읽음 | 이름이 같은 열이 둘 생겨도 확인됨 | 확인 필요 |
| 30%를 30으로, 30%p를 30%로 읽음 | 확인됨 | 값 충돌. 행이나 열 이름이 비율이면 표시가 없어도 허용 |
| 생성한 답이 표에도 근거에도 없는 수를 말함 | 그대로 답함 | 보류하고 물은 칸을 보여 줌 |
| 비율 칸을 금액이나 %p로 말함 | 그대로 답함 | 보류 |
| 로컬 복구에서 표 위의 단위 줄 | 표 제목으로 읽어 제목과 단위를 모두 잃음 | 단위로 저장하고 그 윗줄을 제목으로 씀 |

추출형 답의 규칙(`ANSWER_RULES_VERSION` 9)은 바꾸지 않았다. 생성형 답은 숫자 확인이 달라졌지만 번호가 같으므로, 이 변경 전후의 생성형 평가 점수는 바로 비교하지 않는다. 표가 단위를 말하지 않으면 배수가 맞는지 알 수 없어, 다른 칸에 있는 수인지 먼저 본다. 표 확인 규칙은 문서를 읽을 때 적용되므로, 이미 읽어 둔 표는 다시 읽어야 새 판정을 받는다.

**알고 있는 한계**: 뒤에 붙은 음수 표시('30-')는 30으로 읽고 확인됨으로 둔다. 묶음 이름이 가운데 줄에 적힌 표는 위쪽 줄이 '확인 필요'로 남는다. 원문에 없는 묶음 이름은 맞는지 판단하지 않는다. 생성형 답의 새 확인은 정해 둔 답(MOCK)으로만 시험했고, 실제 생성 모델의 답이 얼마나 더 보류되는지는 재지 않았다(—).

## 회귀 확인 (Windows 11, Python 3.12.10, 외부 호출 0회)

| 검사 | 결과 |
|---|---|
| 백엔드 전체(4묶음) | 2,050 통과, 0 실패, 15 건너뜀 |
| 프론트 단위 시험 | 129 통과 |
| 관련 E2E | 48개 통과(전체 E2E는 돌리지 않음) |
| 복구 비교 개발 자료 36문서 104문항 | main `9fd4779`와 여섯 조건의 문항별 결과가 모두 같음(판독은 MOCK) |
| 앞서 만든 독립 자료 2,486문항(회귀 확인만, 추출형 답) | main과 문항별 결과가 모두 같음. 맞음 484 · 틀림 729 · 보류 387 / 1,600, 답 없는데 답함 300 / 886 |
| 공개 자료 전체 기준선, P3 봉인 400문항, P2-01 벤치마크 | 미실행. 자료나 모델이 저장소 밖에 있어 새로 받지 않았고, 봉인 자료는 다시 열지 않았다 |

복구 비교의 지금 값은 저장된 `p3-06-recovery-dev.json`과 다르다. 기준은 맞음 16·틀림 44·보류 8에서 16·22·30으로, 로컬 복구는 36·21·11에서 40·6·22로 바뀌었다. main 코드로 돌려도 같은 값이 나오므로 이번 변경이 아니라 그 뒤 병합된 답변 규칙(규칙 9)의 영향으로 본다. 저장된 파일은 그때의 기록이라 고치지 않았다.
