
import { tx } from "../../i18n/tx";

type Operation = "count" | "sum" | "avg" | "min" | "max";
type Filter = { column: string; op: string; value: string };
type Plan = { operation: Operation; column: string | null; group_by: string | null; filters: Filter[] };

const OPS: Record<string, Operation> = { "개수":"count", "합계":"sum", "평균":"avg", "최솟값":"min", "최댓값":"max" };
const CMP: Record<string, string> = { "=":"eq", "!=":"ne", ">":"gt", ">=":"gte", "<":"lt", "<=":"lte" };

// Fully anchored grammar. Unknown words or conditions are rejected rather than ignored.
export function parseTableQuestion(question: string, columns: string[]): Plan {
  if (question.length > 500) throw new Error(tx("질문은 500자까지 지원해요."));
  const match = question.trim().match(/^(?:"([^"]+)"\s*별\s*)?(?:"([^"]+)"\s*)?(개수|합계|평균|최솟값|최댓값)(?:\s*,\s*조건\s*"([^"]+)"\s*(>=|<=|!=|=|>|<)\s*"([^"]*)")?$/u);
  if (!match) throw new Error(tx("지원 형식을 확인하세요. 예: \"지역\"별 \"매출\" 합계, 조건 \"연도\" = \"2026\""));
  const [,group,column,op,filterColumn,comparison,value] = match;
  if ([group,column,filterColumn].some(c=>c!==undefined&&!columns.includes(c))) throw new Error(tx("표에 없는 열 이름이에요."));
  const operation=OPS[op];
  if (operation!=="count"&&!column) throw new Error(tx("계산할 수치 열 이름을 지정하세요."));
  if (operation==="count"&&column) throw new Error(tx("개수는 행 개수예요. 계산 열 이름 없이 입력하세요."));
  if (comparison&&["gt","gte","lt","lte"].includes(CMP[comparison])&&!value.trim()) throw new Error(tx("수치 비교값을 지정하세요."));
  return {operation,column:column??null,group_by:group??null,filters:filterColumn?[{column:filterColumn,op:CMP[comparison],value}]:[]};
}
