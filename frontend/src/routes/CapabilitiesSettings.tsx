// 앱 설정 > 기술·모델 목록: 실제 지원 여부·출처·라이선스·필요 자원. 모르는 값은 모른다고 적는다.
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, errorMessage, type Capabilities, type ModelFacts, type SupportLevel } from "../api/client";
import { Badge, Button, Card, Notice, Spinner, type Tone } from "../components/ui";
import { useI18n } from "../i18n";
import { sx } from "../i18n/tx";

const TONE: Record<SupportLevel, Tone> = { supported: "ok", optional: "neutral", experimental: "warn", unverified: "warn", unsupported: "neutral" };

function ScrollTable({ label, head, children }: { label: string; head: string[]; children: ReactNode }) {
  return (
    <div className="compare-table-wrap" role="region" aria-label={label} tabIndex={0}>
      <div className="table-scroll" tabIndex={0}><table className="table">
        <thead>
          <tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr>
        </thead>
        <tbody>{children}</tbody>
      </table></div>
    </div>
  );
}

function Source({ source }: { source: { title: string | null; url: string | null } }) {
  return source.url ? <a href={source.url} target="_blank" rel="noreferrer">{sx(source.title)}</a> : <>{sx(source.title) ?? "—"}</>;
}

export function CapabilitiesSettings() {
  const { t, lang } = useI18n();
  const q = useQuery({ queryKey: ["capabilities"], queryFn: () => api.get<Capabilities>("/capabilities") });
  if (q.isError) return <Notice tone="err">{errorMessage(q.error)} <Button size="sm" onClick={() => void q.refetch()}>{t("contract.retry")}</Button></Notice>;
  if (!q.data) return <Spinner />;
  const support = (s: SupportLevel) => <Badge tone={TONE[s]}>{t(`capabilities.${s}`)}</Badge>;
  const nodeName = (id: string, label: string) => {
    const key = `node.${id}.label`;
    return lang === "en" && t(key) !== key ? t(key) : label;
  };
  const state = (m: ModelFacts) => {
    if (m.state.configured !== undefined) return t(m.state.configured && m.state.enabled ? "capabilities.connected" : "capabilities.notConnected");
    return t(m.state.installed === null ? "capabilities.unknown" : m.state.installed ? "capabilities.installed" : "capabilities.notInstalled");
  };
  return (
    <>
      <Card title={t("capabilities.models")}>
        <p className="muted">{t("capabilities.sub", { date: q.data.checked_on })}</p>
        <ScrollTable label={t("capabilities.models")} head={[t("capabilities.name"), t("capabilities.support"), t("capabilities.state"), t("capabilities.license"), t("capabilities.source"), t("capabilities.limits")]}>
          {q.data.models.map((m) => (
            <tr key={m.id}>
              <td>{sx(m.name)}{m.paid && <> <Badge tone="warn">{t("capabilities.paid")}</Badge></>}</td>
              <td>{support(m.support)}</td>
              <td>{state(m)}{!!m.resources.download_mb && <div className="muted">{t("capabilities.download", { mb: m.resources.download_mb })}</div>}</td>
              <td>
                {!m.license ? t("capabilities.licenseUnknown") : m.license_source ? <a href={m.license_source} target="_blank" rel="noreferrer">{sx(m.license)}</a> : sx(m.license)}
                {m.commercial_use === false && <div><Badge tone="warn">{t("capabilities.nonCommercial")}</Badge></div>}
              </td>
              <td><Source source={m.source} /></td>
              <td>{m.limits[lang]}</td>
            </tr>
          ))}
        </ScrollTable>
      </Card>
      <Card title={t("capabilities.techniques")}>
        <ScrollTable label={t("capabilities.techniques")} head={[t("capabilities.name"), t("capabilities.support"), t("capabilities.resources"), t("capabilities.license"), t("capabilities.source"), t("capabilities.limits")]}>
          {q.data.techniques.map((x) => (
            <tr key={x.id}>
              <td>{nodeName(x.id, x.label)}</td>
              <td>{support(x.support)}</td>
              <td>{x.resources.map((r) => t(`capabilities.res.${r}`)).join(", ")}</td>
              <td>{sx(x.license) ?? t("capabilities.licenseUnknown")}</td>
              <td><Source source={x.source} />{x.fidelity !== "standard" && <div className="muted">{t(`capabilities.${x.fidelity}`)}</div>}</td>
              <td>{x.limits[lang]}</td>
            </tr>
          ))}
        </ScrollTable>
      </Card>
      <Card title={t("capabilities.notSupported")}>
        <ScrollTable label={t("capabilities.notSupported")} head={[t("capabilities.name"), t("capabilities.source"), t("capabilities.limits")]}>
          {q.data.not_supported.map((x) => (
            <tr key={x.id}>
              <td>{x.name}</td>
              <td><Source source={x.source} /></td>
              <td>{x.limits[lang]}</td>
            </tr>
          ))}
        </ScrollTable>
      </Card>
    </>
  );
}
