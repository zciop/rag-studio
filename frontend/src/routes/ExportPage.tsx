// P19 내보내기: ① 구성 ② 형태 ③ 데이터 포함 정책 ④ 사전 점검 ⑤ 패키지 구성 ⑥ 독립 실행 검증 단계
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errorMessage, type ExportInfo, type ExportPreview, type ExportStep, type PipelineVersionInfo } from "../api/client";
import { Modal } from "../components/Modal";
import { formatTime } from "../components/status";
import { Badge, Button, Card, Checkbox, EmptyState, Notice, Segmented, SelectField, Spinner, type Tone } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { useI18n } from "../i18n";
import { tx, sx } from "../i18n/tx";

type Policy = "index_only" | "include_text";

const STEP_TONE: Record<ExportStep["status"], { tone: Tone; mark: string; label: string }> = {
  ok: { tone: "ok", mark: "✓", get label() { return tx("통과"); } },
  warn: { tone: "warn", mark: "!", get label() { return tx("주의"); } },
  fail: { tone: "err", mark: "✕", get label() { return tx("실패"); } },
  pending: { tone: "progress", mark: "…", get label() { return tx("진행 대기"); } },
  not_run: { tone: "neutral", mark: "○", get label() { return tx("아직 안 함"); } },
  skipped: { tone: "neutral", mark: "–", get label() { return tx("건너뜀"); } },
};
const STATUS: Record<ExportInfo["status"], { tone: Tone; label: string }> = {
  queued: { tone: "progress", get label() { return tx("만드는 중"); } },
  built: { tone: "progress", get label() { return tx("생성됨 · 검증 대기"); } },
  failed: { tone: "err", get label() { return tx("검사 실패"); } },
  verified: { tone: "ok", get label() { return tx("검증됨"); } },
  verify_failed: { tone: "err", get label() { return tx("검증 실패"); } },
};

/** 만들기 전에 보이는 실행 버전과 자료 포함 여부. 서버가 알려 주지 않은 값은 —로 둔다. */
function PackageFacts({ p }: { p: ExportPreview }) {
  const r = p.runtime;
  const c = p.contents;
  const inside = (value: boolean | undefined) => (value === undefined ? "—" : value ? tx("들어가요") : tx("안 들어가요"));
  return (
    <Card title={tx("실행 버전과 들어가는 자료")}>
      <dl className="kv">
        <dt>Python</dt>
        <dd className="mono">{r?.python ?? "—"}</dd>
        <dt>{tx("RAG Studio 버전")}</dt>
        <dd className="mono">{r?.studio_version ?? "—"}</dd>
        <dt>{tx("답변 규칙 버전")}</dt>
        <dd className="mono">{r?.answer_rules_version ?? "—"}</dd>
        <dt>{tx("패키지 형식")}</dt>
        <dd className="mono">{r?.package_format ?? "—"}</dd>
        <dt>{tx("설치할 의존성")}</dt>
        <dd>{tx("{0}개", p.dependencies.length)}</dd>
        <dt>{tx("자료 글(청크)")}</dt>
        <dd>{inside(c?.chunk_text)}</dd>
        <dt>{tx("원본 파일")}</dt>
        <dd>{inside(c?.source_files)}</dd>
        <dt>{tx("자료 파일 이름")}</dt>
        <dd>{c ? tx("{0}개", c.document_names) : "—"}</dd>
        <dt>{tx("확인용 질문")}</dt>
        <dd>{c ? tx("{0}개", c.test_questions) : "—"}</dd>
        <dt>{tx("API 키")}</dt>
        <dd>{inside(c?.api_keys)}</dd>
        <dt>{tx("모델 파일")}</dt>
        <dd>{inside(c?.models)}</dd>
      </dl>
    </Card>
  );
}

