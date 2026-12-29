// P10 평가셋: 검수 진행 · split 현황 · 경고(근거 없음·중복 의심) · 질문 표
import { useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiUpload, errorMessage, type DatasetInfo, type EvalCaseItem, type ImportResult, type JobInfo, type LeakReport } from "../api/client";
import { FLAG, MakeQuestions, ReadinessCard } from "../features/auto/AutoEvaluationCard";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { Badge, Button, Card, EmptyState, Notice, Segmented, SelectField, Spinner, TextField, type Tone } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { formatNumber } from "../i18n/format";
import { tx, useLang, sx, errorText } from "../i18n/tx";

type Filter = "all" | "flagged" | "draft" | "no_gold" | "excluded";

export const QTYPE_LABEL: Record<string, string> = {
  get fact() { return tx("사실"); },
  get fact_en() { return tx("사실(영어)"); },
  get comparison() { return tx("비교"); },
  get temporal() { return tx("시간 비교"); },
  get table() { return tx("표"); },
  get multi_hop() { return tx("복합"); },
  get reasoning() { return tx("추론"); },
  get conflict() { return tx("충돌"); },
  get cross_lingual() { return tx("다국어"); },
  get cross_language() { return tx("다른 언어로 묻기"); },
  get cloze() { return tx("빈칸(자동)"); },
  get procedure() { return tx("절차"); },
  get context() { return tx("맥락"); },
  get troubleshooting() { return tx("문제 해결"); },
  get condition() { return tx("조건 판단"); },
  get exception() { return tx("예외"); },
  get numerical() { return tx("수치 계산"); },
  get causal() { return tx("인과"); },
  get cross_document() { return tx("문서 간 결합"); },
  get unanswerable() { return tx("답변 불가"); },
  get false_premise() { return tx("잘못된 전제"); },
  get adversarial() { return tx("적대적 입력"); },
};
const DIFFICULTY_LABEL: Record<string, string> = {
  get easy() { return tx("쉬움"); }, get medium() { return tx("보통"); }, get hard() { return tx("어려움"); },
};
export const ORIGIN_LABEL = { get human() { return tx("사람 작성"); }, get generated() { return tx("자동 생성"); }, get imported() { return tx("가져옴"); } } as const;

export function reviewBadge(c: EvalCaseItem): { tone: Tone; label: string } {
  if (c.review_status === "excluded") return { tone: "neutral", label: tx("제외") };
  if (c.review_status === "reviewed") return { tone: "ok", label: tx("검수 완료") };
  if (c.answerable && c.gold_locators.length === 0 && !c.answer_only) return { tone: "warn", label: tx("근거 없음") };
  return { tone: "progress", label: c.origin === "generated" ? tx("자동 생성 · 미검수") : tx("미검수") };
}

