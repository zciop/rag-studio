import type { I18nValue } from "../../i18n";
import { sx } from "../../i18n/tx";
import { CAUSE_LABEL } from "../../routes/FailureCasePage";
import type { Measured, MeasuredMetric, Reason, Replay } from "./types";

export type TFn = I18nValue["t"];

/** 값이 없으면 —, 잴 문항이 없는 지표(미지원)면 N/A, 실패는 0으로 이미 들어 있다. */
export function metricValue(m: MeasuredMetric | undefined): string {
  if (!m) return "—";
  if (m.value !== null) return m.value.toFixed(3);
  return m.unsupported && !m.scored ? "N/A" : "—";
}

const known = (t: TFn, key: string) => { const text = t(key); return text === key ? null : text; };

/** 재현할 수 없는 이유. 서버가 문장을 주면 그 문장을, 아니면 코드의 설명을 쓴다. */
export function reasonText(t: TFn, r: Reason): string {
  return known(t, `replay.why.${r.code}`) ?? (r.message ? sx(r.message) : t("replay.why.other"));
}

export const causeText = (t: TFn, code: string) => CAUSE_LABEL[code] ?? (code === "unknown" ? t("research.stage.unknown") : code);

/** 같은 이유는 한 번만 적는다. */
export const reasons = (t: TFn, rows: Reason[]) => [...new Set(rows.map((r) => reasonText(t, r)))];

export function side(r: Replay, role: "baseline" | "candidate"): Measured | undefined {
  return r.evaluations.find((e) => e.evaluation_id === r.pair[role]);
}

/** 두 기록을 바로 견줘도 되는지. 하나라도 모르면 다르다고 본다. */
export function comparable(a: Replay, b: Replay): boolean {
  const key = (r: Replay) => { const e = side(r, "baseline"); return e && !e.missing && e.case_sha256 && e.snapshot_id ? [e.case_sha256, e.snapshot_id, e.mode, e.k].join(" ") : null; };
  return key(a) !== null && key(a) === key(b);
}

export function download(name: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