/** 만든 패키지의 검사 결과와, 새 가상환경에서 샘플 질문을 실제로 실행한 기록. */
function PackageResult({ x }: { x: ExportInfo }) {
  const steps = x.verification.steps;
  const state = (key: string) => {
    const found = steps.find((s) => s.key === key);
    return found ? (STEP_TONE[found.status] ?? STEP_TONE.not_run).label : "—";
  };
  const sample = steps.find((s) => s.sample)?.sample;
  const runtime = x.manifest?.runtime;
  return (
    <>
      <dl className="kv">
        <dt>{tx("비밀값 검사 결과")}</dt>
        <dd>{state("secrets")}</dd>
        <dt>{tx("개인 경로 검사 결과")}</dt>
        <dd>{state("private")}</dd>
        <dt>{tx("실행 버전")}</dt>
        <dd>{runtime ? tx("Studio {0} · 답변 규칙 {1} · Python {2}", runtime.studio_version, runtime.answer_rules_version, runtime.python) : "—"}</dd>
        <dt>{tx("별도 환경 샘플 실행")}</dt>
        <dd>{sample ? tx("실행함") : "—"}</dd>
      </dl>
      {sample && (
        <>
          <pre className="json" tabIndex={0} role="region" aria-label={tx("샘플 실행 명령")}>{sample.command}</pre>
          <p className="verify-steps__msg">
            {sample.kind === "answer" ? sample.result : tx("검색 결과 {0}개를 받았어요.", sample.count)}
            {sample.documents.length > 0 && <>{" "}{tx("근거 자료: {0}", sample.documents.join(", "))}</>}
          </p>
        </>
      )}
    </>
  );
}

