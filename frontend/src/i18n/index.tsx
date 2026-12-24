// UI 언어 상태(ko/en). 선택은 localStorage에 저장하고, 없으면 브라우저 언어를 따르되
// 한국어가 아니면 영어로 시작한다(해외 사용자·심사자 접근성). 새로고침 없이 즉시 전환된다.
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { MESSAGES, translate, type Catalog, type Lang } from "./messages";
import { setTxLang } from "./tx";

export { LANGS, type Lang, type MessageKey } from "./messages";
export { translate } from "./messages";

export const LANG_STORAGE_KEY = "rag-studio.lang";

/** 저장된 선택이 있으면 그것을, 없으면 브라우저 언어가 한국어일 때만 ko, 그 밖에는 en을 돌려준다. */
export function resolveLanguage(stored: string | null | undefined, browserLanguage?: string | null): Lang {
  if (stored === "ko" || stored === "en") return stored;
  return browserLanguage?.toLowerCase().startsWith("ko") ? "ko" : "en";
}

export function readStoredLanguage(): string | null {
  try {
    return window.localStorage.getItem(LANG_STORAGE_KEY);
  } catch {
    return null;
  }
}

function detectLanguage(): Lang {
  const browser = typeof navigator !== "undefined" ? navigator.language : undefined;
  return resolveLanguage(readStoredLanguage(), browser);
}

export interface I18nValue {
  lang: Lang;
  setLang: (lang: Lang) => void;
  t: (key: string, params?: Record<string, string | number>) => string;
  /** 키가 현재 언어 카탈로그에 없으면 fallback(보통 백엔드가 내려 준 한국어)을 돌려준다. */
  tOr: (key: string, fallback: string, params?: Record<string, string | number>) => string;
}

const I18nContext = createContext<I18nValue | null>(null);

export function I18nProvider({
  children,
  initialLang,
  catalogs = MESSAGES,
}: {
  children: ReactNode;
  /** 테스트·스토리에서 초기 언어를 고정할 때만 쓴다. */
  initialLang?: Lang;
  catalogs?: Readonly<Record<Lang, Catalog>>;
}) {
  const [lang, setLangState] = useState<Lang>(() => {
    const first = initialLang ?? detectLanguage();
    setTxLang(first);
    return first;
  });

  useEffect(() => {
    document.documentElement.lang = lang;
  }, [lang]);

  const setLang = useCallback((next: Lang) => {
    setTxLang(next);
    setLangState(next);
    try {
      window.localStorage.setItem(LANG_STORAGE_KEY, next);
    } catch {
      // 저장소를 쓸 수 없으면 이번 세션에만 적용한다.
    }
  }, []);

  const value = useMemo<I18nValue>(
    () => ({
      lang,
      setLang,
      t: (key, params) => translate(lang, key, params, catalogs),
      tOr: (key, fallback, params) => {
        const text = translate(lang, key, params, catalogs);
        return text === key ? fallback : text;
      },
    }),
    [lang, setLang, catalogs],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nValue {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n은 I18nProvider 안에서만 쓸 수 있어요");
  return value;
}
