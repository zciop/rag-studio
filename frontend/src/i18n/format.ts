// 숫자와 날짜 표기. 브라우저 지역이 아니라 화면 언어를 따른다. 값이 없으면 —이고 0은 0이다.
import { localeTag } from "./tx";

export function formatNumber(value: number | null | undefined, options?: Intl.NumberFormatOptions): string {
  return value === null || value === undefined ? "—" : new Intl.NumberFormat(localeTag(), options).format(value);
}

export function formatDateTime(iso: string | null | undefined, options: Intl.DateTimeFormatOptions = { dateStyle: "short", timeStyle: "short" }): string {
  return iso ? new Intl.DateTimeFormat(localeTag(), options).format(new Date(iso)) : "—";
}
