// Excel 표 읽기 설정과 읽기 전용 SQL. 서버의 TableOptions와 같은 이름·기본값을 쓴다.
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, errorMessage } from "../api/client";
import { Badge, Button, Card, Checkbox, Notice, SelectField, TextField } from "../components/ui";
import { useI18n } from "../i18n";

export type ExcelOptions = {
  header_row: number;
  header_rows: number;
  last_row: number | null;
  merged: "reject" | "fill";
  formulas: "reject" | "cached";
  hidden_rows: "include" | "exclude";
  text_numbers: boolean;
  date_column: string | null;
  fiscal_start_month: number;
  fiscal_label: "start" | "end" | null;
};

export const DEFAULT_OPTIONS: ExcelOptions = {
  header_row: 1, header_rows: 1, last_row: null, merged: "reject", formulas: "reject", hidden_rows: "include",
  text_numbers: false, date_column: null, fiscal_start_month: 1, fiscal_label: null,
};

export type ExcelLayout = {
  suggested_header: { row: number; rows: number };
  merged_ranges: number;
  hidden_rows: number;
  total_rows: number[];
  date_system: string;
  sheet_unit: string | null;
  converted_text_columns: string[];
  formula_cells: number;
  formula_verified: number;
  unusable_cells: number;
};

export type ResultLayout = { hidden_rows_used: number; total_rows_used: number[]; formula_unverified: string[] };
export type SheetNotes = ResultLayout & { sheet: string };
export type Measure = { currency: string | null; currency_missing: boolean; unit: string | null; scale: number; percent: boolean; sheet_unit: string | null };

const whole = (n: number, low: number, high: number) => Number.isInteger(n) && n >= low && n <= high;

export function optionsProblem(o: ExcelOptions): "excel.invalid" | "excel.fiscalNeeded" | null {
  if (!whole(o.header_rows, 1, 5) || (o.last_row !== null && !whole(o.last_row, o.header_row + o.header_rows, 20000))) return "excel.invalid";
  return o.fiscal_start_month !== 1 && !o.fiscal_label ? "excel.fiscalNeeded" : null;
}

/** 기본값과 다른 설정만 주소에 넣는다. */
export function optionsQuery(o: ExcelOptions): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(o)) {
    if (value !== null && (key === "header_row" || value !== DEFAULT_OPTIONS[key as keyof ExcelOptions])) params.set(key, String(value));
  }
  return params.toString();
}

