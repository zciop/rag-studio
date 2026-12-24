// P05 노드 인스펙터: 백엔드 JSON Schema로 폼을 만든다(UI와 엔진이 같은 파라미터 정의를 쓴다).
import { useState, type CSSProperties } from "react";
import { Icon, iconForNodeType } from "../../app/icons";
import { HelpButton } from "../learning/Learning";
import { Badge, Card, Notice, SelectField } from "../../components/ui";
import { enumOf, type Issue, type JsonSchemaProp, type NodeTypeInfo, type SpecNode } from "./types";

export function Inspector({ node, types, issues, onChange, onSwap, comparisonEtag }: {
  node: SpecNode;
  types: NodeTypeInfo[];
  issues: Issue[];
  onChange: (params: Record<string, unknown>) => void;
  onSwap: (type: string) => void;
  comparisonEtag?: number;
}) {
  const t = types.find((x) => x.type === node.type);
  if (!t) return <Notice tone="err">알 수 없는 노드 타입이에요: {node.type}</Notice>;
  const props = t.params_schema.properties ?? {};
  // 같은 레인·같은 입출력 포트의 노드로만 바꿀 수 있다(가이드 모드 슬롯 교체)
  const swaps = types.filter((x) => x.lane === t.lane && x.output === t.output && x.inputs.join() === t.inputs.join());
  const mine = issues.filter((i) => i.node === node.id);

  return (
    <Card
      title={
        <span className="inspector__node-title">
          <span className="inspector__node-icon">
            <Icon name={iconForNodeType(node.type)} size={16} />
          </span>
          <span>{t.label}</span>
        </span>
      }
      actions={
        <>
          <Badge tone="ok">ACTIVE</Badge>
          <Badge tone={t.lane === "offline" ? "neutral" : "progress"}>{t.lane === "offline" ? "구축 레인" : "질문 레인"}</Badge>
        </>
      }
    >
      <p className="inspector__desc">{t.description}</p>
      <dl className="kv inspector__kv">
        <dt>노드 ID</dt>
        <dd className="mono">{node.id}</dd>
        <dt>입력 → 출력</dt>
        <dd>
          {t.inputs.length ? t.inputs.join(", ") : "없음"} → {t.output}
        </dd>
        <dt>개념</dt>
        <dd><HelpButton term={`node.${node.type}`} label={t.label} /></dd>
      </dl>
      {swaps.length > 1 && (
        <SelectField
          id={`swap-${node.id}`}
          label="노드 바꾸기"
          value={node.type}
          onChange={(e) => onSwap(e.target.value)}
          options={swaps.map((x) => ({ value: x.type, label: x.label }))}
          hint="같은 자리에 들어갈 수 있는 노드만 보여요. 바꾸면 파라미터는 기본값으로 시작해요."
        />
      )}
      {Object.keys(props).length === 0 && <p className="muted">설정할 파라미터가 없어요.</p>}
      {Object.keys(props).length > 0 && <h3 className="inspector__section-title">파라미터</h3>}
      {Object.entries(props).map(([key, p]) => (
        <div className="learning-param" key={`${node.id}-${key}`}>
          <ParamField id={`p-${node.id}-${key}`} name={key} prop={p} value={node.params[key] ?? p.default} onChange={(v) => onChange({ ...node.params, [key]: v })} />
          <HelpButton term={`param.${node.type}.${key}`} label={p.title ?? key} parameter={comparisonEtag !== undefined && ["number", "integer"].includes(p.type ?? "") && !node.type.startsWith("answer.") ? { node_id: node.id, parameter: key, etag: comparisonEtag } : undefined} />
        </div>
      ))}
      {mine.map((i) => (
        <Notice key={`${i.code}-${i.param ?? ""}`} tone="err">
          {i.message}
        </Notice>
      ))}
    </Card>
  );
}

function ParamField({ id, name, prop, value, onChange }: { id: string; name: string; prop: JsonSchemaProp; value: unknown; onChange: (v: unknown) => void }) {
  const label = prop.title ?? name;
  const options = enumOf(prop);
  if (options) {
    return <SelectField id={id} label={label} hint={prop.description} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} options={options.map((o) => ({ value: o, label: o }))} />;
  }
  if (prop.type === "integer" || prop.type === "number") {
    const min = prop.minimum;
    const max = prop.maximum;
    const step = prop.type === "integer" ? 1 : 0.05;
    const numeric = typeof value === "number" ? value : Number(value);
    const hasRange = min !== undefined && max !== undefined && max > min;
    const clamped = hasRange && Number.isFinite(numeric) ? Math.min(Math.max(numeric, min), max) : min ?? 0;
    const pct = hasRange && Number.isFinite(numeric) ? Math.round(((clamped! - min!) / (max! - min!)) * 100) : 0;
    const range = [min !== undefined ? `${min}` : "", max !== undefined ? `${max}` : ""].filter(Boolean).join("–");
    return (
      <div className="field param-field">
        <div className="param-field__head">
          <label className="field__label" htmlFor={id}>
            {label}
          </label>
          {range && (
            <span className="param-field__bounds mono" aria-hidden="true">
              {range}
            </span>
          )}
        </div>
        <div className={hasRange ? "param-slider" : "param-slider param-slider--plain"}>
          {hasRange && (
            <input
              type="range"
              className="param-slider__range"
              min={min}
              max={max}
              step={step}
              value={clamped}
              aria-label={`${label} 슬라이더`}
              onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))}
              style={{ "--fill": `${pct}%` } as CSSProperties}
            />
          )}
          <input
            id={id}
            className="input param-slider__num mono"
            type="number"
            step={step}
            min={min}
            max={max}
            value={value === undefined || value === null ? "" : String(value)}
            onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))}
            aria-describedby={`${id}-hint`}
          />
        </div>
        <p id={`${id}-hint`} className="field__hint">
          {[prop.description, min !== undefined || max !== undefined ? `최소 ${min ?? "—"} · 최대 ${max ?? "—"}` : ""].filter(Boolean).join(" · ")}
        </p>
      </div>
    );
  }
  if (prop.type === "string") {
    return (
      <div className="field">
        <label className="field__label" htmlFor={id}>
          {label}
        </label>
        <input id={id} className="input" value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} />
        {prop.description && <p className="field__hint">{prop.description}</p>}
      </div>
    );
  }
  return <JsonField id={id} label={label} hint={prop.description} value={value} onChange={onChange} />;
}

function JsonField({ id, label, hint, value, onChange }: { id: string; label: string; hint?: string; value: unknown; onChange: (v: unknown) => void }) {
  const [text, setText] = useState(() => JSON.stringify(value ?? {}, null, 1));
  const [err, setErr] = useState<string | null>(null);
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label} (JSON)
      </label>
      <textarea
        id={id}
        className="input mono"
        rows={4}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          try {
            onChange(JSON.parse(e.target.value || "{}"));
            setErr(null);
          } catch {
            setErr("JSON 형식이 올바르지 않아요");
          }
        }}
      />
      {hint && <p className="field__hint">{hint}</p>}
      {err && (
        <p className="field__error" role="alert">
          {err}
        </p>
      )}
    </div>
  );
}