export function ExportPage() {
  const { pid = "" } = useParams();
  const qc = useQueryClient();
  const { t } = useI18n();
  const [versionId, setVersionId] = useState<string | null>(null);
  const [policy, setPolicy] = useState<Policy>("index_only");
  const [consent, setConsent] = useState(false);
  const [localAnswer, setLocalAnswer] = useState(false);
  const [externalAnswer,setExternalAnswer]=useState(false);
  const [askConsent, setAskConsent] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);

  const versions = useQuery({ queryKey: ["versions", pid], queryFn: () => api.get<PipelineVersionInfo[]>(`/projects/${pid}/pipelines/default/versions`) });
  const vid = versionId ?? versions.data?.find((v) => v.active)?.id ?? versions.data?.[0]?.id ?? "";
  const body = { version_id: vid || undefined, data_policy: policy, confirm_include_text: consent, enable_local_answer: policy === "include_text" && localAnswer, enable_external_answer:policy==="include_text"&&externalAnswer,confirm_external_export:policy==="include_text"&&externalAnswer };
  const preview = useQuery({
    queryKey: ["export-preview", pid, body],
    enabled: !!vid,
    queryFn: () => api.post<ExportPreview>(`/projects/${pid}/exports:preview`, body),
  });
  const exportsQ = useQuery({
    queryKey: ["exports", pid],
    queryFn: () => api.get<ExportInfo[]>(`/projects/${pid}/exports`),
    refetchInterval: (q) => (q.state.data?.some((x) => x.status === "queued" || (x.status === "built" && x.verification.status !== "failed")) ? 1500 : false),
  });
  const create = useMutation({
    mutationFn: () => api.post<{ export_id: string }>(`/projects/${pid}/exports`, body),
    onSuccess: (r) => {
      setSelected(r.export_id);
      qc.invalidateQueries({ queryKey: ["exports", pid] });
    },
  });
  const reverify = useMutation({
    mutationFn: (xid: string) => api.post(`/projects/${pid}/exports/${xid}:verify`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["exports", pid] }),
  });

  const list = exportsQ.data ?? [];
  const cur = list.find((x) => x.id === selected) ?? list[0];
  const p = preview.data;
  const blockers = p?.blockers ?? [];
  const forms = [tx("Python 패키지"), tx("FastAPI 서버"), t("export.mcpChip"), tx("실행 안내(README)"), "Dockerfile"];

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("내보내기")}</h1>
          <p className="page__sub">{tx("검증한 구성을 RAG Studio 없이 실행되는 폴더로 만들어요. 만든 뒤 새 폴더·새 가상환경에서 실제로 실행해 Studio와 같은 결과인지 확인해요.")}</p>
        </div>
      </header>
      <LoadProblems queries={[versions, exportsQ]} />

      {versions.isLoading ? (
        <Spinner />
      ) : !versions.data?.length ? (
        <Card>
          <EmptyState title={tx("내보낼 구성 버전이 없어요")} body={tx("Builder에서 색인을 만들고 버전으로 저장하세요.")} actions={<Link to={`/projects/${pid}/builder`}>{tx("Builder로")}</Link>} />
        </Card>
      ) : (
        <div className="report">
          <div className="report__main">
            <Card title={tx("만들 패키지")}>
              <SelectField
                id="ex-version"
                label={tx("구성")}
                value={vid}
                onChange={(e) => { setVersionId(e.target.value); setLocalAnswer(false);setExternalAnswer(false); }}
                options={(versions.data ?? []).map((v) => ({ value: v.id, label: `v${v.seq}${v.active ? tx(" (활성)") : ""}${v.note ? ` · ${v.note}` : ""}` }))}
              />
              {p && (
                <p className="muted">
                  {tx("스냅샷 {0} · 색인 {1} · 구성 해시", p.conditions.snapshot_id ?? "—", p.conditions.index_id ?? tx("없음"))}{" "}<span className="mono">{p.conditions.config_hash.slice(0, 12)}</span>
                </p>
              )}
              <div className="field">
                <span className="field__label">{tx("형태")}</span>
                <div className="row wrap" role="group" aria-label={tx("형태")}>
                  {forms.map((f) => (
                    <span key={f} className="chip is-on">
                      {f}
                    </span>
                  ))}
                  <button type="button" className="chip" disabled title={tx("외부 계정 작업이라 소유자 승인이 필요해요(진행 기록 소유자 확인 #12)")}>
                    {tx("GitHub 저장소로 보내기 · 승인 필요")}
                  </button>
                </div>
                <p className="field__hint">{t("export.mcpHint")}</p>
              </div>
              <div className="field">
                <span className="field__label">{tx("데이터")}</span>
                <Segmented<Policy>
                  label={tx("데이터 포함 정책")}
                  value={policy}
                  onChange={(v) => {
                    if (v === "include_text" && !consent) setAskConsent(true);
                    else setPolicy(v);
                    if (v === "index_only") {setLocalAnswer(false);setExternalAnswer(false);}
                  }}
                  options={[
                    { value: "index_only", label: tx("원문 제외 · 색인만") },
                    { value: "include_text", label: tx("원문 포함(청크 글)") },
                  ]}
                />
                <p className="field__hint">{tx("원본 문서 파일은 어떤 경우에도 넣지 않아요. 청크 글을 넣으려면 자료 권한 확인과 별도 동의가 필요해요.")}</p>
              </div>

              {policy === "include_text" && <div className="field"><Checkbox id="ex-local-answer" label={tx("로컬 LLM 답변 포함 (실험)")} checked={localAnswer} onChange={e => {setLocalAnswer(e.target.checked);if(e.target.checked)setExternalAnswer(false);}} aria-describedby="ex-local-hint" /><p id="ex-local-hint" className="field__hint">{tx("지원되는 Qwen 로컬 모델의 LLM 구성이 필요해요. 유료 API는 연결하지 않으며, 인용 계약만 확인해요.")}</p></div>}
              {policy==="include_text"&&<div className="field"><Checkbox id="ex-external-answer" label={tx("외부 LLM 답변 기능 포함 및 실행 시 근거 전송에 동의 (실험)")} checked={externalAnswer} onChange={e=>{setExternalAnswer(e.target.checked);if(e.target.checked)setLocalAnswer(false);}} aria-describedby="ex-external-hint"/><p id="ex-external-hint" className="field__hint">{tx("공식 OpenAI 또는 Anthropic API 구성만 지원해요. 키를 패키지에 넣지 않고 자동 검증은 실제 과금하지 않아요. 독립 실행 시 별도 소유자 인증과 호출 한도가 필요해요.")}</p></div>}
              <h3 className="preflight__title">{tx("내보내기 전 확인")}</h3>
              {preview.isLoading ? (
                <Spinner label={tx("점검 중")} />
              ) : preview.isError ? (
                <Notice tone="err">{errorMessage(preview.error)}</Notice>
              ) : p ? (
                <ul className="preflight__list">
                  {p.checks.map((c) => (
                    <li key={c.key + c.message} className={c.status === "warn" ? "preflight__warn" : undefined}>
                      {c.status === "ok" ? "✓" : "!"} {c.key === "mcp" && c.status === "ok" ? t("export.mcpCheck") : sx(c.message)}
                    </li>
                  ))}
                  {blockers.map((b) => (
                    <li key={b.code} className="preflight__block" role="alert">
                      ✕ {sx(b.message)}
                    </li>
                  ))}
                  <li className="preflight__warn">{tx("○ 독립 실행 검증 · 만든 뒤 자동으로 실행해요")}</li>
                </ul>
              ) : null}
              {create.isError && <Notice tone="err">{errorMessage(create.error)}</Notice>}
              <div className="row case-review__actions">
                <Button onClick={() => preview.refetch()} disabled={preview.isFetching}>
                  {tx("구성 미리보기")}
                </Button>
                <Button variant="primary" disabled={!p || blockers.length > 0 || create.isPending} onClick={() => create.mutate()}>
                  {tx("패키지 만들기")}
                </Button>
              </div>
              <p className="field__hint">{tx("만들면 이어서 새 폴더와 새 가상환경에서 샘플 질문까지 실행해 확인해요.")}</p>
            </Card>

            {p && <PackageFacts p={p} />}

            {p && (
              <Card title={tx("파이썬·명령줄에서 쓰기")}>
                <p>{tx("받은 폴더에서 RAG Studio 없이 바로 실행해요. verify는 Studio에서 저장한 순위·근거 위치·답변·인용과 비교해요.")}</p>
                <pre className="json" tabIndex={0} role="region" aria-label={tx("파이썬·명령줄에서 쓰기")}>{`python rag.py search "${tx("질문")}"\npython rag.py answer "${tx("질문")}" --json\npython rag.py verify\n\nfrom rag import Rag\nRag().search("${tx("질문")}")`}</pre>
              </Card>
            )}

            {p && (
              <Card title={t("export.mcpSectionTitle")}>
                <p>{t("export.mcpSummary")}</p>
                <h3 className="section-title">{t("export.mcpToolsTitle")}</h3>
                <ul className="mcp-tools">
                  <li>{t("export.mcpToolSearch")}</li>
                  <li>{t("export.mcpToolAnswer")}</li>
                  <li>{t("export.mcpToolInfo")}</li>
                </ul>
                <p className="field__hint">{t("export.mcpClients")} · {t("export.mcpOptional")}</p>
                <pre className="json" tabIndex={0}>uv run --with mcp python mcp_server.py</pre>
                <p className="field__hint">{t("export.mcpRunHint")}</p>
              </Card>
            )}

            {p && (
              <Card title={tx("의존성 · 라이선스")}>
                <div className="table-scroll" tabIndex={0}><table className="table">
                  <thead>
                    <tr>
                      <th>{tx("패키지")}</th>
                      <th>{tx("버전")}</th>
                      <th>{tx("라이선스")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {p.dependencies.map((d) => (
                      <tr key={d.name}>
                        <td className="mono">{d.name}</td>
                        <td className="mono">{d.version || "—"}</td>
                        <td>{d.license}</td>
                      </tr>
                    ))}
                  </tbody>
                </table></div>
              </Card>
            )}
          </div>

          <aside className="report__side">
            <Card title={tx("패키지 구성 · 미리보기")}>
              {p ? (
                <pre className="json" tabIndex={0} role="region" aria-label={tx("패키지 파일 구성")}>
                  {[`${p.name}/`, ...p.files.map((f, i) => `${i === p.files.length - 1 ? "└" : "├"} ${f}`)].join("\n")}
                </pre>
              ) : (
                <Spinner />
              )}
            </Card>

            <Card
              title={tx("독립 실행 검증")}
              actions={cur ? <Badge tone={STATUS[cur.status].tone}>{STATUS[cur.status].label}</Badge> : undefined}
            >
              {!cur ? (
                <p className="muted">{tx("패키지를 만들면 새 폴더 · 새 가상환경 · /health·/query · Studio 순위 비교를 차례로 실행해요. 원문 포함 추출형 구성은 /answer의 답변·인용 ID도 비교해요. 모든 단계가 통과해야 ‘검증됨’이에요.")}</p>
              ) : (
                <>
                  <ol className="verify-steps">
                    {cur.verification.steps.map((st) => {
                      const t = STEP_TONE[st.status] ?? STEP_TONE.not_run;
                      return (
                        <li key={st.key}>
                          <span className={`verify-steps__mark verify-steps__mark--${t.tone}`} aria-label={t.label}>
                            {t.mark}
                          </span>
                          <span>
                            {sx(st.label)}
                            {st.seconds !== undefined && st.status === "ok" && <span className="muted">{" "}{tx("· {0}초", st.seconds)}</span>}
                            {(st.message || st.detail) && <span className="verify-steps__msg">{sx(st.message || st.detail)}</span>}
                            {st.diffs?.map((d) => (
                              <span key={d.question} className="verify-steps__msg">
                                {tx("“{0}” {1}위부터 달라요 — Studio {2} / 패키지 {3}", d.question, d.first_diff_rank, d.studio.join(", "), d.export.join(", "))}
                              </span>
                            ))}
                          </span>
                        </li>
                      );
                    })}
                  </ol>
                  <PackageResult x={cur} />
                  {cur.verification.status === "failed" && <Notice tone="err">{tx("검증에 실패했어요. 패키지는 지우지 않았어요. 실패한 단계의 이유를 확인하고 다시 검증해 주세요. 오프라인이면 의존성 설치(새 venv) 단계에서 실패할 수 있어요.")}</Notice>}
                  <div className="row wrap">
                    {cur.status !== "queued" && cur.status !== "failed" && (
                      <a className="btn btn--secondary btn--sm" href={`/api/v1/projects/${pid}/exports/${cur.id}/download`} download={`${cur.name}.zip`}>
                        {tx("zip 내려받기")}
                      </a>
                    )}
                    {(cur.status === "verified" || cur.status === "verify_failed") && (
                      <Button size="sm" onClick={() => reverify.mutate(cur.id)} disabled={reverify.isPending}>
                        {tx("다시 검증")}
                      </Button>
                    )}
                  </div>
                  {cur.verification.verified_dir && <p className="field__hint">{tx("검증한 폴더:")}{" "}<span className="mono">{cur.verification.verified_dir}</span></p>}
                </>
              )}
            </Card>

            {list.length > 1 && (
              <Card title={tx("내보내기 기록")}>
                <ul className="cause-list">
                  {list.map((x) => (
                    <li key={x.id}>
                      <button type="button" className="link" onClick={() => setSelected(x.id)}>
                        {x.name} · {formatTime(x.created_at)}
                      </button>
                      <Badge tone={STATUS[x.status].tone}>{STATUS[x.status].label}</Badge>
                    </li>
                  ))}
                </ul>
              </Card>
            )}
          </aside>
        </div>
      )}

      <Modal
        open={askConsent}
        onOpenChange={setAskConsent}
        title={tx("청크 글(원문 일부)을 패키지에 넣을까요?")}
        description={tx("패키지를 받는 사람이 자료 내용을 볼 수 있어요. 자료를 외부로 내보낼 권한이 있는지 먼저 확인하세요. 원본 문서 파일은 넣지 않아요.")}
        footer={
          <>
            <Button onClick={() => setAskConsent(false)}>{tx("취소")}</Button>
            <Button
              variant="primary"
              disabled={!consent}
              onClick={() => {
                setPolicy("include_text");
                setAskConsent(false);
              }}
            >
              {tx("원문 포함으로 바꾸기")}
            </Button>
          </>
        }
      >
        <Checkbox id="ex-consent" label={tx("자료 권한을 확인했고, 청크 글을 패키지에 넣는 데 동의해요")} checked={consent} onChange={(e) => setConsent(e.target.checked)} />
      </Modal>
    </div>
  );
}
