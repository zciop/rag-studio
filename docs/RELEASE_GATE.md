# STEP 16 로컬 릴리스 게이트

- [ ] STEP15 코드/CI 병합 및 미검증 항목 확인
- [ ] UI 포함 wheel 빌드 + manifest SHA-256
- [ ] Windows/Linux 깨끗한 venv 실제 설치 및 UI 서버 시작
- [ ] 두 도메인 실제 평가/비교/내보내기 독립 실행, release-smoke.json에 조건·분모·시간·실패
- [ ] 사용자 물리 Windows 설치·과업 완주(소유자 확인)
- [ ] STEP15 독립 사용자 3–5명 결과 기록(소유자 확인)
- [ ] Vercel 1주 운영(소유자 승인에 따라 나중에 진행)
- [ ] 실패/미측정/미지원 공개, GitHub Release 후보 승인 후 공개

정식 릴리스 태그와 GH Release는 이 게이트를 검증한 뒤 만든다. CI 아티팩트는 후보 설치본이며 정식 배포를 의미하지 않는다. 실제 이전 후보의 측정값은 아래에 기록한다. 최신 변경은 재검증 전 미확정.

## 출시 전 회귀 점검

항목마다 통과·실패·미실행을 나눠 보인다. 미실행은 통과로 세지 않고 이유와 다시 실행할 명령을 남긴다. 유료 API와 외부 모델은 부르지 않는다.

```powershell
uv run python scripts/studio_release_regression.py --checklist --out <저장소 밖 폴더> --run static backend frontend e2e
uv run python scripts/studio_release_regression.py --checklist --out <같은 폴더>
uv run python scripts/studio_readme_check.py
```

- `--run`은 묶음을 하나씩 골라도 된다. 둘째 명령은 이미 있는 결과만 읽는다. 코드가 바뀐 뒤의 예전 결과는 쓰지 않는다.
- `--require-all`을 붙이면 미실행이 하나라도 있을 때 실패로 끝난다. 유료 모델, GPU, 사람, 실제 기기 확인은 이 도구가 대신하지 못해 늘 미실행으로 남는다.
- `App.tsx`의 경로와 경로 회귀 목록이 다르면 실패한다.
- `studio_readme_check.py`는 README 두 언어와 영어 데모의 분수·백분율을 증거 파일과 대조한다. 근거를 등록하지 않은 수치를 적으면 실패한다. 측정을 다시 하지는 않는다.
- 품질 목표의 달성·미달은 따로 보인다. 기능 회귀가 통과해도 품질 목표 미달은 그대로 남는다.

## CI #149 실측 증거 (2026-12-03, 1aae682)
[전체 CI 7/7](https://github.com/zciop-nk/rag-studio/actions/runs/47057464499), [Windows 보고서](https://github.com/zciop-nk/rag-studio/actions/runs/47057464499/artifacts/15694319649), [Linux 보고서](https://github.com/zciop-nk/rag-studio/actions/runs/47057464499/artifacts/15695687348). 두 OS 모두 설치, 72문항 실행(36문항×2 구성), 독립 export 두 건 PASS. 사용자 완주율은 null.
| 도메인 | 검색 Top-K | 실행 / 지표 적격 | Recall@5 | MRR@5 | nDCG@5 | 검색 누락 |
|---|---:|---:|---:|---:|---:|---:|
| 합성 사내 규정 | 1 | 20/18 | 0.8333 | 0.8889 | 0.8459 | 4 |
| 합성 사내 규정 | 5 | 20/18 | 0.9444 | 0.9167 | 0.9239 | 1 |
| NASA 파생 문서 | 1 | 16/16 | 1.0000 | 1.0000 | 1.0000 | 0 |
| NASA 파생 문서 | 5 | 16/16 | 1.0000 | 1.0000 | 1.0000 | 0 |

두 OS 동일 검색 지표. 합성 문서 6개/문항 20개(부적격 2개), NASA 문서 8개/문항 16개. 모든 구성 tracked_calls=0, 비용 0. 독립 export는 각 도메인 10문항 순위 일치. Windows 설치 9.11초/도메인 14.828·12.594초, Linux 설치 0.546초/도메인 8.304·6.362초. 이전 설치 검증은 HTML/API이며 새 설치본 브라우저 게이트는 별도로 추가; 최신 CI에서 확인해야 한다. 같은 탐색 문항이며 held-out/실사용 일반화 수치가 아님.
