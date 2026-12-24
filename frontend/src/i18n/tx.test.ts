import { afterEach, expect, test } from "vitest";
import { EN } from "./en";
import { MESSAGES } from "./errors-en";
import { ERRORS, SERVER } from "./server-en";
import { errorText, setTxLang, sx, sxKeep, templateText, tx } from "./tx";

const sources = import.meta.glob("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const code = Object.entries(sources).filter(([path]) => !path.includes(".test.") && !path.includes("/test/"));
const places = (text: string) => [...new Set(text.match(/\{\d+\}/g) ?? [])].sort().join();

afterEach(() => setTxLang("ko"));

test("화면의 모든 tx 문구에 영어가 있고 값 자리도 같다", () => {
  const keys = new Set<string>();
  for (const [, text] of code)
    for (const found of text.matchAll(/\btx\(("(?:[^"\\]|\\.)*")/g)) keys.add(JSON.parse(found[1]!) as string);
  expect(keys.size).toBeGreaterThan(1500);
  expect([...keys].filter((key) => /[가-힣]/.test(key) && EN[key] === undefined)).toEqual([]);
  expect([...keys].filter((key) => EN[key] !== undefined && places(key) !== places(EN[key]!))).toEqual([]);
});

test("쓰지 않는 영어 문구를 남기지 않는다", () => {
  const all = code.filter(([path]) => !/i18n\/en\.ts$/.test(path)).map(([, text]) => text).join("\n");
  expect(Object.keys(EN).filter((key) => !all.includes(JSON.stringify(key)))).toEqual([]);
});

test("번역 함수 밖에 한국어 문구를 바로 적지 않는다", () => {
  const outside: string[] = [];
  for (const [path, text] of code) {
    if (path.startsWith("./")) continue; // i18n 폴더의 카탈로그
    const plain = text
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1")
      .replace(/\b(?:tx|t|tOr)\((?:"(?:[^"\\]|\\.)*"(?:,\s*)?)+/g, "");
    for (const line of plain.split("\n")) if (/[가-힣]/.test(line)) outside.push(`${path}: ${line.trim().slice(0, 120)}`);
  }
  expect(outside.filter((line) => !/questionPlan\.ts|main\.tsx|client\.ts: const NETWORK_MESSAGE/.test(line))).toEqual([]);
});

test("값 자리와 빈 값을 화면에 직접 쓸 때와 같게 넣는다", () => {
  expect(tx("{0}개 중 {1}", 3, null)).toBe("3개 중 ");
  setTxLang("en");
  expect(tx("취소")).toBe("Cancel");
  expect(tx("표에 없는 말")).toBe("표에 없는 말");
});

test("서버 설명은 가장 자세한 꼴로 맞추고, 사용자가 쓴 글은 그대로 둔다", () => {
  expect(sx("완료")).toBe("완료");
  setTxLang("en");
  expect(sx("자료 3개가 있어요 — 색인·평가의 기준이 될 스냅샷을 만드세요")).toBe(
    "You have 3 sources. Create the snapshot used for indexing and evaluation.");
  expect(sx("읽음 2 · 처리 중 0 · 확인 필요 1")).toBe("read 2 · processing 0 · needs attention 1");
  expect(sx("우리 회사 규정 안내")).toBe("우리 회사 규정 안내");
  expect(sx("파일을 못 읽음 · 완료")).toBe("파일을 못 읽음 · done"); // 아는 조각만 바꾼다
  expect(sx("Run B(`e2`) 우세 — 정확도: B 우세 (1/8), 동률 7")).toBe("Run B (`e2`) better — Accuracy: B better (1/8), tie 7");
  expect(sx("| 정확도 | F1 | 동률 |\n| 속도 | p95 | A |")).toBe("| Accuracy | F1 | Tie |\n| Speed | p95 | A |");
  expect(Object.values(SERVER).filter((text) => /[가-힣]/.test(text))).toEqual([]);
});

test("사용자가 쓴 이름은 표에 비슷한 말이 있어도 바꾸지 않는다", () => {
  setTxLang("en");
  for (const name of ["무지개", "서울 병원", "신입 문항", "인사팀, 검색", "1팀, 2개"]) expect(sx(name)).toBe(name);
  expect(sx("1,200원")).toBe("₩1,200");
  expect(sx("12개")).toBe("12");
  expect(sx("가장 많은 실패 원인은 '검색 누락'(3건)예요.")).toBe('The most common failure is "Missed by search" (3).');
  expect(sx("같은 내용의 파일이 이미 있어요 — ‘균형’")).toBe('A file with the same content already exists: "균형"');
  expect(sx("앱 한도를 프로젝트 한도보다 낮출 수 없어요 — 먼저 줄일 프로젝트: 균형")).toBe(
    "The app limit cannot be lower than a project limit. Lower these projects first: 균형");
  expect(sx("Tavily 요청 한도예요. 30초 뒤 다시 하세요")).toBe("The Tavily request limit was reached. Try again in 30 seconds.");
  expect(templateText({ source: "기본 제공" }, "균형")).toBe("Balanced");
  expect(templateText({ source: "직접 저장" }, "균형")).toBe("균형");
  const markdown = "- **Run A**: 균형 · 3문항\n| 정확도 | F1 | 균형 | 동률 |";
  expect(sxKeep(markdown, ["균형", null])).toBe("- **Run A**: 균형 · 3 questions\n| Accuracy | F1 | 균형 | Tie |");
  // 비교 카드 Markdown 전체: 첫 줄의 값 자리가 다음 줄을 삼키지 않는다
  const card = ["### A/B 평가 비교 카드 — 균형 vs ev_2", "", "- **Run A**: 균형 · 3문항", "", "- ⚠️ 평가 조건이 달라요: k 3 ≠ 1. 같은 조건의 평가끼리 비교하세요."];
  expect(sxKeep(card.join("\n"), ["균형"]).split("\n")).toEqual([
    "### A/B comparison card: 균형 vs ev_2", "", "- **Run A**: 균형 · 3 questions", "",
    "- ⚠️ The evaluation conditions differ: k 3 ≠ 1. Compare evaluations with the same conditions."]);
  expect(sx("평가 조건이 달라요: 평가셋 버전 1 ≠ 2 · k 5 ≠ 10. 같은 조건의 평가끼리 비교하세요.")).toBe(
    "The evaluation conditions differ: dataset version 1 ≠ 2 · k 5 ≠ 10. Compare evaluations with the same conditions.");
});

test("오류는 글에 맞는 영어를 먼저 고르고, 없으면 코드의 영어, 그것도 없으면 서버 글을 보여 준다", () => {
  const error = { code: "DATASET_FROZEN", message: "v1은 잠긴 버전이라 고칠 수 없어요 — 편집용 다음 버전에서 고치세요" };
  expect(errorText(error)).toBe(error.message);
  setTxLang("en");
  expect(errorText(error)).toBe("v1 is locked and cannot be edited. Edit the next version instead.");
  // 같은 코드라도 뜻이 다르면 글도 다르다.
  expect(errorText({ code: "EXTERNAL_KEY", message: "환경 변수 MY_KEY에 키가 없어요" })).toBe("The environment variable MY_KEY has no key.");
  expect(errorText({ code: "EXTERNAL_KEY", message: "연결 키 환경 변수가 설정되지 않았어요" })).toBe("The environment variable for the connection key is not set.");
  expect(errorText({ code: "NOT_FOUND", message: "평가셋를 찾을 수 없어요" })).toBe("The dataset could not be found.");
  expect(errorText({ code: "DATASET_FROZEN", message: "새로 쓴 글이에요" })).toBe(ERRORS.DATASET_FROZEN);
  expect(errorText({ code: "NEW_CODE", message: "새 오류" })).toBe("새 오류");
  expect(Object.values(MESSAGES).filter((text) => /[가-힣]/.test(text))).toEqual([]);
});
