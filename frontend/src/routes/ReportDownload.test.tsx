import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setTxLang, sx } from "../i18n/tx";
import lines from "../test/report-lines.json";
import { ReportDownload, reportText } from "./EvalReportPage";

// application/evaluations.py의 report_md가 쓰는 줄 모양이다.
const REPORT = [
  "# 평가 리포트 ev_1", "", "- 대상 버전: plv_1 · 구성 해시 abc", "- 평가셋: ds_1 v1 · split 전체", "- 스냅샷: snp_1 · k=5 · 지표 정의 v1",
  "- 실행: 3 / 3문항", "- 검색 지표 단위: 문서(원문 위치는 받지 않음)", "## 해석", "## 지표 (미측정 —, 미지원 N/A, 실패 0점)",
  "| 지표 | 값 | 평가 | 정상 | 실패(0점) | N/A | 제외 |", "| recall | 0.500 | 2 | 2 | 0 | 0 | 1 |", "## 실패 원인", "- 검색 누락: 1건(확정 0)", "- 없음",
  "## 질문 유형별 Recall", "- fact: 0.500 (n=2)",
].join("\n");

afterEach(() => { vi.unstubAllGlobals(); setTxLang("ko"); });

describe("평가 보고서", () => {
  it("영어 화면에서 받은 파일에는 한글이 남지 않는다", async () => {
    setTxLang("en");
    expect(sx(REPORT).split("\n").filter((line) => /[가-힣]/.test(line))).toEqual([]);
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(REPORT))));
    const saved: Blob[] = [];
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: (b: Blob) => { saved.push(b); return "blob:x"; }, revokeObjectURL: () => undefined }));
    render(<QueryClientProvider client={new QueryClient()}><ReportDownload href="/report.md" name="r.md" /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => expect(saved).toHaveLength(1));
  });

  // 목록은 서버 코드에서 만들고 tests/backend/unit/test_eval_result.py가 최신인지 확인한다.
  it("서버가 보고서에 쓸 수 있는 모든 문장이 영어로 바뀐다", () => {
    setTxLang("en");
    expect(lines.length).toBeGreaterThan(50);
    expect(reportText(lines.map((line) => line.startsWith("- ") ? line : `- ${line}`).join("\n")).split("\n").filter((line) => /[가-힣]/.test(line))).toEqual([]);
    expect(lines.filter((line) => !line.startsWith("- ")).map((line) => sx(line)).filter((line) => /[가-힣]/.test(line))).toEqual([]);
  });

  it("비교 경고와 버전 메모도 영어로 바뀐다", () => {
    setTxLang("en");
    for (const text of [
      "조건이 달라 순위 비교가 의미 없어요 — 답만 비교하세요", "시간 조건 해석 불가 — 후보 제외", "실패 원인 수정: 검색 누락 → top_k 상향",
      "실패 원인 수정: 근거 부족·함정 → Reader Gate 활성화", "실패 원인 수정: 문턱 과민 → 문턱 완화", "실패 원인 수정: 표 깨짐 → VL 복구 대상 지정", "최종 test 평가는 다시 실행할 수 없어요",
    ]) expect(sx(text)).not.toMatch(/[가-힣]/);
  });
});
