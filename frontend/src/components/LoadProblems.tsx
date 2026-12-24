// 화면의 일부 자료를 불러오지 못했을 때 빈 목록처럼 보이지 않게 알리고 그 자료만 다시 부른다.
import { errorMessage } from "../api/client";
import { tx, useLang } from "../i18n/tx";
import { Button, Notice } from "./ui";

interface Loadable { isError: boolean; error: unknown; refetch: () => unknown }

export function LoadProblems({ queries }: { queries: Loadable[] }) {
  useLang();
  const failed = queries.filter((q) => q.isError);
  if (!failed.length) return null;
  const reasons = [...new Set(failed.map((q) => errorMessage(q.error)))];
  return (
    <Notice tone="err">
      {tx("이 화면의 일부를 불러오지 못했어요. 비어 보이는 곳이 실제로 빈 것이 아닐 수 있어요.")} {reasons.join(" ")}{" "}
      <Button size="sm" onClick={() => failed.forEach((q) => void q.refetch())}>{tx("다시 불러오기")}</Button>
    </Notice>
  );
}
