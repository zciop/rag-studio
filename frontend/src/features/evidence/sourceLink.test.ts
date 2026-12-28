import { expect, test } from "vitest";
import { cellRange, sourceHref } from "./sourceLink";

const loc = { document_id: "d", revision_id: "r", page: 2, char_start: 3, char_end: 9 };

test("원문 링크에 실행과 칸을 함께 넘긴다", () => {
  expect(sourceHref("p", loc)).toBe("/projects/p/sources/d/review?rev=r&page=2&start=3&end=9");
  expect(sourceHref("p", loc, { run: "run_1", cell: "C3", crid: null })).toBe(
    "/projects/p/sources/d/review?rev=r&page=2&start=3&end=9&run=run_1&cell=C3");
});

test("칸은 하나로 정해질 때만 찾고, 위치는 코드 포인트로 센다", () => {
  const text = "📊 매출 | A3 (구분): 클라우드 | C3 (2025): 30 | C13 (2025): 40";
  const at = cellRange(text, "C3")!;
  expect(Array.from(text).slice(at.start, at.end).join("")).toBe("C3 (2025): 30");
  expect(cellRange(text, "D3")).toBeNull();
  expect(cellRange(`${text} | C3 (2025): 31`, "C3")).toBeNull();
});
