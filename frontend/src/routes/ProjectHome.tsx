// Project home: lead with the next concrete action and current readiness, not technical experiments.
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type Overview, type ProductContractDetail } from "../api/client";
import { JOB_KIND, JOB_STATUS, formatTime } from "../components/status";
import { SemanticGraphPanel } from "./SemanticGraphPanel";
import { Badge, Button, Card, Notice, Spinner } from "../components/ui";
import { useI18n } from "../i18n";
import { sx, tx, useLang } from "../i18n/tx";

const STAGE_TONE = { done: "ok", todo: "neutral", unavailable: "warn" } as const;
const STAGE_TEXT = { get done() { return tx("확인 완료"); }, get todo() { return tx("미확인"); }, get unavailable() { return tx("사용 불가"); } } as const;

export function ProjectHome() {
  useLang();
  const { pid = "" } = useParams();
  const nav = useNavigate();
  const ov = useQuery({
    queryKey: ["overview", pid],
    queryFn: () => api.get<Overview>(`/projects/${pid}/overview`),
    refetchOnMount: "always",
    refetchInterval: (q) => q.state.data?.recent_jobs.some(j => j.status === "queued" || j.status === "running") ? 2000 : false,
  });

  if (ov.isLoading) return <Spinner />;
  if (ov.isError) return <Notice tone="err">{errorMessage(ov.error)} <Button size="sm" onClick={()=>void ov.refetch()}>{tx("다시 확인")}</Button></Notice>;
  const d = ov.data!;
  const done = d.readiness.filter(s=>s.status==="done").length;
  const indexReady = d.readiness.some(s=>s.key==="index"&&s.status==="done");
  const sourceBlocked = ["review_sources","refresh_snapshot"].includes(d.next_action.kind);
  const evaluated = d.readiness.some(s=>s.key==="quality"&&s.status==="done");
  const base = `/projects/${pid}`;

  return (
    <div className="page project-home">
      <header className="page__head">
        <div>
          <h1 className="page__title">{d.project.name}</h1>
          <p className="page__sub">{tx("자료 {0}개 · 비용 한도 {1}원", d.source_count, d.project.budget_limit.toLocaleString("ko-KR"))}</p>
        </div>
        <Link to={base+"/settings"}>{tx("프로젝트 설정")}</Link>
      </header>

      <section aria-label={tx("지금 할 일")} className="project-home__next">
        <p className="muted">{tx("다음 할 일")}</p>
        <h2>{sx(d.next_action.label)}</h2>
        <p>{sx(d.next_action.reason)}</p>
        {sourceBlocked&&<p className="muted">{tx("현재 자료의 처리 상태를 확인한 뒤 질문과 내보내기를 진행하세요.")}</p>}
        <div className="row wrap">
          <Button variant="primary" onClick={() => nav(d.next_action.href)}>{sx(d.next_action.label)}</Button>
          {indexReady&&!sourceBlocked&&d.next_action.kind!=="open_playground"&&<Button onClick={()=>nav(base+"/playground")}>{tx("실제 질문으로 확인")}</Button>}
          {evaluated&&indexReady&&!sourceBlocked&&<Button onClick={()=>nav(base+"/export")}>{tx("내보내기 점검")}</Button>}
        </div>
        <p className="row wrap"><Link to={base+"/purpose"}>{tx("목적 정하기")}</Link><Link to={base+"/tools"}>{tx("작업 도구")}</Link></p>
      </section>

      <section aria-label={tx("현재 RAG 준비 상태")} className="project-home__section">
        <div className="project-home__heading">
          <h2>{tx("현재 RAG 준비 상태")}</h2>
          <span className="muted">{tx("{0}/{1}개 확인", done, d.readiness.length)}</span>
        </div>
        <progress className="project-home__progress" aria-label={tx("실행 기록으로 확인한 준비 단계")} value={done} max={Math.max(1,d.readiness.length)}/>
        <p className="muted">{tx("실제 실행 기록 기준이에요. 준비 단계 완료는 답변 정확도나 평가 합격을 뜻하지 않아요.")}</p>
        <ol className="project-home__steps">
          {d.readiness.map((s,i)=>(
            <li key={s.key}>
              <span className="project-home__step-number" aria-hidden="true">{i+1}</span>
              <div className="project-home__step-copy">
                <Link to={s.href}>{sx(s.label)}</Link>
                <p className="muted">{sx(s.detail)}</p>
              </div>
              <Badge tone={STAGE_TONE[s.status]}>{STAGE_TEXT[s.status]}</Badge>
            </li>
          ))}
        </ol>
      </section>

      <section aria-label={tx("평가와 현재 구성")} className="project-home__section">
        <h2>{tx("품질 확인")}</h2>
        <GoalCard pid={pid} />
        <Card title={tx("마지막 평가 이후 변화")}>
          <p className={d.change.comparable ? undefined : "muted"}>{sx(d.change.sentence)}</p>
          {d.change.evaluation_ids.length>0&&<p className="row wrap">{d.change.evaluation_ids.map((id,i)=>(
            <Link key={id} to={base+"/evaluations/"+id} className="mono">{d.change.evaluation_ids.length===2?(i===0?tx("이전 평가"):tx("마지막 평가")):tx("마지막 평가")} {id}</Link>
          ))}</p>}
        </Card>
        <Card title={tx("현재 구성")}>
          {d.active_version?<><p>{tx("활성 버전 v{0}", d.active_version.seq)}{d.active_version.note?` · ${sx(d.active_version.note)}`:""}</p><p className="row wrap"><Link to={base+"/builder/versions"}>{tx("버전 비교")}</Link><span className="muted mono">{d.active_version.config_hash.slice(0,12)}</span></p></>:<p className="muted">{tx("활성 버전이 없어요. 구성 추천 또는 Builder에서 첫 구성을 준비하세요.")}</p>}
        </Card>
      </section>

      <section aria-label={tx("최근 기록 및 고급 실험")} className="project-home__section">
        <details className="project-home__history">
          <summary>{tx("최근 기록 {0}건", d.recent_jobs.length)}</summary>
          <div className="row wrap"><Link to={base+"/jobs"}>{tx("실행 이력 전체")}</Link><span className="muted mono">{d.project.id}</span></div>
          {d.recent_jobs.length===0?<p className="muted">{tx("아직 실행 기록이 없어요.")}</p>:<ul className="project-home__jobs">{d.recent_jobs.map(j=>(
            <li key={j.id}><span>{JOB_KIND[j.kind]??j.kind}</span><Badge tone={JOB_STATUS[j.status].tone}>{JOB_STATUS[j.status].label}</Badge><time className="muted" dateTime={j.created_at}>{formatTime(j.created_at)}</time></li>
          ))}</ul>}
        </details>
        {d.source_count>0&&<SemanticGraphPanel key={pid} pid={pid}/>}
      </section>
    </div>
  );
}