export function ExcelOptionsPanel({ value, columns, layout, disabled, onChange }: {
  value: ExcelOptions; columns: string[]; layout?: ExcelLayout | null; disabled: boolean; onChange: (next: ExcelOptions) => void;
}) {
  const { t } = useI18n();
  const set = (patch: Partial<ExcelOptions>) => onChange({ ...value, ...patch });
  const number = (raw: string) => (raw.trim() === "" ? 0 : Number(raw));
  const problem = optionsProblem(value);
  const hint = layout?.suggested_header;
  const differs = hint && (hint.row !== value.header_row || hint.rows !== value.header_rows);
  const facts = layout ? [
    layout.merged_ranges > 0 && t("excel.merged", { n: layout.merged_ranges }),
    layout.hidden_rows > 0 && t("excel.hiddenRows", { n: layout.hidden_rows }),
    layout.total_rows.length > 0 && t("excel.totalRows", { rows: layout.total_rows.slice(0, 10).join(", ") }),
    layout.formula_cells > 0 && t("excel.formulas", { n: layout.formula_cells, ok: layout.formula_verified }),
    layout.unusable_cells > 0 && t("excel.unusable", { n: layout.unusable_cells }),
    layout.date_system === "1904" && t("excel.date1904"),
    layout.sheet_unit && t("excel.sheetUnit", { unit: layout.sheet_unit }),
    layout.converted_text_columns.length > 0 && t("excel.converted", { names: layout.converted_text_columns.join(", ") }),
  ].filter(Boolean) : [];
  // 날짜 열을 고르면 '날짜.year' 같은 열이 더해진다. 그 열은 다시 고를 수 없다.
  const dateColumns = columns.filter((c) => !value.date_column || !c.startsWith(`${value.date_column}.`));
  return (
    <details>
      <summary>{t("excel.options")}</summary>
      <div className="stack">
        <p className="muted">{t("excel.optionsHint")}</p>
        {differs && <Notice>{t("excel.suggestion", { row: hint.row, rows: hint.rows })} <Button size="sm" disabled={disabled} onClick={() => set({ header_row: hint.row, header_rows: hint.rows })}>{t("excel.applySuggestion")}</Button></Notice>}
        <div className="grid-2">
          <TextField id="xlsx-header-rows" label={t("excel.headerRows")} value={String(value.header_rows || "")} disabled={disabled} inputMode="numeric" onChange={(e) => set({ header_rows: number(e.target.value) })} />
          <TextField id="xlsx-last-row" label={t("excel.lastRow")} value={value.last_row === null ? "" : String(value.last_row)} disabled={disabled} inputMode="numeric" onChange={(e) => set({ last_row: e.target.value.trim() === "" ? null : Number(e.target.value) })} />
        </div>
        <Checkbox id="xlsx-fill" label={t("excel.fill")} checked={value.merged === "fill"} disabled={disabled} onChange={(e) => set({ merged: e.target.checked ? "fill" : "reject" })} />
        <Checkbox id="xlsx-cached" label={t("excel.cached")} checked={value.formulas === "cached"} disabled={disabled} onChange={(e) => set({ formulas: e.target.checked ? "cached" : "reject" })} />
        <Checkbox id="xlsx-hidden" label={t("excel.hidden")} checked={value.hidden_rows === "exclude"} disabled={disabled} onChange={(e) => set({ hidden_rows: e.target.checked ? "exclude" : "include" })} />
        <Checkbox id="xlsx-text-numbers" label={t("excel.textNumbers")} checked={value.text_numbers} disabled={disabled} onChange={(e) => set({ text_numbers: e.target.checked })} />
        <SelectField id="xlsx-date-column" label={t("excel.dateColumn")} value={value.date_column ?? ""} disabled={disabled}
          options={[{ value: "", label: t("excel.none") }, ...[...new Set([...(value.date_column ? [value.date_column] : []), ...dateColumns])].map((c) => ({ value: c, label: c }))]}
          onChange={(e) => set({ date_column: e.target.value || null, ...(e.target.value ? {} : { fiscal_start_month: 1, fiscal_label: null }) })} />
        {value.date_column && <div className="grid-2">
          <SelectField id="xlsx-fiscal-start" label={t("excel.fiscalStart")} value={String(value.fiscal_start_month)} disabled={disabled}
            options={Array.from({ length: 12 }, (_, i) => ({ value: String(i + 1), label: t("excel.month", { n: i + 1 }) }))}
            onChange={(e) => set({ fiscal_start_month: Number(e.target.value), ...(e.target.value === "1" ? { fiscal_label: null } : {}) })} />
          {value.fiscal_start_month !== 1 && <SelectField id="xlsx-fiscal-label" label={t("excel.fiscalLabel")} value={value.fiscal_label ?? ""} disabled={disabled}
            options={[{ value: "", label: t("excel.fiscalPick") }, { value: "start", label: t("excel.fiscalStartYear") }, { value: "end", label: t("excel.fiscalEndYear") }]}
            onChange={(e) => set({ fiscal_label: (e.target.value || null) as ExcelOptions["fiscal_label"] })} />}
        </div>}
        {problem && <Notice tone="warn">{t(problem)}</Notice>}
        {facts.length > 0 && <p className="muted">{facts.join(" · ")}</p>}
      </div>
    </details>
  );
}

/** 답에 영향을 준 표의 사정(숨긴 행, 합계 행, 확인 못 한 수식, 단위)을 결과 옆에 알린다. */
export function ResultNotes({ layout, measure, mixed, sheet }: { layout?: ResultLayout; measure?: Measure; mixed: boolean; sheet?: string }) {
  const { t, lang } = useI18n();
  const notes = [
    mixed && t("excel.mixedTotal"),
    layout && layout.total_rows_used.length > 0 && t("excel.usedTotals", { rows: layout.total_rows_used.slice(0, 10).join(", ") }),
    layout && layout.hidden_rows_used > 0 && t("excel.usedHidden", { n: layout.hidden_rows_used }),
    layout && layout.formula_unverified.length > 0 && t("excel.usedFormulas", { cells: layout.formula_unverified.slice(0, 20).join(", ") }),
    measure?.currency_missing && t("excel.currencyMissing"),
  ].filter(Boolean) as string[];
  const unit = [measure?.currency, measure?.unit].filter((v, i, all) => v && all.indexOf(v) === i).join(" · ");
  return <>
    {notes.map((note) => <Notice key={note} tone="warn">{sheet ? `${sheet}: ` : ""}{note}</Notice>)}
    {unit && <p className="muted">{t("excel.unit")}: {unit}</p>}
    {measure && measure.scale > 1 && <p className="muted">{t("excel.scaleNote", { unit: measure.unit ?? "", scale: measure.scale.toLocaleString(lang) })}</p>}
    {measure?.sheet_unit && !measure.unit && <p className="muted">{t("excel.sheetUnit", { unit: measure.sheet_unit })}</p>}
    {measure?.percent && <p className="muted">{t("excel.percentNote")}</p>}
  </>;
}

