// 저장하지 않은 설정이 있을 때 화면을 떠나기 전에 한 번 묻는다. 창을 닫거나 새로 고칠 때는 브라우저가 묻는다.
import { useEffect } from "react";
import { useBlocker } from "react-router-dom";
import { tx, useLang } from "../i18n/tx";
import { Modal } from "./Modal";
import { Button } from "./ui";

/** 이미 확인을 받은 이동(보관·삭제 뒤 홈으로)은 state에 이 값을 넣어 다시 묻지 않는다. */
export const LEAVE = { leave: true } as const;

export function UnsavedGuard({ dirty }: { dirty: boolean }) {
  useLang();
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    dirty && currentLocation.pathname !== nextLocation.pathname && !(nextLocation.state as { leave?: boolean } | null)?.leave);
  useEffect(() => {
    if (!dirty) return;
    const ask = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [dirty]);
  const stay = () => blocker.state === "blocked" && blocker.reset();
  return (
    <Modal
      open={blocker.state === "blocked"}
      onOpenChange={(open) => { if (!open) stay(); }}
      title={tx("저장하지 않은 변경이 있어요")}
      footer={
        <>
          <Button onClick={stay}>{tx("계속 고치기")}</Button>
          <Button variant="danger" onClick={() => blocker.state === "blocked" && blocker.proceed()}>{tx("저장하지 않고 나가기")}</Button>
        </>
      }
    >
      <p>{tx("지금 나가면 바꾼 설정이 사라져요. 저장된 설정은 그대로예요.")}</p>
    </Modal>
  );
}