const GOAL_TONE = { met: "ok", unmet: "err", unmeasured: "neutral" } as const;

/** 목표와 성공 조건. 판정은 제품 계약 화면과 같은 값을 읽기만 하고, 잰 적이 없으면 미측정으로 둔다. */
function GoalCard({ pid }: { pid: string }) {
  const { t } = useI18n();
  const contract = useQuery({ queryKey: ["contract", pid], queryFn: () => api.get<ProductContractDetail | null>(`/projects/${pid}/contract`) });
  const c = contract.data;
  const criteria = c?.judgement.criteria ?? [];
  return (
    <Card title={tx("목표와 성공 조건")}>
      {contract.isLoading && <Spinner />}
      {contract.isError && <p className="muted">{errorMessage(contract.error)}</p>}
      {contract.isSuccess && (c ? <>
        <p>{c.content.purpose}</p>
        {criteria.length > 0
          ? <p className="row wrap">{(["met", "unmet", "unmeasured"] as const).map((status) => {
              const count = criteria.filter((x) => x.status === status).length;
              return count > 0 && <Badge key={status} tone={GOAL_TONE[status]}>{t(`contract.${status}`)} {count}/{criteria.length}</Badge>;
            })}</p>
          : <p className="muted">{tx("숫자로 정한 성공 조건이 아직 없어요.")}</p>}
      </> : <p className="muted">{tx("무엇을 이루면 성공인지 적어 두면 평가 결과로 달성 여부를 보여 줘요.")}</p>)}
      <Link to={`/projects/${pid}/contract`}>{c ? tx("목표 보기·바꾸기") : tx("목표 적기")}</Link>
    </Card>
  );
}
