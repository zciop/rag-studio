// 연구 기록에서 자동으로 만드는 보고서(P5-06). 기록에 없는 값은 만들지 않고 '기록 없음'이라고 적는다.
import type { ResearchEvidence, ResearchRun } from "../../api/client";
import { translate, type Lang } from "../../i18n/messages";
import { formatDateTime, formatNumber } from "../../i18n/format";
import { inLang, sx } from "../../i18n/tx";
import { causeText, metricValue, reasons, type TFn } from "./shared";
import type { Replay, Review } from "./types";

// 사용자가 쓴 글이 제목·표·링크·HTML로 바뀌지 않게 한다.
const cell = (v: string) => v.replace(/\s+/g, " ").replace(/([\\`*_[\]<>|#])/g, "\\$1").trim();
const row = (values: string[]) => `| ${values.join(" | ")} |`;
const table = (head: string[], rows: string[][]) => [row(head), row(head.map(() => "---")), ...rows.map(row)].join("\n");
const list = (rows: string[], none: string) => (rows.length ? rows.map((x) => `- ${x}`).join("\n") : none);

export function buildReport(run: ResearchRun, r: Replay, review: Review | undefined, lang: Lang): string {
  return inLang(lang, () => {
    const t: TFn = (key, params) => translate(lang, key, params);
    const none = t("replay.notRecorded");
    const text = (v: string | null | undefined) => (v ? cell(v) : none);
    const num = (v: number | null | undefined, digits = 3) => (v === null || v === undefined ? none : formatNumber(v, { maximumFractionDigits: digits }));
    const won = (v: number | null | undefined) => (v === null || v === undefined ? none : t("research.won", { n: num(v) }));
    const date = (v: string | null) => (v ? formatDateTime(v, { dateStyle: "medium", timeStyle: "medium" }) : none);
    const hash = (v: string | null | undefined) => (v ? `\`${v}\`` : none);
    const role = (e: { role: string; label?: string | null }) => t(`replay.role.${e.role}`) + (e.label && e.role === "other" ? `: ${cell(sx(e.label))}` : "");
    const evidence = run.steps.filter((s) => s.kind === "evidence").at(-1)?.detail as unknown as ResearchEvidence | undefined;
    const measured = r.evaluations.filter((e) => !e.missing);
    const g = r.regressions;
    const c = r.reproduce;
    const s = review?.study;
    const out = [
      `# ${t("replay.r.title")}`,
      t("replay.r.auto") + " " + t("replay.r.original"),
      `## ${t("replay.r.run")}`,
      table([t("replay.item"), t("replay.r.run")], [
        ["ID", `\`${r.id}\``],
        [t("replay.r.purpose"), text(r.purpose)],
        [t("replay.status"), t(`research.status.${r.status}`)],
        [t("replay.r.reason"), r.reason ? cell(sx(r.reason)) : none],
        [t("research.planner"), t(`research.source.${r.source}`) + (run.model ? ` · ${cell(run.model)}` : "")],
        [t("replay.when"), date(r.created_at)],
        [t("replay.r.ended"), date(r.ended_at)],
        [t("replay.sources"), r.sources.missing || r.sources.seq === null ? none : t("replay.sourceLine", { seq: r.sources.seq, n: r.sources.total ?? "—" })],
        [t("replay.dataset"), r.dataset ? `${cell(r.dataset.name)} v${r.dataset.version}` : none],
        [t("replay.cost"), t("replay.costLine", { evaluations: won(r.cost.evaluations), planner: won(r.cost.planner.cost) })],
      ]),
      `## ${t("replay.r.hypotheses")}`,
      run.hypotheses?.length
        ? table([t("research.hypothesis"), t("research.stage"), t("research.change"), t("research.result")], run.hypotheses.map((h) => [
          `${h.id}: ${text(h.statement)}`, t(`research.stage.${h.stage}`),
          h.changes.map((x) => cell(`${x.node}${x.parameter ? `.${x.parameter}` : ""}: ${JSON.stringify(x.before ?? null)} → ${JSON.stringify(x.after ?? null)}`)).join("; ") || "—",
          t(`research.outcome.${h.outcome}`) + (h.problem ? ` (${cell(sx(h.problem))})` : ""),
        ])) : t("replay.r.none"),
      `## ${t("replay.measured")}`,
      measured.length
        ? table([t("replay.r.setup"), t("replay.version"), t("replay.split"), t("replay.ran"), t("replay.r.metric"), t("replay.score"), t("replay.other")], measured.flatMap((e) =>
          Object.entries(e.metrics ?? {}).filter(([, m]) => m.value !== null || m.eligible || m.unsupported).map(([name, m]) => [
            role(e), e.version_seq ? `v${e.version_seq}` : none, `${e.split ?? none} · ${e.mode} · k=${e.k}`, `${e.executed}/${e.total}`, name + (name === r.primary_metric ? " *" : ""),
            t("replay.scoreCell", { value: metricValue(m), n: m.eligible ?? "—" }),
            t("replay.otherCell", { excluded: m.excluded ?? "—", unsupported: m.unsupported ?? "—", failed: m.failed ?? "—" }),
          ]))) : none,
      ...r.evaluations.filter((e) => e.missing).map((e) => `- ${role(e)}: ${t("replay.evaluationGone")}`),
      `## ${t("replay.r.failures")}`,
      evidence ? t("replay.failures", { total: evidence.total, failed: evidence.failed }) : none,
      ...(evidence?.cases.length ? [list(evidence.cases.map((x) => `${x.ref} · ${cell(x.question)} · ${x.cause_label ? cell(sx(x.cause_label)) : causeText(t, "unknown")}`), "")] : []),
      `## ${t("replay.regressions")}`,
      g ? t("replay.regressionLine", { n: g.compared, improved: g.improved, worsened: g.worsened, invalid: g.invalid }) : t("replay.regressionUnknown"),
      ...(g ? [list(g.cases.map((x) => `${text(x.question)}: ${x.metrics.map((m) => `${m.metric} ${num(m.before)} → ${num(m.after)}`).join(", ")}`), t("replay.regressionNone"))] : []),
      `## ${t("replay.limits")}`,
      list(r.caveats.map((x) => t(`replay.caveat.${x}`)), t("replay.r.none")),
      `${t("replay.stopLimits")}: ${r.limits ? Object.entries(r.limits).map(([k, v]) => `${k}=${v}`).join(", ") : none}`,
      `## ${t("replay.r.human")}`,
      !s ? none : !s.raters ? t("replay.r.humanZero") : t("replay.r.humanLine", { raters: s.raters, responses: s.responses, missing: s.missing, exact: metricNumber(s.agreement.exact), alpha: metricNumber(s.agreement.alpha) }),
      ...(s?.raters ? [list(s.systems.map((x) => `${t(`replay.role.${x.system}`)}: ${metricNumber(x.mean)} (n=${x.rated})`), "")] : []),
      ...(review?.rehearsal.responses ? [t("replay.r.rehearsal", { n: review.rehearsal.responses })] : []),
      `## ${t("replay.conditions")}`,
      measured.length ? measured.map((e) => {
        const p = e.reproduction;
        return [`### ${role(e)}`, list([
          `${t("replay.code")}: ${hash(p?.code_sha256)}`,
          `${t("replay.environment")}: ${p?.environment ? `RAG Studio ${p.environment.app} · Python ${p.environment.python} · ${p.environment.system}` : none}`,
          `${t("replay.config")}: ${hash(p?.config_hash)}`, `${t("replay.dataset")}: ${hash(p?.dataset_sha256)}`, `${t("replay.prompt")}: ${hash(p?.prompt_sha256)}`,
          `${t("replay.evaluator")}: ${p?.evaluator ? t("replay.evaluatorValue", { metric: p.evaluator.metric_def_version ?? none, rules: p.evaluator.answer_rules_version ?? none }) : none}`,
          `${t("replay.seed")}: ${p?.seed ?? none}`, `${t("replay.result")}: ${hash(e.result_sha256)}`,
        ], none)].join("\n\n");
      }).join("\n\n") : none,
      `### ${t("replay.documents")}`,
      list(r.sources.documents.map((d) => `${d.name ? cell(d.name) : t("replay.unnamed")} · ${hash(d.sha256)}${d.deleted ? ` · **${t("replay.gone")}**` : ""}`), none),
      `## ${t("replay.command")}`,
      ...(c.possible && c.command ? [`\`\`\`\n${c.command}\n\`\`\``, t("replay.commandHint")] : [t("replay.blocked"), list(reasons(t, c.blockers), none)]),
      ...(c.notes.length ? [`${t("replay.notes")}:`, list(c.notes.map((x) => t(`replay.note.${x}`)), "")] : []),
      ...(r.reruns.length ? [`### ${t("replay.reruns")}`, list(r.reruns.flatMap((x) => x.pairs.map((p) => `${date(x.at)} · ${t(`replay.role.${p.role}`)}: ${rerunText(t, p)}`)), "")] : []),
    ];
    return `${out.join("\n\n")}\n`;
  });
}

export const metricNumber = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toFixed(3));

export function rerunText(t: TFn, p: Replay["reruns"][number]["pairs"][number]): string {
  if (p.status === "running") return t("replay.rerunRunning");
  if (p.status !== "done" || p.same === null) return t("replay.rerunFailed");
  const text = p.same ? t("replay.rerunSame", { n: p.cases ?? "—" }) : t("replay.rerunDifferent", { total: p.cases ?? "—", n: p.changed_cases?.length ?? "—" });
  return p.same_code === false ? `${text} · ${t("replay.rerunCode")}` : text;
}
