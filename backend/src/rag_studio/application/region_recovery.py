"""영역 단위 복구(P3-04): 위험한 영역만 골라 로컬에서 먼저 고치고, 그림을 읽어야 하는 곳만 판독기에 보낸다.

원본과 이전 버전은 바꾸지 않는다. 복구 결과는 새 버전이 되고, 원본과 맞는 칸만 자동으로 확인된다.
맞춰 볼 글자가 없는 값은 확인 필요로 남아 복구 비교 화면에서 사람이 승인해야 답에 쓰인다.
복구할 영역이 없으면 판독기를 부르지 않는다.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
from pathlib import Path
from typing import Any, Protocol, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..adapters import image_vision, nemotron_vl, page_regions, region_readers
from ..adapters.parsers import ParsedBlock, ParseError, ParseResult
from ..adapters.redact import PERSONAL, redact
from ..adapters.region_readers import RegionImage, RegionReply
from ..domain.providers import NEBIUS_VL_MODEL, Provider
from ..domain.run_mode import RunMode, configured
from ..errors import DomainError
from ..runtime import llm
from ..storage.files import FileStore
from ..storage.models_data import DocumentRevision
from . import budget, sources, vision_parse

OPTION = "recover"
FIXTURES_ENV = "RAG_STUDIO_REGION_FIXTURES"  # 시험용 응답 파일. 정하지 않으면 MOCK 판독기는 목록에 나오지 않는다
MAX_REGIONS = 20  # 한 번에 판독기로 보내는 영역
PIXEL_BUDGET = 2_000_000
PAD = 6.0  # 영역 둘레에 함께 담는 여백(pt)
LOCAL_TIMEOUT = 300.0
TRANSPORT: httpx.BaseTransport | None = None  # 시험에서 제공자 HTTP 응답을 재현할 때만 바꾼다


class RegionReader(Protocol):
    """판독기 계약. 이 네 가지만 맞으면 어떤 모델이든 바꿔 끼울 수 있다."""

    @property
    def name(self) -> str: ...
    @property
    def mode(self) -> RunMode: ...
    @property
    def config(self) -> str: ...
    def read(self, region: RegionImage) -> RegionReply: ...


class RecoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reader: str = Field(default="layout", max_length=40, description="layout | ollama | nebius | fixture")
    regions: list[str] = Field(default_factory=list, max_length=200, description="판독기로 읽을 영역 ID")
    confirm_cost: bool = Field(default=False, description="보낼 영역과 비용을 확인했다는 표시")


def requested(options: dict[str, Any] | None) -> bool:
    return isinstance((options or {}).get(OPTION), dict)


def analysis(files: FileStore, pid: str, data: bytes) -> dict[str, Any]:
    """영역 분석. 같은 원본은 한 번만 계산한다."""
    key = f"regions/{hashlib.sha256(data).hexdigest()[:32]}/analysis-{page_regions.VERSION}.json"
    if files.exists(pid, key):
        try:
            return cast(dict[str, Any], json.loads(files.get(pid, key)))
        except ValueError:
            pass
    found = page_regions.analyze(data)
    files.put(pid, key, json.dumps(found, ensure_ascii=False).encode("utf-8"))
    return found


def saved_analysis(files: FileStore, pid: str, sha256: str) -> dict[str, Any] | None:
    """이미 해 둔 분석만 읽는다. 없으면 None."""
    key = f"regions/{sha256[:32]}/analysis-{page_regions.VERSION}.json"
    if not files.exists(pid, key):
        return None
    try:
        return cast(dict[str, Any], json.loads(files.get(pid, key)))
    except ValueError:
        return None


def _raw(files: FileStore, pid: str, rev: DocumentRevision) -> bytes:
    if rev.kind != "pdf":
        raise DomainError("RECOVERY_PDF_ONLY", "영역 복구는 PDF에서만 쓸 수 있어요", status_code=422)
    return files.get(pid, rev.storage_key.split("/", 2)[2])


def _render(data: bytes, chosen: list[dict[str, Any]], pages: dict[int, list[float]]) -> dict[str, bytes]:
    """고른 영역만 잘라 PNG로 만든다. 쪽의 다른 부분은 담지 않는다."""
    import pypdfium2 as pdfium

    out: dict[str, bytes] = {}
    doc = pdfium.PdfDocument(data)
    try:
        for number in sorted({r["page"] for r in chosen}):
            page = doc[number - 1]
            try:
                width, height = pages[number]
                for r in (x for x in chosen if x["page"] == number):
                    box = _crop(r["bbox"], width, height)
                    scale = _scale(box)
                    bitmap = page.render(scale=cast(int, scale))  # 소수 배율도 받는다
                    try:
                        cut = bitmap.to_pil().convert("RGB").crop(tuple(int(v * scale) for v in box))
                        buffer = io.BytesIO()
                        cut.save(buffer, format="PNG")
                        out[r["id"]] = buffer.getvalue()
                    finally:
                        bitmap.close()
            finally:
                page.close()
    finally:
        doc.close()
    return out


def _crop(box: list[float], width: float, height: float) -> tuple[float, float, float, float]:
    return max(0.0, box[0] - PAD), max(0.0, box[1] - PAD), min(width, box[2] + PAD), min(height, box[3] + PAD)


def _scale(box: tuple[float, float, float, float]) -> float:
    return min(3.0, math.sqrt(PIXEL_BUDGET / max(1.0, (box[2] - box[0]) * (box[3] - box[1]))))


def _tokens(region: dict[str, Any], size: list[float]) -> int:
    box = _crop(region["bbox"], size[0], size[1])
    return math.ceil((box[2] - box[0]) * (box[3] - box[1]) * _scale(box) ** 2 / 750)


def _local_provider(s: Session) -> Provider:
    p = budget.provider(s, "ollama")
    budget.gate(s, "", p, image_vision.MODEL, "", 1, False)  # 루프백 주소인지 확인한다
    return p


def reader_of(s: Session, pid: str, name: str, digest: str, confirmed: bool) -> RegionReader:
    """이름으로 판독기를 고른다. 쓸 수 없으면 호출 없이 이유를 알린다."""
    if name == "fixture":
        path = os.environ.get(FIXTURES_ENV)
        found = region_readers.load_fixture(Path(path), digest) if path else None
        if found is None:
            raise DomainError("READER_UNAVAILABLE", "이 자료에 쓸 시험 응답이 없어요", status_code=409)
        return found
    if name == "ollama":
        local = _local_provider(s)
        try:
            installed = llm.installed_ollama_models(local.base_url, transport=TRANSPORT)
        except llm.LLMError as exc:
            raise DomainError(exc.code, exc.message, status_code=409) from exc
        if image_vision.MODEL not in installed:
            raise DomainError("VISION_MODEL_MISSING", "로컬 qwen2.5vl:3b 모델을 먼저 설치하세요", status_code=409)

        def ask(region: RegionImage, _tokens_in: int) -> llm.LLMReply:
            cfg = llm.ProviderConfig(local.kind, local.base_url, image_vision.MODEL, None, timeout=LOCAL_TIMEOUT)
            return llm.chat(
                cfg,
                region_readers.ollama_messages(region),
                nemotron_vl.MAX_TOKENS,
                transport=TRANSPORT,
                trust_env=False,
                response_format=nemotron_vl.response_format(),
            )

        return region_readers.CallReader("ollama", "LOCAL", image_vision.MODEL, ask)
    if name == "nebius":
        p = vision_parse.direct_provider(s)

        def send(region: RegionImage, tokens_in: int) -> llm.LLMReply:
            return budget.call(
                s,
                pid,
                p,
                NEBIUS_VL_MODEL,
                region_readers.messages(region),
                nemotron_vl.MAX_TOKENS,
                confirmed,
                transport=TRANSPORT,
                response_format=nemotron_vl.response_format(),
                extra_input_tokens=tokens_in,
                trust_env=False,
                extra_body=nemotron_vl.NO_THINKING,
                retries=2,
                stage="vision",
            )[0]

        return region_readers.CallReader("nebius", "LIVE", NEBIUS_VL_MODEL, send)
    raise DomainError("READER_UNKNOWN", "모르는 판독기예요", status_code=422)


def _reply_key(digest: str, reader: RegionReader, region_id: str) -> str:
    return f"regions/{digest[:32]}/{reader.name}-{reader.config}/{region_id}.json"


def _load(files: FileStore, pid: str, key: str) -> str | None:
    if not files.exists(pid, key):
        return None
    try:
        text = json.loads(files.get(pid, key))["text"]
        nemotron_vl.parse_page_output(text, page=1)
    except (ValueError, KeyError, TypeError, ParseError):
        return None
    return cast(str, text)


def _chosen(found: dict[str, Any], ids: list[str]) -> list[dict[str, Any]]:
    regions = {r["id"]: r for p in found["pages"] for r in p["regions"]}
    unknown = [i for i in ids if i not in regions]
    if unknown:
        raise DomainError("REGION_UNKNOWN", "이 자료에 없는 영역이에요 — 화면을 새로 고치세요", status_code=409)
    wrong = [i for i in ids if regions[i]["need"] != "image"]
    if wrong:
        # 글자층으로 복구할 수 있는 영역은 모델에 보내지 않는다.
        raise DomainError("REGION_LOCAL", "이 영역은 모델 없이 복구할 수 있어요 — 로컬 복구를 쓰세요", status_code=422)
    return [regions[i] for i in dict.fromkeys(ids)]


def _blocks(region: dict[str, Any], text: str, source: str, reader: RegionReader) -> list[ParsedBlock]:
    made = nemotron_vl.parse_page_output(text, page=region["page"], page_text=source)
    for b in made:
        b.meta |= {
            "source": reader.name,
            "model": getattr(reader, "model", None),
            "bbox": region["bbox"],
            "recovery": {
                "region": region["id"],
                "kind": region["kind"],
                "reader": reader.name,
                "mode": reader.mode,
            },
        }
    return made


def restore(
    data: bytes,
    found: dict[str, Any],
    ids: list[str],
    reader: RegionReader | None,
    load: Any = None,
    store: Any = None,
) -> tuple[ParseResult, dict[str, Any]]:
    """로컬 복구에 판독기가 읽은 영역을 더한 문서와 사용량. DB 없이도 돌아 비교 실행기가 같은 코드를 쓴다."""
    chosen = _chosen(found, ids)
    usage: dict[str, Any] = {"calls": 0, "saved": 0, "tokens_in": 0, "tokens_out": 0, "failed": []}
    replaced: dict[str, list[ParsedBlock]] = {}
    if chosen and reader is not None:
        texts = {r["id"]: load(r["id"]) if load else None for r in chosen}
        todo = [r for r in chosen if texts[r["id"]] is None]
        usage["saved"] = len(chosen) - len(todo)
        images = _render(data, todo, {p["page"]: p["size"] for p in found["pages"] if p["size"]}) if todo else {}
        for r in todo:
            usage["calls"] += 1
            reply = reader.read(RegionImage(r["id"], r["page"], r["kind"], images[r["id"]]))
            nemotron_vl.parse_page_output(reply.text, page=r["page"])  # 쓸 수 있는 응답만 저장한다
            if store:
                store(r["id"], reply.text)
            texts[r["id"]] = reply.text
            usage["tokens_in"] += reply.tokens_in or 0
            usage["tokens_out"] += reply.tokens_out or 0
        inside = page_regions.region_texts(data, chosen)
        for r in chosen:
            made = _blocks(r, texts[r["id"]] or "", inside.get(r["id"], ""), reader)
            if made:
                replaced[r["id"]] = made
            else:  # 빈 응답으로 원래 글을 지우지 않는다
                usage["failed"].append(r["id"])
    return page_regions.recover(data, replaced), usage


def parse_document(s: Session, files: FileStore, pid: str, data: bytes, options: dict[str, Any]) -> ParseResult:
    """새 버전의 읽기. 호출마다 응답을 저장하므로 도중에 멈춰도 읽은 영역은 다시 보내지 않는다."""
    want = options[OPTION]
    digest = hashlib.sha256(data).hexdigest()
    found = analysis(files, pid, data)
    ids = list(want.get("regions") or [])
    reader = reader_of(s, pid, want["reader"], digest, options.get("confirm_cost") is True) if ids else None
    if reader is None:
        return restore(data, found, [], None)[0]
    try:
        result, usage = restore(
            data,
            found,
            ids,
            reader,
            lambda rid: _load(files, pid, _reply_key(digest, reader, rid)),
            lambda rid, text: files.put(
                pid, _reply_key(digest, reader, rid), json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
            ),
        )
    except llm.LLMError as exc:
        raise ParseError(exc.code, exc.message, retryable=exc.retryable) from exc
    result.warnings.append(
        {
            "code": "OCR_UNVERIFIED",
            "message": f"영역 {len(ids) - len(usage['failed'])}개를 새로 읽었어요."
            " 원본과 맞는지 확인하기 전까지 검증되지 않은 값이에요.",
        }
    )
    if usage["failed"]:
        result.warnings.append(
            {
                "code": "REGION_EMPTY",
                "message": f"영역 {len(usage['failed'])}개에서는 읽은 내용이 없어 원래 글을 남겼어요.",
            }
        )
    return result


def _reader_states(s: Session, pid: str, digest: str) -> list[dict[str, Any]]:
    """고를 수 있는 판독기와 막힌 이유. 모델을 부르지 않는다."""
    out: list[dict[str, Any]] = [
        {"id": "layout", "mode": "LOCAL", "model": None, "external": False, "blocker": None},
    ]
    named: list[tuple[str, RunMode, str, bool]] = [
        ("ollama", "LOCAL", image_vision.MODEL, False),
        ("nebius", "LIVE", NEBIUS_VL_MODEL, True),
    ]
    if os.environ.get(FIXTURES_ENV):
        named.append(("fixture", "MOCK", "fixture", False))
    for name, mode, model, external in named:
        blocker = None
        try:
            reader_of(s, pid, name, digest, False)
        except (DomainError, ParseError) as exc:
            blocker = {"code": exc.code, "message": exc.message}
        out.append({"id": name, "mode": mode, "model": model, "external": external, "blocker": blocker})
    return out


def overview(s: Session, files: FileStore, pid: str, doc_id: str, rev_id: str) -> dict[str, Any]:
    """쪽·영역별 위험과 복구 상태."""
    rev = sources.get_revision(s, pid, doc_id, rev_id)
    doc = sources.get_document(s, pid, doc_id)
    data = _raw(files, pid, rev)
    try:
        found = analysis(files, pid, data)
    except ParseError as exc:
        raise DomainError(exc.code, exc.message, status_code=422) from exc
    done: dict[str, dict[str, Any]] = {}
    ready = rev.parse_status in ("parsed", "needs_ocr")
    for b in sources.read_blocks(files, pid, rev.id) if ready else []:
        meta = b.get("meta") or {}
        if not isinstance(got := meta.get("recovery"), dict):
            continue
        entry = done.setdefault(
            got["region"], {"reader": got["reader"], "mode": got["mode"], "verified": 0, "approved": 0, "held": 0}
        )
        for c in meta.get("cells") or []:
            if c.get("value_basis") == "human_approved":
                entry["approved"] += 1
            elif c.get("needs_human_review"):
                entry["held"] += 1
            elif c.get("verified"):
                entry["verified"] += 1
    pages = [{**p, "regions": [{**r, "recovered": done.get(r["id"])} for r in p["regions"]]} for p in found["pages"]]
    return {
        **found,
        "pages": pages,
        "revision_id": rev.id,
        "current": doc.current_revision_id == rev.id,
        "readers": _reader_states(s, pid, rev.sha256),
        "run_mode": configured(),
        "max_regions": MAX_REGIONS,
    }


def preview(s: Session, files: FileStore, pid: str, doc_id: str, body: RecoverRequest) -> dict[str, Any]:
    """보내기 전에 보여 줄 것: 영역 수, 최대 비용, 개인정보로 보이는 글, 막는 이유. 외부 호출은 하지 않는다."""
    doc = sources.get_document(s, pid, doc_id)
    rev = sources.get_revision(s, pid, doc_id, doc.current_revision_id or "")
    data = _raw(files, pid, rev)
    found = analysis(files, pid, data)
    chosen = _chosen(found, body.regions)
    sizes = {p["page"]: p["size"] for p in found["pages"]}
    unreadable = sum(r["kind"] in ("scan", "image") for r in chosen)
    checked = "\n".join(page_regions.region_texts(data, chosen).values()) if chosen else ""
    if unreadable:
        # 그림 속 글은 미리 볼 수 없다. 같은 문서의 글에 개인정보가 있으면 그림에도 있을 수 있다고 본다.
        checked += "\n" + sources.read_text(files, pid, rev.id)
    personal = {k: n for k, n in redact(checked)[1].items() if k in PERSONAL}
    out: dict[str, Any] = {
        "reader": body.reader,
        "regions": [r["id"] for r in chosen],
        "pages": sorted({r["page"] for r in chosen}),
        "saved": 0,
        "calls": 0,
        "tokens_in_est": 0,
        "tokens_out_max": 0,
        "cost_max": None,
        "external": body.reader == "nebius",
        "personal": personal,
        "unreadable": unreadable,
        "blocker": None,
    }
    if body.reader == "layout" or not chosen:
        return out
    try:
        if len(chosen) > MAX_REGIONS:
            raise DomainError("REGION_LIMIT", f"한 번에 영역 {MAX_REGIONS}개까지 보낼 수 있어요", status_code=422)
        if personal and out["external"]:
            raise DomainError(
                "PERSONAL_DATA",
                "개인정보로 보이는 글이 있어 외부로 보내지 않아요 — 이 컴퓨터의 판독기를 쓰세요",
                status_code=409,
            )
        reader = reader_of(s, pid, body.reader, rev.sha256, False)
        todo = [r for r in chosen if _load(files, pid, _reply_key(rev.sha256, reader, r["id"])) is None]
        tokens = [_tokens(r, sizes[r["page"]]) for r in todo]
        out |= {
            "saved": len(chosen) - len(todo),
            "calls": len(todo),
            "tokens_in_est": sum(tokens),
            "tokens_out_max": nemotron_vl.MAX_TOKENS * len(todo),
        }
        if body.reader == "nebius" and todo:
            p, total = vision_parse.direct_provider(s), 0.0
            for n in tokens:
                info = budget.gate(
                    s,
                    pid,
                    p,
                    NEBIUS_VL_MODEL,
                    nemotron_vl.SYSTEM_PROMPT,
                    nemotron_vl.MAX_TOKENS,
                    True,
                    extra_input_tokens=n,
                )
                total += info["estimate"]
                if total > info["remaining"]:
                    raise DomainError(
                        "BUDGET_EXCEEDED", "이 영역을 모두 읽기에는 남은 한도가 모자라요", status_code=402
                    )
            out["cost_max"] = round(total, 2)
    except (DomainError, ParseError) as exc:
        out["blocker"] = {"code": exc.code, "message": exc.message}
    return out


def submit(s: Session, files: FileStore, pid: str, doc_id: str, body: RecoverRequest) -> dict[str, Any]:
    """복구한 새 버전을 만든다. 원본과 지금 버전은 그대로 남는다."""
    doc, rev = sources.idle(s, pid, doc_id)
    if s.info.get("remote"):
        raise DomainError("LOCAL_ONLY", "영역 복구는 로컬 모드에서만 지원해요", status_code=409)
    found = analysis(files, pid, _raw(files, pid, rev))
    if not found["local"] and not body.regions:
        raise DomainError("RECOVERY_NOT_NEEDED", "복구할 영역이 없어요 — 지금 버전을 그대로 쓰세요", status_code=409)
    if (body.reader == "layout") == bool(body.regions):
        raise DomainError(
            "RECOVERY_OPTION_INVALID", "로컬 복구는 영역 없이, 판독기는 읽을 영역을 골라 실행하세요", status_code=422
        )
    if body.regions:
        ready = preview(s, files, pid, doc_id, body)
        if ready["blocker"]:
            raise DomainError(ready["blocker"]["code"], ready["blocker"]["message"], status_code=409)
        if ready["external"] and ready["calls"] and not body.confirm_cost:
            raise DomainError(
                "COST_CONFIRM_REQUIRED", "보낼 영역과 최대 비용을 확인한 뒤 다시 실행하세요", status_code=409
            )
    ids = list(body.regions)
    earlier = (rev.parse_options or {}).get(OPTION) or {}
    if ids and earlier.get("reader") == body.reader:
        # 앞서 같은 판독기로 읽은 영역은 저장한 응답으로 함께 이어 간다. 다시 보내지 않는다.
        ids = list(dict.fromkeys([*(earlier.get("regions") or []), *ids]))
    options: dict[str, Any] = {OPTION: {"reader": body.reader, "regions": ids}}
    if body.confirm_cost:
        options["confirm_cost"] = True
    new_id, job_id = sources.new_revision(s, pid, doc, rev, options)
    return {"revision_id": new_id, "job_id": job_id, "base_revision_id": rev.id}
