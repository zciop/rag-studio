import { ApiError, errorMessage } from "../../api/client";
import { transferEn, transferKo, type TransferKey } from "../../i18n/catalog.transfer";
import { txLang } from "../../i18n/tx";

/** 이 기능의 문구. 부르는 화면은 useLang()으로 언어 전환을 구독한다. */
export function tt(key: TransferKey, values: Record<string, string | number> = {}): string {
  const text: string = (txLang() === "en" ? transferEn : transferKo)[key];
  return text.replace(/\{(\w+)\}/g, (whole, name: string) => (name in values ? String(values[name]) : whole));
}

export function transferError(e: unknown): string {
  const key = e instanceof ApiError ? `error.${e.body.code}` : "";
  return key in transferKo ? tt(key as TransferKey) : errorMessage(e);
}
