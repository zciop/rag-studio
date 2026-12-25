// 실험 목록 + 새 실험(조건 고정: 잠긴 평가셋·스냅샷·split·k·지표)
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, errorMessage, type DatasetInfo, type ExperimentListItem, type ExperimentSummary } from "../api/client";
import { Modal } from "../components/Modal";
import { Button, Card, Checkbox, EmptyState, Notice, Segmented, SelectField, Spinner, TextField } from "../components/ui";
import { LoadProblems } from "../components/LoadProblems";
import { tx, useLang } from "../i18n/tx";

export function ExperimentsPage() {
  useLang();
  const { pid = "" } = useParams();
  const nav = useNavigate();
  const [open, setOpen] = useState(false);
  const list = useQuery({ queryKey: ["experiments", pid], queryFn: () => api.get<ExperimentListItem[]>(`/projects/${pid}/experiments`) });
  const datasets = useQuery({ queryKey: ["datasets", pid], queryFn: () => api.get<DatasetInfo[]>(`/projects/${pid}/datasets`) });
  const frozen = (datasets.data ?? []).filter((d) => d.frozen);
  const dsName = (id: string) => {
    const d = datasets.data?.find((x) => x.id === id);
    return d ? `${d.name} v${d.version}` : id;
  };

  const [name, setName] = useState(tx("검색 방식 비교"));
  const [did, setDid] = useState<string | null>(null);
  const [split, setSplit] = useState("dev");
  const [mode, setMode] = useState<"retrieve" | "answer">("retrieve");
  const [k, setK] = useState("5");
  const [gate, setGate] = useState(false);
  const [primary, setPrimary] = useState("ndcg");
  const [quality, setQuality] = useState("0.5");
  const [regression, setRegression] = useState("0");
  const [latency, setLatency] = useState("30000");
  const datasetId = did ?? frozen[0]?.id ?? "";
  const chosen = frozen.find((d) => d.id === datasetId);
  const splitOptions = [
    { value: "dev", label: tx("dev · {0}문항 (권장)", chosen?.splits.dev ?? 0) },
    { value: "train", label: tx("train · {0}문항", chosen?.splits.train ?? 0) },
    ...((chosen?.splits.test ?? 0) === 0 ? [{ value: "__all__", label: tx("전체(최종 test 없음)") }] : []),
  ];
  const selectedSplit = splitOptions.some((o) => o.value === split) ? split : "dev";
  const selectedCount = selectedSplit === "__all__" ? chosen?.review.reviewed ?? 0
    : selectedSplit === "train" ? chosen?.splits.train ?? 0 : chosen?.splits.dev ?? 0;
  const create = useMutation({
    mutationFn: () =>
      api.post<ExperimentSummary>(`/projects/${pid}/experiments`, {
        name,
        dataset_id: datasetId,
        split: selectedSplit === "__all__" ? null : selectedSplit,
        mode,
        k: Number(k) || 5,
        primary_metric: primary,
        ...(gate ? { acceptance: { min_quality: Number(quality), max_regression_ratio: Number(regression) / 100, max_p95_ms: Number(latency) } } : {}),
      }),
    onSuccess: (e) => nav(`/projects/${pid}/experiments/${e.id}`),
  });

  return (
    <div className="page page--wide">
      <header className="page__head">
        <div>
          <h1 className="page__title">{tx("실험")}</h1>
          <p className="page__sub">{tx("같은 조건(잠긴 평가셋·같은 스냅샷·같은 k와 지표)에서 여러 구성 버전을 비교해요. 두 후보 차이에는 항상 95% 구간이 붙어요.")}</p>
        </div>
        <Button variant="primary" onClick={() => setOpen(true)}>
          {tx("새 실험")}
        </Button>
      </header>
      <LoadProblems queries={[datasets]} />
      <Card title={tx("실험 목록")}>
        {list.isLoading ? (
          <Spinner />
        ) : list.isError ? (
          <Notice tone="err">{errorMessage(list.error)}</Notice>
        ) : !list.data?.length ? (
          <EmptyState title={tx("아직 실험이 없어요")} body={tx("평가셋을 잠근 뒤 ‘새 실험’으로 비교 조건을 고정하세요.")} />
        ) : (
          <div className="table-scroll" tabIndex={0}><table className="table">
            <thead>
              <tr>
                <th>{tx("실험")}</th>
                <th>{tx("평가셋")}</th>
                <th>split</th>
                <th>{tx("후보")}</th>
              </tr>
            </thead>
            <tbody>
              {list.data.map((e) => (
                <tr key={e.id} onClick={() => nav(`/projects/${pid}/experiments/${e.id}`)}>
                  <td>
                    <Link to={`/projects/${pid}/experiments/${e.id}`} onClick={(ev) => ev.stopPropagation()}>
                      {e.name}
                    </Link>
                  </td>
                  <td>{dsName(e.dataset_id)}</td>
                  <td className="muted">{e.split ?? tx("전체")}</td>
                  <td>{e.candidates}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </Card>

      <Modal
        open={open}
        onOpenChange={setOpen}
        title={tx("새 실험")}
        description={tx("비교 조건을 여기서 고정해요. 조건이 다른 후보는 나중에 추가할 수 없어요.")}
        footer={
          <Button variant="primary" disabled={!datasetId || !name.trim() || !selectedCount || create.isPending} onClick={() => create.mutate()}>
            {tx("실험 만들기")}
          </Button>
        }
      >
        {frozen.length === 0 ? (
          <Notice tone="warn">
            {tx("잠긴 평가셋이 없어요. 후보마다 같은 문항으로 비교하려면")}{" "}<Link to={`/projects/${pid}/datasets`}>{tx("평가셋")}</Link>{tx("에서 ‘새 버전으로 잠그기’를 먼저 하세요.")}
          </Notice>
        ) : (
          <>
            <TextField id="exp-name" label={tx("실험 이름")} value={name} onChange={(e) => setName(e.target.value)} />
            <div className="grid-cols-2">
              <SelectField
                id="exp-ds"
                label={tx("평가셋(잠긴 버전)")}
                value={datasetId}
                onChange={(e) => { setDid(e.target.value); setSplit("dev"); }}
                options={frozen.map((d) => ({ value: d.id, label: tx("{0} v{1} · 검수 {2}문항", d.name, d.version, d.review.reviewed) }))}
              />
              <SelectField
                id="exp-split"
                label="split"
                value={selectedSplit}
                onChange={(e) => setSplit(e.target.value)}
                options={splitOptions}
              />
            </div>
            <p className="muted">{tx("최종 test 문항은 실험에 포함하지 않아요. 최종 후보의 test 평가는 평가 화면에서 실행해요.")}</p>
            {!selectedCount && <Notice tone="warn">{tx("선택한 split에 검수 완료 문항이 없어요. 문항이 있는 split을 선택하거나 평가셋을 보강하세요.")}</Notice>}
            <div className="grid-cols-2">
              <div className="field">
                <span className="field__label">{tx("평가 범위")}</span>
                <Segmented<"retrieve" | "answer">
                  label={tx("평가 범위")}
                  value={mode}
                  onChange={setMode}
                  options={[
                    { value: "retrieve", label: tx("검색만") },
                    { value: "answer", label: tx("답변까지") },
                  ]}
                />
              </div>
              <TextField id="exp-k" label="k" inputMode="numeric" value={k} onChange={(e) => setK(e.target.value)} />
            </div>
            <SelectField id="exp-primary" label={tx("주 평가 지표")} value={primary} onChange={(e) => setPrimary(e.target.value)} options={[{value:"ndcg",label:"nDCG"},{value:"recall",label:"Recall"},{value:"mrr",label:"MRR"},{value:"hit",label:"Hit"},{value:"precision",label:"Precision"},{value:"map",label:"MAP"}]} />
            <Checkbox id="exp-gate" label={tx("후보 적용에 목표 성능·회귀 기준 적용")} checked={gate} onChange={(e) => setGate(e.target.checked)} />
            {gate && <><p className="field__hint">{tx("첫 번째 후보 A의 최초 평가를 기준으로 고정해요. 기준을 통과한 후보만 실험 화면에서 적용할 수 있어요.")}</p><div className="grid-cols-2"><TextField id="exp-goal" label={tx("최소 주 지표 (0~1)")} type="number" min={0} max={1} step={0.01} value={quality} onChange={(e)=>setQuality(e.target.value)} /><TextField id="exp-regression" label={tx("허용 하락 문항 비율 (%)")} type="number" min={0} max={100} value={regression} onChange={(e)=>setRegression(e.target.value)} /><TextField id="exp-p95" label={tx("최대 p95 지연 (ms)")} type="number" min={1} max={600000} value={latency} onChange={(e)=>setLatency(e.target.value)} /></div></>}
            {create.isError && <Notice tone="err">{errorMessage(create.error)}</Notice>}
          </>
        )}
      </Modal>
    </div>
  );
}
