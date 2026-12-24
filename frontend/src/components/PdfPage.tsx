// 원본 PDF 한 쪽을 canvas로 그린다(pdfjs-dist). 원본 보기 전용 — 하이라이트는 추출 텍스트 보기에서 한다.
import { useEffect, useRef, useState } from "react";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { Notice, Spinner } from "./ui";
import { tx, useLang } from "../i18n/tx";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

export function PdfPage({ url, page }: { url: string; page: number }) {
  useLang();
  const canvas = useRef<HTMLCanvasElement>(null);
  const [state, setState] = useState<"loading" | "ok" | "error">("loading");

  useEffect(() => {
    let cancelled = false;
    const task = pdfjs.getDocument({ url });
    task.promise
      .then(async (doc) => {
        const p = await doc.getPage(page);
        const viewport = p.getViewport({ scale: 1.4 });
        const c = canvas.current;
        if (!c || cancelled) return;
        c.width = viewport.width;
        c.height = viewport.height;
        await p.render({ canvas: c, viewport }).promise;
        if (!cancelled) setState("ok");
      })
      .catch(() => !cancelled && setState("error"));
    return () => {
      cancelled = true;
      void task.destroy();
    };
  }, [url, page]);

  return (
    <div className="pdf-page">
      {state === "loading" && <Spinner label={tx("원본 쪽을 그리는 중")} />}
      {state === "error" && <Notice tone="err">{tx("원본 PDF를 그리지 못했어요 — 추출 텍스트 보기로 확인하세요.")}</Notice>}
      <canvas ref={canvas} aria-label={tx("원본 PDF {0}쪽", page)} role="img" />
    </div>
  );
}
