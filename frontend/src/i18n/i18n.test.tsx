import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { I18nProvider, LANG_STORAGE_KEY, resolveLanguage, useI18n } from "./index";
import { LanguageSwitcher } from "./LanguageSwitcher";
import { en, ko, translate, type Catalog, type Lang } from "./messages";

let mountSeq = 0;

function setBrowserLanguage(value: string) {
  Object.defineProperty(window.navigator, "language", { value, configurable: true });
}

function Probe() {
  const { lang, t, tOr } = useI18n();
  // 전환 때 다시 마운트되지 않는다는 것을 확인하려고 마운트마다 번호를 하나씩 받는다.
  const [mountId] = useState(() => {
    mountSeq += 1;
    return mountSeq;
  });
  return (
    <div>
      <p data-testid="lang">{lang}</p>
      <p data-testid="mounts">{mountId}</p>
      <p data-testid="cta">{t("walkthrough.cta")}</p>
      <p data-testid="mcp">{t("export.mcpSectionTitle")}</p>
      <p data-testid="count">{t("home.archivedSummary", { count: 3 })}</p>
      <p data-testid="missing">{t("no.such.key")}</p>
      <p data-testid="node-label">{tOr("node.retrieve.bm25.label", "백엔드 라벨")}</p>
      <p data-testid="builder-draft">{t("builder.action.saveDraft")}</p>
      <p data-testid="playground-run">{t("playground.run")}</p>
      <p data-testid="owner-submit">{t("owner.submit")}</p>
    </div>
  );
}

beforeEach(() => {
  mountSeq = 0;
  window.localStorage.clear();
  setBrowserLanguage("ko-KR");
  document.documentElement.lang = "ko";
});

afterEach(() => {
  window.localStorage.clear();
  setBrowserLanguage("ko-KR");
});

describe("resolveLanguage: 저장값 → 브라우저 언어 → 영어 기본", () => {
  it("저장된 선택이 브라우저 언어보다 우선한다", () => {
    expect(resolveLanguage("en", "ko-KR")).toBe("en");
    expect(resolveLanguage("ko", "en-US")).toBe("ko");
  });

  it("저장값이 없으면 브라우저 언어가 한국어일 때만 ko다", () => {
    expect(resolveLanguage(null, "ko-KR")).toBe("ko");
    expect(resolveLanguage(null, "KO")).toBe("ko");
    expect(resolveLanguage(null, "ko")).toBe("ko");
  });

  it("한국어가 아닌 브라우저 언어나 알 수 없는 값은 영어로 시작한다", () => {
    expect(resolveLanguage(null, "en-US")).toBe("en");
    expect(resolveLanguage(null, "ja-JP")).toBe("en");
    expect(resolveLanguage(null, undefined)).toBe("en");
    expect(resolveLanguage("fr", "en-US")).toBe("en");
  });
});

describe("translate: 번역과 폴백", () => {
  it("현재 언어의 문구를 돌려주고 {name} 자리를 채운다", () => {
    expect(translate("ko", "walkthrough.cta")).toBe("샘플로 1분 체험 시작");
    expect(translate("en", "walkthrough.cta")).toBe("Start the 1-minute tour");
    expect(translate("en", "home.archivedSummary", { count: 3 })).toBe("Archived projects (3)");
    expect(translate("ko", "home.archivedSummary", { count: 3 })).toBe("보관된 프로젝트 3개");
  });

  it("영어 문구가 비어 있으면 한국어로 폴백한다", () => {
    const partial: Record<Lang, Catalog> = {
      ko: { "only.ko": "한국어에만 있는 문구", "both": "둘 다 {n}" },
      en: { "both": "Both {n}" },
    };
    expect(translate("en", "both", { n: 2 }, partial)).toBe("Both 2");
    expect(translate("en", "only.ko", undefined, partial)).toBe("한국어에만 있는 문구");
  });

  it("어느 카탈로그에도 없는 키는 키 이름을 그대로 돌려준다", () => {
    expect(translate("en", "unknown.key")).toBe("unknown.key");
    expect(translate("ko", "unknown.key")).toBe("unknown.key");
  });

  it("영어 카탈로그가 한국어 키를 모두 채웠다", () => {
    const missing = Object.keys(ko).filter((key) => !en[key as keyof typeof en]?.trim());
    expect(missing).toEqual([]);
  });
});