export function DatasetsPage() {
  useLang();
  const { pid = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const [filter, setFilter] = useState<Filter>("all");
  const [importOpen, setImportOpen] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [typeFilter, setTypeFilter] = useState("");
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkConfirmed, setBulkConfirmed] = useState(false);
  const [newName, setNewName] = useState(tx("기준 평가셋"));

  const datasets = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`/projects/${pid}/datasets`), refetchInterval: q => q.state.data?.some(d=>d.active_ai_jobs?.length) ? 1500 : false });
  const list = datasets.data ?? [];
  const did = params.get("ds") ?? list.find((d) => !d.frozen)?.id ?? list[0]?.id ?? "";
  const ds = list.find((d) => d.id === did);
  const cases = useQuery({
    queryKey: ["cases", pid, did],
    enabled: !!did,
    queryFn: () => api.get<EvalCaseItem[]>(`/projects/${pid}/datasets/${did}/cases`),
  });
  const leaks = useQuery({
    queryKey: ["leaks", pid, did],
    enabled: !!did,
    queryFn: () => api.get<LeakReport>(`/projects/${pid}/datasets/${did}/leaks`),
  });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["datasets", pid] });
    qc.invalidateQueries({ queryKey: ["cases", pid] });
    qc.invalidateQueries({ queryKey: ["leaks", pid] });
  };
  const questions = useRef<HTMLDivElement>(null);
  const onQuestionsMade = () => { void qc.invalidateQueries({ queryKey: ["datasets", pid] }); void qc.invalidateQueries({ queryKey: ["cases", pid] }); };
  const onErr = (e: unknown) => toast({ tone: "err", message: errorMessage(e) });
  const [recoverConfirm, setRecoverConfirm] = useState(false);
  const recover = useMutation({mutationFn:()=>api.post(`/projects/${pid}/datasets/${did}:recover-ai`,{confirmed:recoverConfirm}),onSuccess:()=>{setRecoverConfirm(false);refresh();},onError:onErr});

  const bulkPreview = useMutation({
    mutationFn: () => api.post<{ token: string; eligible: { id: string; question: string; answer: string }[]; skipped: { id: string; reason: string }[] }>(`/projects/${pid}/datasets/${did}:bulk-review-preview`, {}),
    onSuccess: () => { setBulkConfirmed(false); setBulkOpen(true); },
    onError: onErr,
  });
  const bulkApply = useMutation({
    mutationFn: () => api.post<{ approved: number }>(`/projects/${pid}/datasets/${did}:bulk-review`, { token: bulkPreview.data?.token, confirmed: bulkConfirmed }),
    onSuccess: (r) => { setBulkOpen(false); setBulkConfirmed(false); bulkPreview.reset(); refresh(); toast({tone:"ok", message:tx("문항 {0}개를 일괄 검수 승인했어요. split을 확인하세요.", r.approved)}); },
    onError: onErr,
  });
  const create = useMutation({
    mutationFn: () => api.post<DatasetInfo>(`/projects/${pid}/datasets`, { name: newName }),
    onSuccess: (d) => {
      refresh();
      setParams({ ds: d.id });
    },
    onError: onErr,
  });
  const addCase = useMutation({
    mutationFn: () => api.post<EvalCaseItem>(`/projects/${pid}/datasets/${did}/cases`, { question: tx("새 질문") }),
    onSuccess: (c) => {
      refresh();
      nav(`/projects/${pid}/datasets/${did}/cases/${c.id}`);
    },
    onError: onErr,
  });
  const generate = useMutation({
    mutationFn: () => api.post<{ added: number }>(`/projects/${pid}/datasets/${did}:generate`, { count: 10 }),
    onSuccess: (r) => {
      refresh();
      toast({ tone: "ok", message: tx("질문 후보 {0}개를 만들었어요 — 검수해야 평가에 들어가요", r.added) });
    },
    onError: onErr,
  });
  const split = useMutation({
    mutationFn: () => api.post<Record<string, number>>(`/projects/${pid}/datasets/${did}:split`),
    onSuccess: (r) => {
      refresh();
      toast({ tone: "ok", message: tx("검수 완료 문항을 나눴어요 — train {0} · dev {1} · test {2}", r.train, r.dev, r.test) });
    },
    onError: onErr,
  });
  const freeze = useMutation({
    mutationFn: () => api.post<{ frozen: DatasetInfo; next: DatasetInfo }>(`/projects/${pid}/datasets/${did}:freeze`),
    onSuccess: (r) => {
      refresh();
      setParams({ ds: r.next.id });
      toast({ tone: "ok", message: tx("v{0}을 잠갔어요. 이제 v{1}에서 고칠 수 있어요", r.frozen.version, r.next.version) });
    },
    onError: onErr,
  });

  const all = cases.data ?? [];
  const counts = {
      draft: all.filter((c) => c.review_status === "draft").length,
      no_gold: all.filter((c) => c.answerable && c.gold_locators.length === 0 && c.review_status !== "excluded").length,
      excluded: all.filter((c) => c.review_status === "excluded").length,
    };
  const flagged = new Map<string, string[]>();
  const difficulty: Record<string, string> = {};
  for (const h of ds?.generation_history ?? []) {
    Object.assign(difficulty, h.difficulty);
    for (const [id, found] of Object.entries(h.quality_flags ?? {})) if (found.length && all.some((c) => c.id === id && c.review_status === "draft")) flagged.set(id, found);
    for (const id of h.bulk_reviewed ?? []) if (all.some((c) => c.id === id && c.review_status === "reviewed" && c.split === "test")) flagged.set(id, ["bulk_approved"]);
  }
  const shown = all.filter((c) => (!typeFilter || c.qtype === typeFilter) && (
    filter === "all"
      ? true
      : filter === "flagged"
        ? flagged.has(c.id)
      : filter === "no_gold"
        ? c.answerable && c.gold_locators.length === 0 && c.review_status !== "excluded"
        : c.review_status === filter),
  );
  const bySeq = Object.fromEntries(all.map((c) => [c.id, c.seq]));

  if (datasets.isLoading) return <div className="page"><Spinner /></div>;
  if (datasets.isError) return <div className="page"><Notice tone="err">{errorMessage(datasets.error)}</Notice></div>;

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("평가셋")}</h1>
          <p className="page__sub">{tx("질문·정답 근거·답변 가능 여부를 검수해요. 사람이 확인한 질문만 기준 평가에 들어가요.")}</p>
        </div>
        {ds && (
          <div className="row wrap">
            <Button onClick={() => freeze.mutate()} disabled={ds.frozen || freeze.isPending}>
              {tx("새 버전으로 잠그기")}
            </Button>
            <Link className="btn btn--secondary btn--md" to={`/projects/${pid}/evaluations?new=1&ds=${did}`}>
              {tx("이 평가셋으로 평가")}
            </Link>
            <Button variant="primary" onClick={() => addCase.mutate()} disabled={ds.frozen || ds.split_policy === "official" || addCase.isPending}>
              {tx("＋ 질문 추가")}
            </Button>
          </div>
        )}
      </header>
      <LoadProblems queries={[cases, leaks]} />
      <Modal open={bulkOpen} onOpenChange={(v) => { if (!bulkApply.isPending) { setBulkOpen(v); setBulkConfirmed(false); } }} title={tx("가져온·자동 문항 일괄 검수")} description={tx("원문 위치와 현재 스냅샷 연결을 점검한 후보예요. 의미가 맞는지 검증한 건 아니에요.")} footer={<Button variant="primary" disabled={!bulkConfirmed || bulkApply.isPending || !bulkPreview.data?.eligible.length} onClick={() => bulkApply.mutate()}>{tx("확인한 문항 일괄 승인")}</Button>}>
        <p>{tx("승인 후보 {0}개 · 보류 {1}개", bulkPreview.data?.eligible.length ?? 0, bulkPreview.data?.skipped.length ?? 0)}</p>
        <div className="review-preview"><div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("질문")}</th><th>{tx("제공된 정답")}</th></tr></thead><tbody>{bulkPreview.data?.eligible.map(x => <tr key={x.id}><td>{x.question}</td><td>{x.answer}</td></tr>)}</tbody></table></div>
          {bulkPreview.data?.skipped.map(x => <p key={x.id}>{all.find(q=>q.id===x.id)?.question ?? x.id} · {sx(x.reason)}</p>)}
        </div>
        <label className="checkbox"><input type="checkbox" checked={bulkConfirmed} onChange={e=>setBulkConfirmed(e.target.checked)} />{tx("제공된 질문·정답·근거를 믿고 쓰며, 뜻이 맞는지는 제가 책임지고 확인했어요.")}</label>
        {!!bulkApply.error && <Notice tone="err">{errorMessage(bulkApply.error)}</Notice>}
      </Modal>

      {list.length === 0 ? (
        <Card>
          <EmptyState
            title={tx("평가셋이 없어요")}
            body={tx("평가셋을 만들고 질문을 추가하거나, CSV·JSONL로 가져오거나, 자료에서 질문 후보를 자동으로 만들 수 있어요.")}
          />
          <div className="row">
            <TextField id="ds-name" label={tx("평가셋 이름")} value={newName} onChange={(e) => setNewName(e.target.value)} />
            <MakeQuestions pid={pid} onDone={onQuestionsMade} />
            <Button variant="primary" onClick={() => create.mutate()} disabled={!newName.trim() || create.isPending}>
              {tx("평가셋 만들기")}
            </Button>
          </div>
        </Card>
      ) : (
        <>
          <div className="row wrap ds-summary">
            <SelectField
              id="ds-select"
              label={tx("평가셋")}
              value={did}
              onChange={(e) => setParams({ ds: e.target.value })}
              options={list.map((d) => ({ value: d.id, label: `${d.name} · v${d.version}${d.frozen ? tx(" (잠김)") : ""}` }))}
            />
            {ds && (
              <p className="ds-summary__nums" aria-label={tx("검수 진행")}>
                <strong className="stat">{ds.case_count}</strong>{" "}{tx("질문 ·")}{" "}<strong className="stat">{ds.review.reviewed}</strong>{" "}{tx("검수 완료 ·")}{" "}
                <strong className="stat">{ds.review.draft}</strong>{" "}{tx("남음")}{" "}<span className="muted">{tx("(자동 생성 {0})", ds.generated)}</span>
                <span className="muted">
                  {" "}
                  · train {ds.splits.train} · dev {ds.splits.dev} · test {ds.splits.test}
                  {ds.frozen ? tx(" (잠금)") : ""}
                </span>
              </p>
            )}
          </div>

          {ds && !ds.frozen && ds.parent_id && list.some(d => d.id === ds.parent_id && d.frozen) && <Notice tone="neutral">{tx("현재 편집 버전 v{0}이에요.", ds.version)}{" "}<Link to={`/projects/${pid}/evaluations?new=1&ds=${ds.parent_id}&split=dev`}>{tx("직전 잠긴 버전으로 DEV 평가")}</Link>{" "}{tx("· 자동 개선에는 잠긴 평가셋을 사용하세요.")}</Notice>}
          {ds && ds.review.reviewed > 0 && !ds.frozen && !ds.splits.dev && <Notice tone="warn">{tx("검수한 문항은 split 나누기로 배정해요. DEV에는 조건·예외·복합 유형을 충분히 넣고, test는 최종 검증용으로 남겨 두세요.")}</Notice>}
          {ds && <ReadinessCard pid={pid} did={did} stamp={`${ds.case_count}-${ds.review.reviewed}-${ds.review.draft}-${ds.frozen}-${ds.splits.test}-${flagged.size}`} onShowFlagged={() => { setFilter("flagged"); questions.current?.scrollIntoView(); }} />}
          {ds && <SemanticScanPanel key={did} pid={pid} did={did} cases={cases.data ?? []}/>}
          {!!ds?.generation_totals && Object.keys(ds.generation_totals.requested).length>0 && <Card title={tx("누적 AI 출제 목표 및 결과")}><p className="muted">{tx("실제로 저장한 이력 기준이라 검수를 마친 문항 수와 달라요.")}</p><div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("유형")}</th><th>{tx("요청")}</th><th>{tx("생성")}</th><th>{tx("부족")}</th></tr></thead><tbody>{Object.entries(ds.generation_totals.requested).map(([t,n])=><tr key={t}><td>{QTYPE_LABEL[t]??t}</td><td>{n}</td><td>{ds.generation_totals?.generated[t]??0}</td><td>{ds.generation_totals?.missing[t]??0}</td></tr>)}</tbody></table></div></Card>}
          {!!ds?.active_ai_jobs?.length && <Notice tone="neutral">{tx("자동 문항 작업 진행 중 ·")}{" "}<Link to={`/projects/${pid}/jobs`}>{tx("실행 이력에서 진행률·취소 확인")}</Link></Notice>}
          {!!ds?.generation_history?.length && <Card title={tx("AI 생성·보완 이력")}>{ds.generation_history.slice(-10).reverse().map((h, i) => <p key={i} className="field__hint">{h.created_at} · {h.status ?? "succeeded"} · {h.error ?? ""} · {h.mode === "audit" ? tx("의미 검토") : h.mode === "enrich" ? tx("보완") : tx("생성")}{" "}{tx("· {0} · 청크 {1} · 비용 {2} · {3}", h.model, h.sample_ids.length, h.cost ?? tx("미측정/로컬"), Object.entries(h.by_type).map(([t,n]) => tx("{0} {1}개", QTYPE_LABEL[t] ?? t, n)).join(" · "))}</p>)}</Card>}
          {!!ds?.generation_history?.some((h)=>Object.keys(h.quality_flags ?? {}).length || Object.keys(h.quality_reviews ?? {}).length) && <Card title={tx("문항 품질 검토 기록")}>{ds.generation_history.slice(-10).reverse().flatMap((h)=>[...Object.entries(h.quality_flags ?? {}).map(([id,flags])=><p key={h.created_at+id}>{cases.data?.find((c)=>c.id===id)?.question ?? id} · {flags.map((f) => FLAG[f]?.() ?? f).join(" · ")}</p>),...Object.entries(h.quality_reviews ?? {}).map(([id,v])=><p key={h.created_at+id}>{cases.data?.find((c)=>c.id===id)?.question ?? id} · {v.support} · {v.context} · {v.reason} ({h.audit_stale ? tx("문항 변경 또는 이전 기록: 재검토 필요") : tx("AI 추정")})</p>)])}</Card>}
          {ds?.generation_history?.slice(-1)[0]?.status === "running" && <Card title={tx("중단된 AI 호출 확인")}><p>{tx("5분 이상 지난 실행만 복구할 수 있어요. 제공자 사용량 및 앱의 미정산 비용을 먼저 확인하세요.")}</p><label className="checkbox"><input type="checkbox" checked={recoverConfirm} onChange={(e)=>setRecoverConfirm(e.target.checked)} />{tx("기존 호출이 종료됐고 사용량을 확인했어요.")}</label><Button disabled={!recoverConfirm || recover.isPending} onClick={()=>recover.mutate()}>{tx("중단 기록으로 전환")}</Button></Card>}
          {ds?.split_policy === "official" && <Notice tone="neutral">{tx("공식 평가셋 · 원본 ID·순서·split 유지. 자체 문항은 별도 평가셋에 추가하세요.")}</Notice>}
          {ds?.frozen && <Notice tone="neutral">{tx("잠긴 버전이에요. 고치려면 평가셋 목록에서 다음 버전을 골라 주세요.")}</Notice>}
          {ds?.final_test?.state === "used" && <Notice tone="warn">{tx("최종 평가 접수 이력이 있어요. 같은 test는 다시 사용할 수 없어요.")}{" "}{ds.final_test.evaluation_id && <Link to={`/projects/${pid}/evaluations/${ds.final_test.evaluation_id}`}>{tx("최종 평가 보기")}</Link>}</Notice>}
          {ds?.final_test?.state === "exposed" && <Notice tone="warn">{tx("이전 평가에 쓴 질문이 test에 들어 있어요. 새 test 세트를 만들어 주세요.")}</Notice>}
          {ds?.final_test?.state === "ready" && <Notice tone="neutral">{tx("최종 평가에 한 번만 사용할 수 있는 test예요.")}</Notice>}
          {ds?.final_test?.state === "unfrozen" && <Notice tone="neutral">{tx("최종 평가 전 평가셋 버전을 잠그세요. 일반 평가에서는 test를 제외해요.")}</Notice>}

          <div ref={questions}><Card
            title={tx("질문")}
            actions={
              <div className="row wrap">
                <Segmented<Filter>
                  label={tx("검수 상태 필터")}
                  value={filter}
                  onChange={setFilter}
                  options={[
                    { value: "all", label: tx("전체 {0}", all.length) },
                    { value: "draft", label: tx("검수 필요 {0}", counts.draft) },
                    ...(flagged.size ? [{ value: "flagged" as const, label: tx("자동 확인에서 어긋남 {0}", flagged.size) }] : []),
                    { value: "no_gold", label: tx("근거 없음 {0}", counts.no_gold) },
                    { value: "excluded", label: tx("제외 {0}", counts.excluded) },
                  ]}
                />
                <SelectField id="question-type-filter" label={tx("질문 유형")} value={typeFilter} options={[{value:"",label:tx("모든 유형")},...Array.from(new Set(all.map(x=>x.qtype).filter((x): x is string => !!x))).map(value=>({value,label:QTYPE_LABEL[value]??value}))]} onChange={e=>setTypeFilter(e.target.value)} />
                <Button size="sm" onClick={() => bulkPreview.mutate()} disabled={!ds || ds.frozen || bulkPreview.isPending || bulkApply.isPending || !counts.draft}>{tx("가져온·자동 문항 일괄 검수")}</Button>
                <MakeQuestions pid={pid} onDone={onQuestionsMade} />
                <Button size="sm" onClick={() => generate.mutate()} disabled={!ds || ds.frozen || ds.split_policy === "official" || generate.isPending}>
                  {tx("빈칸형 자동 생성")}
                </Button>
                <Button size="sm" onClick={() => setAiOpen(true)} disabled={!ds || ds.frozen}>{tx("목적별 AI 질문 생성")}</Button>
                <Button size="sm" onClick={() => setImportOpen(true)} disabled={!ds || ds.frozen || ds.split_policy === "official"}>
                  {tx("질문 가져오기")}
                </Button>
                <Button size="sm" onClick={() => split.mutate()} disabled={!ds || ds.frozen || split.isPending}>
                  {tx("split 나누기")}
                </Button>
              </div>
            }
          >
            {cases.isLoading ? (
              <Spinner />
            ) : shown.length === 0 ? (
              <EmptyState title={tx("이 조건의 질문이 없어요")} body={tx("질문을 추가하거나 가져오세요.")} />
            ) : (
              <div className="table-scroll" tabIndex={0}><table className="table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>{tx("질문")}</th>
                    <th>{tx("유형")}</th>
                    <th>{tx("근거")}</th>
                    <th>{tx("출처")}</th>
                    <th>{tx("상태")}</th>
                    <th>split</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((c) => {
                    const b = reviewBadge(c);
                    const to = `/projects/${pid}/datasets/${did}/cases/${c.id}`;
                    return (
                      <tr key={c.id} onClick={() => nav(to)}>
                        <td className="mono">{c.external_id ?? `Q-${String(c.seq).padStart(3, "0")}`}</td>
                        <td>
                          <Link to={to} onClick={(e) => e.stopPropagation()}>
                            {c.question}
                          </Link>
                          {flagged.has(c.id) && <div className="muted">{flagged.get(c.id)!.map((f) => FLAG[f]?.() ?? f).join(" · ")}</div>}
                        </td>
                        <td>{c.qtype ? (QTYPE_LABEL[c.qtype] ?? c.qtype) : "—"}{DIFFICULTY_LABEL[difficulty[c.id] ?? ""] && ` · ${DIFFICULTY_LABEL[difficulty[c.id]!]}`}</td>
                        <td>{c.answerable ? c.gold_locators.length || "—" : tx("답 없음")}</td>
                        <td className="muted">{ORIGIN_LABEL[c.origin]}</td>
                        <td>
                          <Badge tone={b.tone}>{sx(b.label)}</Badge>
                        </td>
                        <td className="muted">{c.split ?? c.source_split ?? "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table></div>
            )}
          </Card></div>

          {leaks.data && leaks.data.leaks > 0 && (
            <Notice tone="warn">
              {tx("split 누수 {0}건:", leaks.data.leaks)}{" "}
              {tx("{0}. ‘split 나누기’를 다시 실행하세요.", leaks.data.similar_across_splits
                .map((p) => tx("Q-{0}과 Q-{1}가 거의 같은 질문인데 {2}에 나뉘어 있어요", String(bySeq[p.a]).padStart(3, "0"), String(bySeq[p.b]).padStart(3, "0"), p.splits.join("·")))
                .concat(Object.entries(leaks.data.group_leaks).map(([g, s]) => tx("대화 그룹 {0}가 {1}에 나뉘어 있어요", g, s.join("·"))))
                .join(" / "))}
            </Notice>
          )}
        </>
      )}

      {ds && <AIQuestionModal key={did} official={ds.split_policy === "official"} cases={cases.data ?? []} open={aiOpen} onOpenChange={setAiOpen} pid={pid} did={did} onDone={refresh} />}
      {ds && <ImportModal key={did} open={importOpen} onOpenChange={setImportOpen} pid={pid} did={did} onDone={refresh} />}
    </div>
  );
}

type ImportedRow = { question: string; external_id?: string | null; source_split?: string | null; reference_answer?: string | null; [key: string]: unknown };
function ImportModal({ open, onOpenChange, pid, did, onDone }: { open: boolean; onOpenChange: (o: boolean) => void; pid: string; did: string; onDone: () => void }) {
  useLang();
  const [format, setFormat] = useState<"text" | "csv" | "jsonl" | "json">("text");
  const [file, setFile] = useState<File | null>(null);
  const [officialSplit, setOfficialSplit] = useState("");
  const [previewRows, setPreviewRows] = useState<ImportedRow[] | null>(null);
  const preview = useMutation({
    mutationFn: async () => {
      const base = `/projects/${pid}/datasets/${did}`;
      if (file) { const form = new FormData(); form.append("file", file); return apiUpload<{ rows: ImportedRow[] }>(base + ":import-question-file?preview=true", form); }
      return api.post<{ rows: ImportedRow[] }>(base + ":import-questions", { format, text, preview: true });
    },
    onSuccess: (r) => { setPreviewRows(r.rows.filter((row) => row.question.trim())); setError(null); },
    onError: (e) => { setPreviewRows(null); setError(e); },
  });
  const [text, setText] = useState("");
  const [result, setResult] = useState<ImportResult | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const run = useMutation({
    mutationFn: (body: Record<string, unknown>) => {
      const base = `/projects/${pid}/datasets/${did}`;
      if (body.sample) return api.post<ImportResult>(base + ":import-sample", {});
      if (previewRows) return api.post<ImportResult>(base + ":commit-questions", { rows: previewRows, official_split: officialSplit || null });
      return api.post<ImportResult>(base + ":import-questions", { ...body, official_split: officialSplit || null });
    },
    onSuccess: (r) => {
      setResult(r);
      setPreviewRows(null); setFile(null);
      setError(null);
      onDone();
    },
    onError: (e) => setError(e),
  });
  return (
    <Modal
      open={open}
      onOpenChange={(o) => {
        if (run.isPending || preview.isPending) return;
        onOpenChange(o);
        if (!o) { setResult(null); setFile(null); setError(null); setPreviewRows(null); }
      }}
      title={tx("질문 가져오기")}
      description={tx("일반 질문은 한 줄에 하나씩 입력하세요. 원본 파일 또는 표준 형식도 가져올 수 있어요. 문서의 제목과 줄바꿈, 정답·근거는 검수하세요.")}
      footer={
        <>
          <Button onClick={() => run.mutate({ sample: true })} disabled={run.isPending || preview.isPending || !!officialSplit}>
            {tx("샘플 질문 20개")}
          </Button>
          <Button onClick={() => preview.mutate()} disabled={(!file && !text.trim()) || run.isPending || preview.isPending}>{tx("변환 미리보기")}</Button>
          <Button variant="primary" onClick={() => run.mutate({ format, text })} disabled={(!file && !text.trim() && !previewRows) || run.isPending || preview.isPending || (!!file && !previewRows) || (!!officialSplit && !previewRows) || (previewRows !== null && !previewRows.length)}>
            {tx("가져오기")}
          </Button>
        </>
      }
    >
      <SelectField id="official-split" label={tx("문항 출처")} value={officialSplit} onChange={(e) => { setOfficialSplit(e.target.value); setPreviewRows(null); }} options={[{value:"",label:tx("자체 평가셋 (자동 split)")},{value:"dev",label:tx("공식 DEV (원본 split 보존)")},{value:"train",label:tx("공식 Train")},{value:"test",label:tx("공식 Test (최종 검증 전용)")}]} />
      <label htmlFor="question-source-file">{tx("질문 원본 파일 (선택, 5MB)")}</label>
      <input id="question-source-file" type="file" accept=".txt,.md,.pdf,.docx,.csv,.json,.jsonl" disabled={run.isPending || preview.isPending} onChange={(e) => { setFile(e.target.files?.[0] ?? null); setPreviewRows(null); setResult(null); e.target.value = ""; }} />
      {file && <div className="row"><p className="field__hint">{file.name}</p><Button disabled={run.isPending} onClick={() => { setFile(null); setPreviewRows(null); }}>{tx("파일 선택 해제")}</Button></div>}
      <Segmented<"text" | "csv" | "jsonl" | "json">
        label={tx("형식")}
        value={format}
        onChange={(v) => { if (!preview.isPending && !run.isPending) { setFormat(v); setPreviewRows(null); } }}
        options={[
          { value: "text", label: tx("일반 질문") },
          { value: "csv", label: "CSV" },
          { value: "json", label: "JSON" },
          { value: "jsonl", label: "JSONL" },
        ]}
      />
      <div className="field">
        <label className="field__label" htmlFor="import-text">
          {tx("내용 붙여넣기")}
        </label>
        <textarea
          id="import-text"
          className="input textarea"
          rows={8}
          value={text}
          onChange={(e) => { setText(e.target.value); setPreviewRows(null); }}
          disabled={!!file || run.isPending || preview.isPending}
          placeholder={format === "text" ? tx("1. 질문 하나\n2. 질문 둘 (한 줄에 한 문항)") : format === "csv" ? "question,answerable,type,gold_doc,gold_quote" : '{"question": "...", "gold_quotes": [{"doc": "...", "quote": "..."}]}'}
        />
      </div>
      {preview.isPending && <Spinner label={tx("문항 변환 중")} />}
      {previewRows && <Card title={tx("변환 미리보기 · {0}개", previewRows.length)}>
        <p className="field__hint">{tx("원문과 대조해 제목·보기·줄바꿈을 수정하세요. 공식 ID와 원래 split을 확인한 뒤 가져오세요.")}</p>
        {previewRows.map((row, i) => <div className="field" key={i}>
          <label htmlFor={`preview-q-${i}`}>{row.external_id ?? tx("원본 행 {0}", i + 1)} · {row.source_split ?? (officialSplit || tx("자동 split"))}</label>
          <textarea id={`preview-q-${i}`} className="input" rows={2} value={row.question} readOnly={!!officialSplit} disabled={run.isPending} onChange={(e) => setPreviewRows((old) => old?.map((r, j) => i === j ? { ...r, question: e.target.value } : r) ?? null)} />
          <div className="row"><Button size="sm" disabled={run.isPending || !!officialSplit} onClick={() => setPreviewRows((old) => old?.filter((_, j) => j !== i) ?? null)}>{tx("제외")}</Button>{i > 0 && <Button size="sm" disabled={run.isPending || !!officialSplit} onClick={() => setPreviewRows((old) => old ? old.map((r, j) => j === i - 1 ? { ...r, question: r.question + "\n" + row.question } : r).filter((_, j) => j !== i) : null)}>{tx("앞 문항에 병합")}</Button>}</div>
        </div>)}
      </Card>}
      {error && <Notice tone="err">{errorMessage(error)}</Notice>}
      {result && (
        <Notice tone={result.missing_question_rows || result.unresolved_quotes.length ? "warn" : "ok"}>
          {tx("{0}개를 추가했어요. 질문 없는 행 {1}개는 건너뛰었어요.", result.added, result.missing_question_rows)}
          {result.unresolved_quotes.length > 0 && tx(" 원문에서 찾지 못한 인용문 {0}개 — 해당 질문은 근거 없이 미검수로 들어갔어요.", result.unresolved_quotes.length)}
        </Notice>
      )}
    </Modal>
  );
}


const AI_TYPES = ["fact", "procedure", "comparison", "temporal", "table", "multi_hop", "reasoning", "conflict", "context", "troubleshooting", "condition", "exception", "numerical", "causal", "cross_document", "unanswerable", "false_premise", "adversarial"];
type AIPreflight = { plan_hash: string; destination: string; model: string; sampled_chunks: number; total_chunks: number; previously_sent: number; input_characters: number; targets: number; quota: Record<string, number>; budget: { paid: boolean; estimate: number } };
type AIResult = { reviewed_candidates?: number; quality_reviews?: Record<string,{support:string; context:string; reason:string; duplicate_of?:string|null}>; added: number; rejected: number; requested: number; by_type: Record<string, number>; missing_by_type: Record<string, number>; sampled_chunks: number; total_chunks: number; covered_chunks: number; cost: number | null };
function AIQuestionModal({ open, onOpenChange, pid, did, official, cases, onDone }: { open: boolean; onOpenChange: (o: boolean) => void; pid: string; did: string; official: boolean; cases: EvalCaseItem[]; onDone: () => void }) {
  useLang();
  const [purposeEdit, setPurpose] = useState<string | null>(null);
  const [modeEdit, setMode] = useState<"generate" | "enrich" | "audit" | null>(null);
  const mode = official ? (modeEdit === "audit" ? "audit" : "enrich") : modeEdit ?? "generate";
  const [targets, setTargets] = useState<string[]>([]);
  const eligible = cases.filter((c)=>c.review_status === "draft" && c.source_split !== "test" && c.split !== "test" && (mode === "audit" || (c.answerable && (!c.gold_locators.length || !c.reference_answer?.trim()))));
  const [provider, setProvider] = useState("ollama");
  const [model, setModel] = useState("qwen2.5:7b");
  const [count, setCount] = useState(10);
  const [types, setTypes] = useState(["fact", "procedure", "comparison", "reasoning"]);
  const [confirm, setConfirm] = useState(false);
  const [reuseCovered, setReuseCovered] = useState(false);
  const [maxBatches, setMaxBatches] = useState(10);
  const [maxCost, setMaxCost] = useState(0);
  const [jobId, setJobId] = useState<string | null>(null);
  const [batchConfirm, setBatchConfirm] = useState(false);
  const [profile, setProfile] = useState("custom");
  const [snapshot, setSnapshot] = useState("");
  const [documentIds, setDocumentIds] = useState<string[]>([]);
  const [weights, setWeights] = useState<Record<string, number>>({});
  const [coverageProfile,setCoverageProfile]=useState("general");
  const [coverageTarget,setCoverageTarget]=useState(30);
  const coverageValid=Number.isInteger(coverageTarget)&&coverageTarget>=1&&coverageTarget<=100;
  const coverage=useQuery({queryKey:["dev-coverage",pid,did,coverageProfile,coverageTarget],enabled:open&&coverageValid,
    queryFn:()=>api.get<{can_generate:boolean;rows:{type:string;target:number;reviewed_dev:number;pending_draft:number;missing:number}[];next_batch:Record<string,number>;batch_size:number}>(`/projects/${pid}/datasets/${did}/coverage-plan?profile=${coverageProfile}&target=${coverageTarget}`)});

  const snapshots = useQuery({ queryKey: ["snapshots", pid], enabled: open, queryFn: () => api.get<{ id: string; seq: number; chunk_count: number; revision_ids: string[]; documents?: {id:string;name:string;revision_id:string}[] }[]>(`/projects/${pid}/snapshots`) });
  const selectedSnapshot = snapshots.data?.find((s) => s.id === snapshot) ?? snapshots.data?.[0];
  const selectableDocs = selectedSnapshot?.documents ?? [];
  const saved = useQuery({ queryKey: ["rag-brief", pid], enabled: open, queryFn: () => api.get<{ purpose: string; assessment?: { official_criteria?: string } } | null>(`/projects/${pid}/rag-brief`) });
  const purpose = purposeEdit ?? saved.data?.purpose ?? "";
  const providers = useQuery({ queryKey: ["question-providers"], enabled: open, queryFn: () => api.get<{ items: { id: string; kind: string; enabled: boolean }[] }>("/settings/providers") });
  const selected = providers.data?.items.find((p) => p.id === provider && p.enabled);
  const request = { purpose, provider_id: provider, model, count, types, mode, reuse_covered: reuseCovered, profile, weights: profile === "custom" ? Object.fromEntries(types.map((t) => [t, weights[t] ?? 1])) : {}, snapshot_id: selectedSnapshot?.id, document_ids: documentIds, target_ids: mode === "generate" ? [] : targets };
  const key = JSON.stringify(request);
  const plan = useMutation({ mutationFn: async () => ({ key, value: await api.post<AIPreflight>(`/projects/${pid}/datasets/${did}:generate-ai-preflight`, request) }), onSuccess: () => setConfirm(false) });
  const checked = plan.data?.key === key ? plan.data.value : null;
  const run = useMutation({
    mutationFn: () => api.post<AIResult>(`/projects/${pid}/datasets/${did}:generate-ai`, { ...request, plan_hash: checked?.plan_hash, confirm_cost: confirm }),
    onSuccess: () => { setConfirm(false); plan.reset(); onDone(); },
    onError: () => { setConfirm(false); plan.reset(); },
  });
  const batch = useMutation({
    mutationFn: () => api.post<{job_id: string}>(`/projects/${pid}/datasets/${did}:generate-ai-batch`, {request: {...request, plan_hash: checked?.plan_hash, confirm_cost: confirm}, max_batches: maxBatches, max_cost: maxCost}),
    onSuccess: (r) => { setJobId(r.job_id); setConfirm(false); setBatchConfirm(false); plan.reset(); onDone(); },
  });
  const job = useQuery({queryKey:["job",jobId],enabled:!!jobId,queryFn:() => api.get<JobInfo>(`/jobs/${jobId}`),refetchInterval: (q) => ["queued","running"].includes(q.state.data?.status ?? "queued") ? 1000 : false});
  const active = !!jobId && !job.isError && (!job.data || ["queued","running"].includes(job.data.status));
  const cancel = useMutation({mutationFn:() => api.post(`/jobs/${jobId}:cancel`,{}),onSuccess:()=>{job.refetch();onDone();}});
  const busy = run.isPending || plan.isPending || batch.isPending || active;

  const valid = !!selectedSnapshot && !!selected && !!purpose.trim() && !!model.trim() && types.length > 0 && Number.isInteger(count) && count >= 1 && count <= 20;
  const reset = () => { setConfirm(false); setBatchConfirm(false); plan.reset(); };
  return <Modal open={open} onOpenChange={(o) => { if (!run.isPending && !plan.isPending && !batch.isPending) { if (!o) reset(); onOpenChange(o); } }} title={tx("목적별 AI 질문 생성")} description={tx("자료 스냅샷의 청크를 배치별로 선택하고 원문 인용을 검증해요. 기존 질문을 보완할 때는 질문을 바꾸지 않아요.")} footer={<><Button disabled={busy || !valid} onClick={() => plan.mutate()}>{tx("호출 조건 확인")}</Button><Button variant="primary" disabled={busy || !valid || !checked || (!!checked.budget.paid && !confirm)} onClick={() => run.mutate()}>{tx("AI 문항 생성·보완")}</Button></>}>
    <SelectField id="ai-question-mode" label={tx("작업")} value={mode} onChange={(e) => { setMode(e.target.value as "generate" | "enrich" | "audit"); setTargets([]); reset(); }} options={official ? [{value:"enrich",label:tx("기존 공식 질문의 정답·근거 보완")},{value:"audit",label:tx("문항 의미·정답 독립 검토")}] : [{value:"generate",label:tx("새 질문 생성")},{value:"enrich",label:tx("기존 질문의 정답·근거 보완")},{value:"audit",label:tx("문항 의미·정답 독립 검토")}]} />
    {mode !== "generate" && <fieldset disabled={busy}><legend>{tx("대상 문항 선택 (선택 없음 = 미검수 문항 자동 순환, 최대 8개)")}</legend>{eligible.map((c)=><label key={c.id} className="checkbox"><input type="checkbox" checked={targets.includes(c.id)} disabled={!targets.includes(c.id) && targets.length>=8} onChange={(e)=>{setTargets((old)=>e.target.checked?[...old,c.id]:old.filter((id)=>id!==c.id));reset();}} />{c.question}</label>)}</fieldset>}
    {mode === "audit" && <Notice tone="neutral">{tx("생성에 사용하지 않은 모델을 선택하면 별도의 의미·정답 검토를 할 수 있어요. 표본 근거 기반 추정이며 검수 상태는 변경하지 않아요.")}</Notice>}
    <label htmlFor="ai-question-purpose">{tx("RAG 목적 및 평가 요구사항")}</label>
    <textarea id="ai-question-purpose" className="input" rows={4} maxLength={3000} value={purpose} disabled={busy} onChange={(e) => { setPurpose(e.target.value); reset(); }} />
    {saved.data?.assessment?.official_criteria && <p className="field__hint">{tx("저장된 공식 심사 기준도 생성에 반영해요.")}</p>}
    <p className="field__hint"><Link to={`/projects/${pid}/sources`}>{tx("검색 자료 등록 및 스냅샷 만들기")}</Link>{" "}{tx("· 모델/API 키는 설정에서 등록하세요.")}</p>
    <SelectField id="ai-question-snapshot" label={tx("평가 자료 스냅샷")} value={selectedSnapshot?.id ?? ""} onChange={(e) => { setSnapshot(e.target.value); setDocumentIds([]); reset(); }} options={(snapshots.data ?? []).map((s) => ({value:s.id,label:tx("스냅샷 {0} · {1}청크", s.seq, s.chunk_count)}))} />
    {!!selectableDocs.length && <fieldset disabled={busy}><legend>{tx("출제 자료 범위 (선택 없음 = 스냅샷 전체)")}</legend>{selectableDocs.map((d) => <label className="checkbox" key={d.id}><input type="checkbox" checked={documentIds.includes(d.id)} onChange={(e) => { setDocumentIds((old) => e.target.checked ? [...old,d.id] : old.filter((id) => id !== d.id)); reset(); }} />{d.name}</label>)}</fieldset>}
    <SelectField id="ai-question-provider" label={tx("AI 제공자")} value={provider} onChange={(e) => { setProvider(e.target.value); reset(); }} options={(providers.data?.items ?? []).filter((p) => p.enabled).map((p) => ({ value: p.id, label: p.id }))} />
    {providers.isError && <Notice tone="err">{errorMessage(providers.error)}</Notice>}
    <TextField id="ai-question-model" label={tx("모델 이름")} value={model} disabled={busy} onChange={(e) => { setModel(e.target.value); reset(); }} />
    <TextField id="ai-question-count" label={tx("문항 수 (1~20)")} type="number" min={1} max={20} value={count} disabled={busy} onChange={(e) => { setCount(Number(e.target.value)); reset(); }} />
    {mode === "generate" && <label className="checkbox"><input type="checkbox" checked={reuseCovered} disabled={busy} onChange={(e) => { setReuseCovered(e.target.checked); reset(); }} />{tx("이미 사용한 청크도 다시 검증 (다른 질문 유형 생성)")}</label>}
    {mode === "generate" && <SelectField id="ai-question-profile" label={tx("출제 프로필")} value={profile} onChange={(e) => { setProfile(e.target.value); reset(); }} options={[{value:"custom",label:tx("직접 유형·비율 설정")},{value:"general",label:tx("일반 지식 검색")},{value:"technical",label:tx("절차·기술지원")},{value:"structure",label:tx("표·조건·수치")},{value:"reasoning",label:tx("복합 추론")},{value:"temporal",label:tx("시간·규정")},{value:"conversation",label:tx("대화 맥락")},{value:"robustness",label:tx("보류·잘못된 전제·적대적 입력")}]} />}
    {mode === "generate" && !official && <Card title={tx("DEV 문항 부족분 채우기")}>
      <p className="muted">{tx("내부 목표만 설정해요. 검수 완료 DEV와 미검수 초안을 구분하고 최종 test는 사용하지 않아요.")}</p>
      <SelectField id="coverage-profile" label={tx("검증 목적")} value={coverageProfile} disabled={busy} onChange={e=>setCoverageProfile(e.target.value)} options={[{value:"general",label:tx("일반")},{value:"technical",label:tx("기술지원")},{value:"structure",label:tx("표·수치")},{value:"reasoning",label:tx("복합 추론")},{value:"temporal",label:tx("시간·규정")},{value:"conversation",label:tx("대화")},{value:"robustness",label:tx("보류·안전")}]}/>
      <TextField id="coverage-target" label={tx("목표 DEV 문항 수 (1~100)")} type="number" min={1} max={100} value={coverageTarget} disabled={busy} onChange={e=>setCoverageTarget(Number(e.target.value))}/>
      {coverage.isFetching&&<Spinner/>}
      {coverage.isError&&<Notice tone="warn">{errorMessage(coverage.error)}</Notice>}
      {coverageValid&&coverage.data&&<>
        <div className="table-scroll" tabIndex={0}><table className="table"><thead><tr><th>{tx("유형")}</th><th>{tx("목표")}</th><th>{tx("검수 DEV")}</th><th>{tx("초안")}</th><th>{tx("부족")}</th></tr></thead><tbody>{coverage.data.rows.map(row=><tr key={row.type}><td>{QTYPE_LABEL[row.type]??row.type}</td><td>{row.target}</td><td>{row.reviewed_dev}</td><td>{row.pending_draft}</td><td>{row.missing}</td></tr>)}</tbody></table></div>
        <Button size="sm" disabled={busy||!coverage.data.can_generate||!coverage.data.batch_size} onClick={()=>{const plan=coverage.data!;setProfile("custom");setTypes(Object.keys(plan.next_batch));setWeights(plan.next_batch);setCount(plan.batch_size);reset();}}>{tx("부족분을 이번 생성 설정에 적용 ({0}개)", coverage.data.batch_size)}</Button>
        <p className="field__hint">{tx("초안 검수·split 배정이 필요해요. 적용은 설정만 변경하며 실제 호출은 비용·전송 사전 확인 후 진행해요.")}</p>
      </>}
    </Card>}
    {mode === "generate" && profile === "custom" && <fieldset disabled={busy}><legend>{tx("질문 유형")}</legend><div className="row wrap">{AI_TYPES.map((t) => <label className="checkbox" key={t}><input type="checkbox" checked={types.includes(t)} onChange={(e) => { setTypes((old) => e.target.checked ? [...old, t] : old.filter((v) => v !== t)); reset(); }} />{QTYPE_LABEL[t]}</label>)}</div>{types.map((t) => <TextField key={t} id={`weight-${t}`} label={tx("{0} 상대 비중", QTYPE_LABEL[t])} type="number" min={1} max={100} value={weights[t] ?? 1} onChange={(e) => { setWeights((old) => ({...old,[t]:Math.max(1,Math.min(100,Math.floor(Number(e.target.value) || 1)))})); reset(); }} />)}</fieldset>}
    <p className="field__hint">{tx("답변 불가 후보·잘못된 전제·적대적 입력은 전체 자료 부재를 자동 확정하지 않아요. 사람이 검수하세요.")}</p>
    <p className="field__hint">{tx("생성은 미사용 청크를 우선하며 한 번 최대 16개 청크·20문항이에요. 보완은 최대 8개 기존 질문이며 공식 test는 전송하지 않아요.")}</p>
    {checked && <Card title={tx("실행 조건 · 사전 확인")}><p>{checked.destination} · {checked.model}</p><p>{tx("전송 입력 {0}자 · 이번 원문 구간 {1}/{2} · 기존 전송 {3} · 보완 {4}문항", formatNumber(checked.input_characters), checked.sampled_chunks, checked.total_chunks, checked.previously_sent, checked.targets)}</p><p>{tx("예상 비용 {0}원 · {1}", formatNumber(checked.budget.estimate), Object.entries(checked.quota).map(([t,n]) => tx("{0} {1}개", QTYPE_LABEL[t], n)).join(" · "))}</p>
      {checked.budget.paid && <label className="checkbox"><input type="checkbox" checked={confirm} disabled={busy} onChange={(e) => setConfirm(e.target.checked)} />{tx("표시된 API로 자료·목적·평가 기준을 전송하고 예상 비용을 확인했어요.")}</label>}
    </Card>}
    {checked && !reuseCovered && targets.length === 0 && <Card title={mode==="generate"?tx("자료 자동 배치 생성"):mode==="audit"?tx("미검수 문항 자동 품질 검토"):tx("미검수 문항 자동 정답 보완")}>
      <TextField id="ai-max-batches" label={tx("최대 배치 수 (1~100)")} type="number" min={1} max={100} value={maxBatches} onChange={(e)=>{setMaxBatches(Number(e.target.value));setBatchConfirm(false);}} />
      {checked.budget.paid && <TextField id="ai-batch-cost" label={tx("전체 자동 호출 비용 상한 (원)")} type="number" min={0} value={maxCost} onChange={(e)=>{setMaxCost(Number(e.target.value));setBatchConfirm(false);}} />}
      <p className="field__hint">{mode==="generate"?tx("한 배치 최대 {0}문항·16원문 구간. 미사용 구간 또는 배치/비용 한도까지 반복해요.", count):tx("최대 {0}개 미검수 문항을 접수 시 고정해 한 번씩 처리해요. 실제 검토 결과는 AI 추정이며 자동 승인하지 않아요.", Math.min(count,8)*maxBatches)}{" "}{tx("실제 처리 수는 검증 탈락에 따라 달라져요.")}</p>
      <label className="checkbox"><input type="checkbox" checked={batchConfirm} onChange={(e)=>setBatchConfirm(e.target.checked)} />{tx("선택 자료 범위와 최대 배치·비용 한도 내 반복 호출을 확인했어요.")}</label>
      <Button disabled={busy || !batchConfirm || !Number.isInteger(maxBatches) || maxBatches<1 || maxBatches>100 || (checked.budget.paid && (!confirm || maxCost<=0 || maxCost<checked.budget.estimate))} onClick={()=>batch.mutate()}>{tx("자동 배치 시작")}</Button>
    </Card>}
    {jobId && <Card title={tx("자동 생성 작업")}>{job.isError && <Notice tone="warn">{tx("작업을 조회하지 못했어요.")}{" "}<Link to={`/projects/${pid}/jobs`}>{tx("실행 이력")}</Link>{tx("에서 확인하세요.")}</Notice>}<p>{tx("{0} · {1}/{2} 배치", job.data?.status ?? "queued", job.data?.progress_done ?? 0, job.data?.progress_total ?? maxBatches)}</p>{job.data?.error && <Notice tone="warn">{errorText(job.data.error)}</Notice>}{active && <Button disabled={cancel.isPending || job.data?.cancel_requested} onClick={()=>cancel.mutate()}>{tx("다음 배치부터 취소")}</Button>}{!active && <Button onClick={()=>{onDone();setJobId(null);}}>{tx("결과 새로고침")}</Button>}<p className="field__hint">{tx("완료한 문항은 보존되며 모두 미검수 상태예요.")}</p></Card>}
    {batch.isError && <Notice tone="err">{errorMessage(batch.error)}</Notice>}
    {cancel.isError && <Notice tone="err">{errorMessage(cancel.error)}</Notice>}
    {busy && <Spinner label={tx("AI 문항 처리 중")} />}
    {plan.isError && <Notice tone="err">{errorMessage(plan.error)}</Notice>}
    {run.isError && <Notice tone="err">{errorMessage(run.error)}</Notice>}
    {run.data?.quality_reviews && <Card title={tx("AI 의미 검토 후보 · {0}개", run.data.reviewed_candidates ?? 0)}>{Object.entries(run.data.quality_reviews).map(([id,v])=><div key={id}><p>{cases.find((c)=>c.id===id)?.question ?? id}</p><p className="muted">{v.support} · {v.context} · {v.reason}{v.duplicate_of ? tx(" · 유사 문항 {0}", v.duplicate_of) : ""}</p></div>)}</Card>}
    {run.data && !run.data.quality_reviews && <Notice tone={run.data.added === run.data.requested ? "ok" : "warn"}>{tx("{0}개 요청 · {1}개 저장 · {2}개 검증 탈락 · 누적 전송 원문 구간 {3}/{4} · 비용", run.data.requested, run.data.added, run.data.rejected, run.data.covered_chunks, run.data.total_chunks)}{" "}{run.data.cost === null ? tx("미측정/로컬") : formatNumber(run.data.cost) + tx("원")}{" "}{tx("· {0}. 부족 유형:", Object.entries(run.data.by_type).map(([t,n]) => tx("{0} {1}개", QTYPE_LABEL[t], n)).join(" · "))}{" "}{Object.entries(run.data.missing_by_type).filter(([,n]) => n > 0).map(([t,n]) => tx("{0} {1}개", QTYPE_LABEL[t], n)).join(" · ") || tx("없음")}{tx(". 모두 미검수예요.")}</Notice>}
  </Modal>;
}


type SemanticScanInfo = {job_id:string;status:string;error?:{message:string}|null;progress_done:number;progress_total:number;threshold:number;model_revision:string;stale:boolean;result?:{cases:number;pairs_examined:number;pairs_expected:number;matches:number;truncated:boolean;model_id:string;candidates:{a:string;b:string;similarity:number}[]}|null};
function SemanticScanPanel({pid,did,cases}:{pid:string;did:string;cases:EvalCaseItem[]}) {
  useLang();
  const [threshold,setThreshold]=useState(0.9);
  const path=`/projects/${pid}/datasets/${did}/semantic-scan`;
  const scan=useQuery({queryKey:["semantic-scan",pid,did],queryFn:()=>api.get<SemanticScanInfo|null>(path),refetchInterval:q=>["queued","running"].includes(q.state.data?.status??"")?1000:false});
  const start=useMutation({mutationFn:()=>api.post(path,{threshold}),onSuccess:()=>scan.refetch()});
  const cancel=useMutation({mutationFn:()=>api.post(`/jobs/${scan.data?.job_id}:cancel`,{}),onSuccess:()=>scan.refetch()});
  const active=["queued","running"].includes(scan.data?.status??"");
  const byId=new Map(cases.map(c=>[c.id,c.question]));
  return <Card title={tx("전체 문항 의미 유사도 검사")}>
    <p className="field__hint">{tx("설치된 로컬 E5로 적격 문항 최대 2,000개의 모든 쌍을 비교해요. test·제외 문항은 대상이 아니며 유사도는 의미 중복의 후보이지 확정 판정이 아니에요.")}</p>
    <TextField id="semantic-threshold" label={tx("코사인 유사도 기준")} type="number" min={0.5} max={1} step={0.01} value={threshold} onChange={e=>setThreshold(Number(e.target.value))}/>
    <Button disabled={active||start.isPending||!Number.isFinite(threshold)||threshold<0.5||threshold>1} onClick={()=>start.mutate()}>{tx("전체 쌍 비교 실행")}</Button>
    {active&&<Button disabled={cancel.isPending} onClick={()=>cancel.mutate()}>{tx("비교 취소")}</Button>}
    {scan.data&&<p>{tx("{0} · {1}/{2} · 실행 기준 {3}", scan.data.status, scan.data.progress_done, scan.data.progress_total, scan.data.threshold)}</p>}
    {scan.data?.stale&&<Notice tone="warn">{tx("문항이 변경됐어요. 기존 결과는 현재 평가셋에 적용하지 말고 다시 비교하세요.")}</Notice>}
    {scan.data?.error&&<Notice tone="warn">{errorText(scan.data.error)}</Notice>}
    {scan.data?.result&&<><p>{tx("{0}문항 · {1}/{2}쌍 비교 · 유사 후보 {3}쌍", scan.data.result.cases, formatNumber(scan.data.result.pairs_examined), formatNumber(scan.data.result.pairs_expected), formatNumber(scan.data.result.matches))}{scan.data.result.truncated?tx(" (상위 200쌍 표시)"):""}</p>
      <details><summary>{tx("유사 후보 확인")}</summary>{scan.data.result.candidates.map(p=><p key={p.a+p.b}>{(p.similarity*100).toFixed(1)}% · {byId.get(p.a)??p.a} / {byId.get(p.b)??p.b}</p>)}</details></>}
    {[start.error,cancel.error,scan.error].filter(Boolean).map((e,i)=><Notice key={i} tone="warn">{errorMessage(e)}</Notice>)}
  </Card>;
}