type SqlResult = {
  columns: { name: string; type: string }[]; rows: (string | null)[][]; truncated: boolean; approximate: boolean;
  layouts?: SheetNotes[];
  source_rows: Record<string, { sheet: string; rows: number[]; total: number }> | null; sha256: string;
};

export function ExcelSql({ endpoint, sheet, options, sheets, available }: {
  endpoint: string; sheet: string; options: ExcelOptions; sheets: string[]; available: boolean;
}) {
  const { t } = useI18n();
  const [sql, setSql] = useState(`SELECT * FROM "${sheet.replaceAll('"', '""')}" LIMIT 20`);
  const [extra, setExtra] = useState<string[]>([]);
  const body = { sheets: [{ sheet, options }, ...extra.map((name) => ({ sheet: name }))], sql };
  const run = useMutation({ mutationFn: (request: typeof body) => api.post<SqlResult>(`${endpoint}:sql`, request) });
  // 표 읽기 설정을 바꾸면 앞선 결과는 지금 화면의 설정과 맞지 않으므로 숨긴다.
  const current = JSON.stringify(run.variables) === JSON.stringify(body);
  const result = current ? run.data : undefined;
  const others = sheets.filter((name) => name !== sheet);
  return (
    <Card title={t("sql.title")} actions={<Badge tone="neutral">{t("sql.readonly")}</Badge>}>
      {!available ? <Notice>{t("sql.unavailable")}</Notice> : <div className="stack">
        <p className="muted">{t("sql.hint")}</p>
        {others.length > 0 && <fieldset className="stack"><legend>{t("sql.sheets")}</legend>
          {others.map((name, i) => <Checkbox key={name} id={`sql-sheet-${i}`} label={name} checked={extra.includes(name)} disabled={run.isPending || (!extra.includes(name) && extra.length >= 3)}
            onChange={(e) => { setExtra((old) => e.target.checked ? [...old, name] : old.filter((v) => v !== name)); run.reset(); }} />)}
        </fieldset>}
        <div className="field">
          <label htmlFor="sheet-sql">{t("sql.text")}</label>
          <textarea id="sheet-sql" className="input mono" rows={4} maxLength={4000} value={sql} disabled={run.isPending} spellCheck={false} onChange={(e) => { setSql(e.target.value); run.reset(); }} />
        </div>
        <div className="row"><Button variant="primary" disabled={run.isPending || !sql.trim()} onClick={() => run.mutate(body)}>{run.isPending ? t("sql.running") : t("sql.run")}</Button></div>
        {current && run.isError && <Notice tone="err">{errorMessage(run.error)}</Notice>}
        {result && <div className="stack" aria-live="polite">
          <p className="muted">{result.truncated ? t("sql.truncated", { n: result.rows.length }) : t("sql.rows", { n: result.rows.length })}</p>
          {result.rows.length === 0 ? <p>{t("sql.empty")}</p> : <div className="review-preview" role="region" aria-label={t("sql.title")} tabIndex={0}>
            <div className="table-scroll" tabIndex={0}><table className="table"><thead><tr>{result.columns.map((c, i) => <th key={i}>{c.name}</th>)}</tr></thead>
              <tbody>{result.rows.map((row, i) => <tr key={i}>{row.map((v, j) => <td key={j}>{v ?? <span className="muted">{t("sql.null")}</span>}</td>)}</tr>)}</tbody></table></div>
          </div>}
          {result.layouts?.map((l) => <ResultNotes key={l.sheet} sheet={l.sheet} layout={l} mixed={false} />)}
          {result.approximate && <Notice>{t("sql.approximate")}</Notice>}
          {result.source_rows ? <details><summary>{t("sql.evidence")}</summary>{Object.entries(result.source_rows).map(([name, s]) =>
            <p key={name} className="mono">{t("sql.evidenceOf", { sheet: s.sheet, n: s.total, rows: s.rows.slice(0, 200).join(", ") + (s.total > 200 ? " …" : "") })}</p>)}</details>
            : <p className="muted">{t("sql.noEvidence")}</p>}
        </div>}
      </div>}
    </Card>
  );
}
