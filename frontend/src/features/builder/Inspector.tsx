// P05 노드 인스펙터: 백엔드 JSON Schema로 폼을 만든다(UI와 엔진이 같은 파라미터 정의를 쓴다).
import { useState, type CSSProperties } from "react";
import { Icon, iconForNodeType } from "../../app/icons";
import { HelpButton } from "../learning/Learning";
import { Badge, Card, Notice, SelectField } from "../../components/ui";
import { useI18n } from "../../i18n";
import { enumOf, type Issue, type JsonSchemaProp, type NodeTypeInfo, type SpecNode } from "./types";

export function Inspector({ node, types, issues, onChange, onSwap, comparisonEtag }: {
  node: SpecNode;
  types: NodeTypeInfo[];
  issues: Issue[];
  onChange: (params: Record<string, unknown>) => void;
  onSwap: (type: string) => void;
  comparisonEtag?: number;
}) {
  const { t, tOr } = useI18n();
  const info = types.find((x) => x.type === node.type);
  if (!info) return <Notice tone="err">{t("builder.inspector.unknownType", { type: node.type })}</Notice>;
  const label = tOr(`node.${info.type}.label`, info.label);
  const description = tOr(`node.${info.type}.desc`, info.description);
  const props = info.params_schema.properties ?? {};
  // 같은 레인·같은 입출력 포트의 노드로만 바꿀 수 있다(가이드 모드 슬롯 교체)
  const swaps = types.filter((x) => x.lane === info.lane && x.output === info.output && x.inputs.join() === info.inputs.join());
  const mine = issues.filter((i) => i.node === node.id);

  return (
    <Card
      title={
        <span className="inspector__node-title">
          <span className="inspector__node-icon">
            <Icon name={iconForNodeType(node.type)} size={16} />
          </span>
          <span>{label}</span>
        </span>
      }
      actions={
        <>
          <Badge tone="ok">ACTIVE</Badge>
          <Badge tone={info.lane === "offline" ? "neutral" : "progress"}>{info.lane === "offline" ? t("builder.inspector.laneOffline") : t("builder.inspector.laneOnline")}</Badge>
        </>
      }
    >
      <p className="inspector__desc">{description}</p>
      <dl className="kv inspector__kv">
        <dt>{t("builder.inspector.nodeId")}</dt>
        <dd className="mono">{node.id}</dd>
        <dt>{t("builder.inspector.io")}</dt>
        <dd>
          {info.inputs.length ? info.inputs.join(", ") : t("builder.inspector.none")} → {info.output}
        </dd>
        <dt>{t("builder.inspector.concept")}</dt>
        <dd><HelpButton term={`node.${node.type}`} label={label} /></dd>
      </dl>
      {swaps.length > 1 && (
        <SelectField
          id={`swap-${node.id}`}
          label={t("builder.inspector.swap")}
          value={node.type}
          onChange={(e) => onSwap(e.target.value)}
          options={swaps.map((x) => ({ value: x.type, label: tOr(`node.${x.type}.label`, x.label) }))}
          hint={t("builder.inspector.swapHint")}
        />
      )}
      {Object.keys(props).length === 0 && <p className="muted">{t("builder.inspector.noParams")}</p>}
      {Object.keys(props).length > 0 && <h3 className="inspector__section-title">{t("builder.inspector.params")}</h3>}
      {Object.entries(props).map(([key, p]) => (
        <div className="learning-param" key={`${node.id}-${key}`}>
          <ParamField id={`p-${node.id}-${key}`} nodeType={node.type} name={key} prop={p} value={node.params[key] ?? p.default} onChange={(v) => onChange({ ...node.params, [key]: v })} />
          <HelpButton term={`param.${node.type}.${key}`} label={tOr(`param.${node.type}.${key}.title`, p.title ?? key)} parameter={comparisonEtag !== undefined && ["number", "integer"].includes(p.type ?? "") && !node.type.startsWith("answer.") ? { node_id: node.id, parameter: key, etag: comparisonEtag } : undefined} />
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

function ParamField({ id, nodeType, name, prop, value, onChange }: { id: string; nodeType: string; name: string; prop: JsonSchemaProp; value: unknown; onChange: (v: unknown) => void }) {
  const { t, tOr } = useI18n();
  const label = tOr(`param.${nodeType}.${name}.title`, prop.title ?? name);
  const description = prop.description ? tOr(`param.${nodeType}.${name}.desc`, prop.description) : undefined;
  const options = enumOf(prop);
  if (options) {
    return <SelectField id={id} label={label} hint={description} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} options={options.map((o) => ({ value: o, label: o }))} />;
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
              aria-label={t("builder.inspector.slider", { label })}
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
          {[description, min !== undefined ? t("builder.inspector.min", { value: min }) : "", max !== undefined ? t("builder.inspector.max", { value: max }) : ""].filter(Boolean).join(" · ")}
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
        {description && <p className="field__hint">{description}</p>}
      </div>
    );
  }
  return <JsonField id={id} label={label} hint={description} value={value} onChange={onChange} />;
}

function JsonField({ id, label, hint, value, onChange }: { id: string; label: string; hint?: string; value: unknown; onChange: (v: unknown) => void }) {
  const { t } = useI18n();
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
            setErr(t("builder.inspector.invalidJson"));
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