describe("I18nProvider: 즉시 전환·저장·문서 언어", () => {
  it("KO/EN을 누르면 새로고침 없이 문구가 바뀌고 localStorage와 html lang에 저장된다", async () => {
    render(
      <I18nProvider initialLang="ko">
        <Probe />
        <LanguageSwitcher />
      </I18nProvider>,
    );
    expect(screen.getByTestId("lang")).toHaveTextContent("ko");
    expect(screen.getByTestId("cta")).toHaveTextContent("샘플로 1분 체험 시작");
    expect(screen.getByTestId("mcp")).toHaveTextContent("MCP 서버 내보내기");
    expect(screen.getByTestId("count")).toHaveTextContent("보관된 프로젝트 3개");
    expect(screen.getByTestId("missing")).toHaveTextContent("no.such.key");
    expect(screen.getByTestId("node-label")).toHaveTextContent("백엔드 라벨");
    expect(screen.getByTestId("builder-draft")).toHaveTextContent("초안 저장");
    expect(screen.getByTestId("playground-run")).toHaveTextContent("실행");
    expect(screen.getByTestId("owner-submit")).toHaveTextContent("소유자 확인");

    await userEvent.click(screen.getByRole("radio", { name: "EN" }));

    expect(screen.getByTestId("lang")).toHaveTextContent("en");
    expect(screen.getByTestId("cta")).toHaveTextContent("Start the 1-minute tour");
    expect(screen.getByTestId("mcp")).toHaveTextContent("MCP server export");
    expect(screen.getByTestId("count")).toHaveTextContent("Archived projects (3)");
    expect(screen.getByTestId("node-label")).toHaveTextContent("BM25 retrieval");
    expect(screen.getByTestId("builder-draft")).toHaveTextContent("Save draft");
    expect(screen.getByTestId("playground-run")).toHaveTextContent("Run");
    expect(screen.getByTestId("owner-submit")).toHaveTextContent("Verify owner");
    expect(screen.getByTestId("mounts")).toHaveTextContent("1");
    expect(window.localStorage.getItem(LANG_STORAGE_KEY)).toBe("en");
    await waitFor(() => expect(document.documentElement.lang).toBe("en"));

    await userEvent.click(screen.getByRole("radio", { name: "KO" }));

    expect(screen.getByTestId("lang")).toHaveTextContent("ko");
    expect(screen.getByTestId("cta")).toHaveTextContent("샘플로 1분 체험 시작");
    expect(screen.getByTestId("mounts")).toHaveTextContent("1");
    expect(window.localStorage.getItem(LANG_STORAGE_KEY)).toBe("ko");
    await waitFor(() => expect(document.documentElement.lang).toBe("ko"));
  });

  it("저장된 언어가 없으면 브라우저 언어를 따르고, 비한국어 브라우저는 영어로 시작한다", async () => {
    setBrowserLanguage("en-US");
    render(
      <I18nProvider>
        <Probe />
      </I18nProvider>,
    );
    expect(screen.getByTestId("lang")).toHaveTextContent("en");
    expect(screen.getByTestId("cta")).toHaveTextContent("Start the 1-minute tour");
    await waitFor(() => expect(document.documentElement.lang).toBe("en"));
  });

  it("저장된 선택은 브라우저 언어보다 우선해 복원된다", async () => {
    window.localStorage.setItem(LANG_STORAGE_KEY, "en");
    setBrowserLanguage("ko-KR");
    render(
      <I18nProvider>
        <Probe />
      </I18nProvider>,
    );
    expect(screen.getByTestId("lang")).toHaveTextContent("en");
    expect(screen.getByTestId("mcp")).toHaveTextContent("MCP server export");
  });
});
