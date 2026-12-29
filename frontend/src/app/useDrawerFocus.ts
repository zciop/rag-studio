import { useEffect, type RefObject } from "react";

const FOCUSABLE = 'a[href], button:not([disabled]):not([tabindex="-1"]), input:not([disabled]), select:not([disabled]), [tabindex="0"]';

/** 좁은 화면의 메뉴: 열면 초점을 안으로 옮기고, 가려진 본문으로 새지 않게 하며, 닫으면 연 버튼으로 되돌린다. */
export function useDrawerFocus(open: boolean, drawer: RefObject<HTMLElement | null>, close: () => void): void {
  useEffect(() => {
    const box = drawer.current;
    if (!open || !box) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const items = () => [...box.querySelectorAll<HTMLElement>(FOCUSABLE)];
    items()[0]?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        close();
        return;
      }
      // 창을 넓혀 메뉴가 늘 보이는 자리가 되면 가두지 않는다
      if (e.key !== "Tab" || getComputedStyle(box).position !== "fixed") return;
      const all = items();
      const [first, last] = [all[0], all.at(-1)];
      const outside = !box.contains(document.activeElement);
      if (e.shiftKey ? outside || document.activeElement === first : outside || document.activeElement === last) {
        e.preventDefault();
        (e.shiftKey ? last : first)?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (box.contains(document.activeElement)) opener?.focus();
    };
  }, [open, drawer, close]);
}
