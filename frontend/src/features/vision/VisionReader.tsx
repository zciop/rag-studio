// 스캔 쪽을 Nemotron 3.5 Super VL(Nebius Token Factory 직결)로 읽는 유료 기능.
// 보내기 전에 쪽 수·최대 비용·막는 이유를 보여 주고, 사용자가 확인한 뒤에만 실행한다.
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage } from "../../api/client";
import { Badge, Button, Checkbox, Notice, Spinner } from "../../components/ui";
import { Modal } from "../../components/Modal";
import { useUsd } from "../../components/useUsd";
import { localeTag, sx, tx, useLang } from "../../i18n/tx";

export const VISION_PROFILE = "nebius-nemotron-vl";

export interface VisionPreview {
  model: string;
  endpoint: string;
  pages: number[];
  saved_pages: number[];
  remaining: number;
  tokens_out_max: number;
  cost_max: number | null;
  price_updated_at: string | null;
  blocker: { code: string; message: string } | null;
}

// 막힌 이유마다 고칠 수 있는 화면. 목록에 없으면 연결 설정으로 보낸다.
const FIX: Record<string, string> = {
  EXTERNAL_BLOCKED: "security",
  BUDGET_ZERO: "budget",
  BUDGET_EXCEEDED: "budget",
  BUDGET_RECONCILIATION_REQUIRED: "budget",
};

// 앞서 API로 고른 쪽과 추론 설정을 이어받지 않는다. 미리보기와 실행이 같은 설정을 보낸다.
export function visionOptions(kind: string, confirmed: boolean): Record<string, unknown> {
  const engine = kind === "pdf" ? { ocr: true, ocr_profile: VISION_PROFILE } : { image_engine: VISION_PROFILE };
  return { ...engine, provider_id: "nebius", pages: null, vision_thinking: false, confirm_cost: confirmed };
}

export function VisionReader({ pid, docId, kind, disabled, onRun }: {
  pid: string;
  docId: string;
  kind: string;
  disabled: boolean;
  onRun: (options: Record<string, unknown>) => void;
}) {
  useLang();
  const usd = useUsd();
  const [open, setOpen] = useState(false);
  const [agreed, setAgreed] = useState(false);
  const preview = useQuery({
    queryKey: ["vision-preview", pid, docId],
    enabled: open,
    gcTime: 0,
    queryFn: () => api.post<VisionPreview>(`/projects/${pid}/sources/${docId}:vision-preview`, visionOptions(kind, false)),
  });
  const p = preview.data;
  const nothing = !!p && p.pages.length === 0 && p.saved_pages.length === 0;
  const free = !!p && p.pages.length === 0 && p.saved_pages.length > 0;
  const ready = !!p && !p.blocker && !nothing && (free || agreed);
  return (
    <>
      <Button disabled={disabled} onClick={() => { setAgreed(false); setOpen(true); }}>{tx("Nemotron VL로 스캔 쪽 읽기 (유료)")}</Button>
      <Modal
        open={open}
        onOpenChange={setOpen}
        title={tx("Nemotron VL로 스캔 쪽 읽기")}
        description={tx("글자를 뽑을 수 없거나 표가 깨진 쪽의 이미지를 NVIDIA Nemotron 3.5 Super VL에 보내 글과 표로 바꿔요. 이미지는 Nebius Token Factory로 바로 가요.")}
        footer={
          <>
            <Button onClick={() => setOpen(false)}>{tx("취소")}</Button>
            <Button variant="primary" disabled={!ready} onClick={() => { onRun(visionOptions(kind, agreed)); setOpen(false); }}>
              {free ? tx("저장한 결과로 다시 만들기") : tx("확인하고 읽기")}
            </Button>
          </>
        }
      >
        {preview.isError ? (
          <Notice tone="err">{errorMessage(preview.error)}</Notice>
        ) : !p || preview.isFetching ? (
          <Spinner label={tx("보낼 쪽과 비용을 계산하는 중")} />
        ) : nothing ? (
          <Notice>{tx("다시 읽을 쪽을 찾지 못했어요. 보낼 것이 없어서 비용도 들지 않아요.")}</Notice>
        ) : (
          <>
            <dl className="kv">
              <dt>{tx("이번에 보낼 쪽")}</dt>
              <dd>{p.pages.length === 0 ? tx("없음") : tx("{0}쪽 ({1})", p.pages.length, p.pages.join(", "))}</dd>
              <dt>{tx("이미 읽은 쪽")}</dt>
              <dd>{p.saved_pages.length === 0 ? tx("없음") : tx("{0}쪽 · 다시 보내지 않아요", p.saved_pages.length)}</dd>
              {p.remaining > 0 && <><dt>{tx("다음에 읽을 쪽")}</dt><dd>{tx("{0}쪽 · 끝난 뒤 다시 누르면 이어서 읽어요", p.remaining)}</dd></>}
              <dt>{tx("최대 비용")}</dt>
              <dd>
                {p.cost_max === null ? "—" : tx("{0}원", p.cost_max.toLocaleString(localeTag()))}{usd(p.cost_max)} <Badge tone="warn">{tx("추정")}</Badge>
                {p.price_updated_at && <span className="muted"> {tx("단가 확인 {0}", p.price_updated_at)}</span>}
              </dd>
              <dt>{tx("모델")}</dt>
              <dd className="mono">{p.model}</dd>
              <dt>{tx("보내는 곳")}</dt>
              <dd className="mono">{p.endpoint}</dd>
            </dl>
            {p.blocker ? (
              <Notice tone="warn">
                {sx(p.blocker.message)} <Link to={`/settings/${FIX[p.blocker.code] ?? "models"}`}>{tx("설정에서 고치기")}</Link>
              </Notice>
            ) : !free ? (
              <Checkbox id={`vision-confirm-${docId}`} label={tx("쪽 이미지가 외부로 전송되고 비용이 드는 것을 확인했어요")} checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
            ) : null}
            <p className="muted">{tx("모델이 읽은 글은 원본과 대조하기 전까지 검증되지 않은 글로 표시해요. 읽은 뒤 '원문과 나란히 검수'에서 확인해 주세요.")}</p>
          </>
        )}
      </Modal>
    </>
  );
}
