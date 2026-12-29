import { afterEach, expect, test } from "vitest";
import { formatDateTime, formatNumber } from "./format";
import { translate } from "./messages";
import { agree } from "./plural";
import { setTxLang, sx, tx } from "./tx";

afterEach(() => setTxLang("ko"));

test("영어는 하나일 때 단수로 쓰고, 한국어 문장은 건드리지 않는다", () => {
  expect(agree("{0} questions", ["1"])).toBe("{0} question");
  expect(agree("{0} questions", ["2"])).toBe("{0} questions");
  expect(agree("{0} questions", ["0"])).toBe("{0} questions");
  expect(agree("{0} questions", ["1,000"])).toBe("{0} questions");
  expect(agree("{0} unreviewed questions were added", [1])).toBe("{0} unreviewed question was added");
  expect(agree("{0} matches, {1} files", [1, 3])).toBe("{0} match, {1} files");
  expect(agree("{count} days left", { count: 1 })).toBe("{count} day left");
});

test("앞 숫자가 세는 말이 아니면 그대로 둔다", () => {
  expect(agree("Page {0} of the files", [1])).toBe("Page {0} of the files");
  expect(agree("{0}/{1} questions", [1, 1])).toBe("{0}/{1} questions");
  expect(agree("v{0} questions", [1])).toBe("v{0} questions");
  expect(agree("{0} is less", [1])).toBe("{0} is less");
});

test("tx·t·sx가 모두 같은 단복수 규칙을 쓴다", () => {
  expect(sx("12문항")).toBe("12문항");
  setTxLang("en");
  expect(tx("{0}문항", 1)).toBe("1 question");
  expect(tx("{0}문항", 3)).toBe("3 questions");
  expect(sx("영역 1개에서는 읽은 내용이 없어 원래 글을 남겼어요.")).toBe("Nothing was read in 1 area, so the original text was kept.");
  const c = { ko: { a: "{n}개 파일" }, en: { a: "{n} files" } };
  expect(translate("en", "a", { n: 1 }, c)).toBe("1 file");
  expect(translate("ko", "a", { n: 1 }, c)).toBe("1개 파일");
});

test("숫자와 날짜는 브라우저 지역이 아니라 화면 언어를 따르고, 값이 없으면 —다", () => {
  expect(formatNumber(1234.5)).toBe("1,234.5");
  expect(formatNumber(0)).toBe("0");
  expect(formatNumber(null)).toBe("—");
  const at = "2026-12-28T05:00:00Z";
  expect(formatDateTime(at)).toBe(new Date(at).toLocaleString("ko-KR", { dateStyle: "short", timeStyle: "short" }));
  setTxLang("en");
  expect(formatDateTime(at)).toBe(new Date(at).toLocaleString("en-US", { dateStyle: "short", timeStyle: "short" }));
  expect(formatDateTime(null)).toBe("—");
});
