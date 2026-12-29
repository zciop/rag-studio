// 영어 단복수. 영어 표의 문장은 복수형으로 적고, 바로 앞 숫자가 하나일 때만 여기서 단수로 고친다.
// 문장 틀만 고치므로 사용자가 쓴 글과 서버가 넣은 값은 바뀌지 않는다. 한국어 문장에는 쓰지 않는다.
const RULES = new Intl.PluralRules("en");

const NOUNS: Readonly<Record<string, string>> = {
  matches: "match", indexes: "index", dependencies: "dependency", mismatches: "mismatch",
  ...Object.fromEntries(
    ("question case chunk cell candidate row source page failure answer run character formula piece file node area relation document second minute hour day " +
      "record evaluation token snapshot time value passage error range response step call quote pair detail draft version folder metric block column group " +
      "difference model result warning number picture item table secret sentence search rank location citation job project comparison change image experiment")
      .split(" ").map((one) => [`${one}s`, one])),
};
const VERBS: Readonly<Record<string, string>> = { are: "is", were: "was", have: "has", need: "needs", match: "matches", use: "uses" };
// 숫자와 명사 사이에 올 수 있는 꾸밈말. 이 말들이 끼면 숫자가 그 명사를 세는 것이 아니다.
const BREAK = "(?:of|in|is|was|are|were|the|and|or|to|from|on|at|by|with|has|have)\\b";
const COUNTED = new RegExp(`(?<![\\w/])(\\{(\\w+)!?\\}(?: (?!${BREAK})[a-z-]+){0,2}?) (${Object.keys(NOUNS).join("|")})\\b(?! the\\b)(?: (${Object.keys(VERBS).join("|")})\\b)?`, "g");

function isOne(value: unknown): boolean {
  if (typeof value !== "number" && !(typeof value === "string" && /^\d+$/.test(value))) return false;
  return RULES.select(Number(value)) === "one";
}

/** 영어 문장 틀에서 값이 1인 자리 뒤의 명사와 동사를 단수로 바꾼다. 값은 넣지 않는다. */
export function agree(template: string, values: Readonly<Record<string, unknown>> | readonly unknown[]): string {
  const at = values as Readonly<Record<string, unknown>>;
  return template.replace(COUNTED, (all, head: string, key: string, noun: string, verb: string | undefined) =>
    isOne(at[key]) ? `${head} ${NOUNS[noun]}${verb ? ` ${VERBS[verb]}` : ""}` : all);
}
