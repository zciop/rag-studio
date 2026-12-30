"""v6 독립 평가(무료). 사전등록 rag-v6/preregistration/independent-eval-v1.json을 그대로 따른다.

    fetch    공개 자료를 고정 revision으로 받는다(저장소 밖 --cache). Allganize PDF는 원 게시처에서 받는다
    audit    라이선스·문서 권리·개발 자료와 겹침·정답 누출·묶음 나누기를 검사한다(원문 없이 수치·해시만)
    run      실제 Studio(로컬 검색 + 로컬 Ollama 생성)로 기능별 평가를 하고 인수 측정 입력을 만든다

- 유료 API 0회. 로컬 Ollama(127.0.0.1) 밖으로 가는 연결은 run 동안 막고 시도 수를 적는다.
- 질문·정답·원문은 결과에 넣지 않는다. 문항 번호·해시·수치만 남긴다.
- --phase pilot은 문항을 조금만 써서 오류·시간·메모리를 본다. 결과는 근거가 아니다(source=sample).
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import html
import io
import json
import platform
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PREREG = ROOT / "rag-v6" / "preregistration" / "independent-eval-v1.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
RUN = 8  # 겹침을 볼 이어진 낱말 수
SHARED = 0.1
DUP_Q = 0.5
RETRIEVE_STAGES = ["chunking", "embedding", "search", "rerank"]
TAG_ORDER = ["retrieval_miss", "threshold_too_strict", "table_parse_broken", "unsupported_trap"]


def prereg() -> tuple[dict[str, Any], str]:
    data = PREREG.read_bytes()
    return json.loads(data), hashlib.sha256(data).hexdigest()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def order_key(seed: str, x: str) -> str:
    return hashlib.sha256(f"{seed}:{x}".encode()).hexdigest()


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", text)).casefold().strip()


def shingles(text: str) -> set[int]:
    w = norm(text).split()
    rows = [" ".join(w[i : i + RUN]) for i in range(max(1, len(w) - RUN + 1))] if w else []
    return {int.from_bytes(hashlib.blake2b(r.encode(), digest_size=8).digest()) for r in rows}


def overlap(a: set[int], b: set[int]) -> float:
    return len(a & b) / len(a) if a else 0.0


# ---------------------------------------------------------------- 받기


def http_get(url: str, timeout: float = 90) -> tuple[int, str, bytes]:
    import httpx

    with httpx.Client(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA}) as c:
        r = c.get(url)
        return r.status_code, r.headers.get("content-type", ""), r.content


def fetch_hf(name: str, cache: Path) -> dict[str, Any]:
    p, _ = prereg()
    d = p["datasets"][name]
    out = cache / name
    out.mkdir(parents=True, exist_ok=True)
    got = {}
    for f, want in d["files_sha256"].items():
        path = out / f
        if not path.is_file() or sha(path.read_bytes()) != want:
            code, _, body = http_get(f"https://huggingface.co/datasets/{d['hf_id']}/resolve/{d['revision']}/{f}")
            if code != 200:
                raise SystemExit(f"{d['hf_id']} {f}: HTTP {code}")
            path.write_bytes(body)
        h = sha(path.read_bytes())
        if h != want:
            raise SystemExit(f"{d['hf_id']} {f}: 해시가 사전등록과 달라요 {h}")
        got[f] = h
    code, _, body = http_get(f"https://huggingface.co/api/datasets/{d['hf_id']}/revision/{d['revision']}")
    card = json.loads(body) if code == 200 else {}
    meta = {"files_sha256": got, "card_license": (card.get("cardData") or {}).get("license"), "api_status": code}
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def key(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).replace("+", " ")).casefold()


def stem_key(name: str) -> str:
    return key(re.sub(r"\.pdf$", "", name, flags=re.I))[:12]


def pdf_pages(data: bytes) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:  # noqa: BLE001 — 읽지 못한 파일은 받지 않은 것으로 센다
        return None


def attachment_links(page_url: str, body: bytes, name: str) -> list[str]:
    """게시판 화면에서 파일 이름과 맞는 첨부 링크(사전등록 규칙: 이름 앞 12자)."""
    text = body.decode("utf-8", "replace")
    want = stem_key(name)
    out = []
    for m in re.finditer(r"<a\b([^>]*)>(.*?)</a>", text, flags=re.S | re.I):
        attrs, inner = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
        href = re.search(r"href\s*=\s*['\"]([^'\"]+)['\"]", attrs, flags=re.I)
        title = re.search(r"title\s*=\s*['\"]([^'\"]+)['\"]", attrs, flags=re.I)
        if not href:
            continue
        link = html.unescape(href.group(1))
        label = html.unescape(inner + " " + (title.group(1) if title else "") + " " + urllib.parse.unquote(link))
        if want not in key(label) or link.lower().startswith(("javascript:", "#", "mailto:")):
            continue
        out.append(urllib.parse.urljoin(page_url, link))
    return list(dict.fromkeys(out))[:3]


def fetch_allganize_pdfs(cache: Path) -> list[dict[str, Any]]:
    root = cache / "allganize"
    pdf = root / "pdf"
    pdf.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader((root / "documents.csv").open(encoding="utf-8")))
    manifest = []
    for i, r in enumerate(rows):
        path = pdf / f"d{i:02d}.pdf"
        item: dict[str, Any] = {
            "doc": i,
            "file_name": r["file_name"],
            "domain": r["domain"],
            "pages_expected": int(r["pages"]),
        }
        item["host"] = urllib.parse.urlparse(r["url"]).netloc
        if path.is_file() and pdf_pages(path.read_bytes()) == item["pages_expected"]:
            data = path.read_bytes()
            item |= {"status": "ok", "via": "cache", "sha256": sha(data), "pages": item["pages_expected"]}
            manifest.append(item)
            continue
        status, via, data = "not_found", None, None
        try:
            code, kind, body = http_get(r["url"])
            if body[:5] == b"%PDF-":
                data, via = body, "direct"
            elif code == 200:
                for link in attachment_links(r["url"], body, r["file_name"]):
                    c2, _, b2 = http_get(link)
                    if b2[:5] == b"%PDF-":
                        data, via = b2, "attachment_link"
                        break
                status = "no_matching_attachment" if data is None else status
            else:
                status = f"http_{code}"
        except Exception as exc:  # noqa: BLE001
            status = f"error_{type(exc).__name__}"
        if data is not None:
            pages = pdf_pages(data)
            item["pages"] = pages
            if pages == item["pages_expected"]:
                path.write_bytes(data)
                status = "ok"
                item["sha256"] = sha(data)
            else:
                status = "page_count_mismatch"
        item |= {"status": status, "via": via}
        manifest.append(item)
        print(f"  d{i:02d} {status} {via or ''} {item['host']}", flush=True)
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


# ---------------------------------------------------------------- 읽기·나누기


def allganize_docs(cache: Path) -> list[dict[str, Any]]:
    root = cache / "allganize"
    rows = list(csv.DictReader((root / "documents.csv").open(encoding="utf-8")))
    man = {m["doc"]: m for m in json.loads((root / "manifest.json").read_text(encoding="utf-8"))}
    out = []
    for i, r in enumerate(rows):
        m = man.get(i, {"status": "not_fetched"})
        out.append(
            {"doc": i, "name": r["file_name"], "domain": r["domain"], "url": r["url"], "pages": int(r["pages"])}
            | {
                "status": m["status"],
                "sha256": m.get("sha256"),
                "path": root / "pdf" / f"d{i:02d}.pdf",
            }
        )
    return out


def allganize_questions(cache: Path) -> list[dict[str, Any]]:
    rows = list(csv.DictReader((cache / "allganize" / "rag_evaluation_result.csv").open(encoding="utf-8")))
    return [
        {
            "id": f"ag{n:03d}",
            "domain": r["domain"],
            "question": r["question"],
            "answer": r["target_answer"],
            "file": r["target_file_name"],
            "pages": [int(x) for x in re.findall(r"\d+", r["target_page_no"])],
            "type": r["context_type"],
        }
        for n, r in enumerate(rows)
    ]


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    try:
        return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)
    except Exception:  # noqa: BLE001
        return ""


def allganize_split(cache: Path, seed: str) -> dict[str, Any]:
    """사전등록 규칙대로 문서 묶음을 만들고 search(dev·check)·final(test)로 나눈다."""
    docs = allganize_docs(cache)
    ok = {d["name"]: d for d in docs if d["status"] == "ok"}
    qs = allganize_questions(cache)
    excluded: Counter[str] = Counter()
    eligible = []
    for q in qs:
        d = ok.get(q["file"])
        if q["file"] not in {x["name"] for x in docs}:
            excluded["target_not_in_documents_csv"] += 1
        elif d is None:
            excluded["target_not_obtained"] += 1
        elif not q["pages"] or any(not 1 <= p <= d["pages"] for p in q["pages"]):
            excluded["page_out_of_range"] += 1
        else:
            eligible.append(q)
    # 묶음: 같은 주소, 그리고 본문 조각이 10% 이상 겹치는 문서
    parent = {d["name"]: d["name"] for d in ok.values()}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_url: dict[str, list[str]] = {}
    for d in ok.values():
        by_url.setdefault(d["url"], []).append(d["name"])
    for names in by_url.values():
        for n in names[1:]:
            parent[find(n)] = find(names[0])
    sh = {n: shingles(pdf_text(d["path"])) for n, d in ok.items()}
    names = sorted(ok)
    merged_by_content = 0
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if find(a) != find(b) and max(overlap(sh[a], sh[b]), overlap(sh[b], sh[a])) >= SHARED:
                parent[find(b)] = find(a)
                merged_by_content += 1
    groups: dict[str, list[str]] = {}
    for n in names:
        groups.setdefault(find(n), []).append(n)
    side: dict[str, str] = {}
    for domain in sorted({d["domain"] for d in ok.values()}):
        gs = [g for g in groups.values() if ok[g[0]]["domain"] == domain]
        gs.sort(key=lambda g: order_key(seed, min(ok[n]["url"] for n in g)))
        total = sum(q["domain"] == domain and q["file"] in set().union(*map(set, gs)) for q in eligible) if gs else 0
        got = 0
        for g in gs:
            target = "search" if got * 2 < total else "final"
            for n in g:
                side[n] = target
            if target == "search":
                got += sum(q["file"] in g for q in eligible)
    split: dict[str, str] = {}
    search = sorted((q for q in eligible if side[q["file"]] == "search"), key=lambda q: order_key(seed, q["id"]))
    cut = round(len(search) * 0.7)
    for i, q in enumerate(search):
        split[q["id"]] = "dev" if i < cut else "check"
    for q in eligible:
        if side[q["file"]] == "final":
            split[q["id"]] = "test"
    return {
        "docs": docs,
        "questions": qs,
        "eligible": eligible,
        "excluded": dict(excluded),
        "side": side,
        "split": split,
        "groups": len(groups),
        "merged_by_content": merged_by_content,
        "shingles": sh,
    }


def multihop_rows(cache: Path, seed: str, n: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    import ast

    root = cache / "multihop"
    corpus = json.loads((root / "corpus.json").read_text(encoding="utf-8"))
    qs = json.loads((root / "MultiHopRAG.json").read_text(encoding="utf-8"))
    titles: dict[str, int] = {}
    for i, a in enumerate(corpus):
        titles.setdefault(a["title"], i)
    bodies = [re.sub(r"\s+", " ", a["body"]) for a in corpus]
    rows, excluded = [], Counter()
    for i, q in enumerate(qs):
        ev = q["evidence_list"]
        ev = ast.literal_eval(ev) if isinstance(ev, str) else ev
        if q["question_type"] == "null_query" or not ev:
            excluded["null_query"] += 1
            continue
        gold = []
        for e in ev:
            doc = titles.get(e.get("title", ""))
            fact = re.sub(r"\s+", " ", str(e.get("fact", ""))).strip()
            if doc is not None and fact and fact in bodies[doc]:
                gold.append({"doc": doc, "quote": fact})
        if not gold:
            excluded["evidence_not_found_verbatim"] += 1
            continue
        rows.append(
            {
                "id": f"mh{i:04d}",
                "question": q["query"],
                "answer": q["answer"],
                "type": q["question_type"],
                "facts": gold,
            }
        )
    rows.sort(key=lambda r: order_key(seed, r["id"]))
    return (
        corpus,
        rows[:n],
        {"eligible": len(rows), "excluded": dict(excluded), "duplicate_titles": len(corpus) - len(titles)},
    )


# ---------------------------------------------------------------- 검사


def repo_text_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    skip = (
        "rag-v6/preregistration/",
        "rag-v6/results/independent/",
        "scripts/studio_v6_independent_eval.py",
        ".github/workflows/studio-v6-independent.yml",
    )
    keep = (".json", ".jsonl", ".md", ".txt", ".csv", ".tsv", ".yaml", ".yml", ".html")
    return [ROOT / f for f in out if f.endswith(keep) and not f.startswith(skip) and "node_modules" not in f]


def used_material(dev_files: Iterable[Path]) -> tuple[set[int], set[str], dict[str, int]]:
    """개발에 쓴 자료: 저장소에 커밋된 글 + 받아 둔 개발 자료 파일(KorQuAD·SQuAD 형식)."""
    runs: set[int] = set()
    questions: set[str] = set()
    counts = {"repo_files": 0, "dev_files": 0}
    for f in repo_text_files():
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        runs |= shingles(text)
        counts["repo_files"] += 1
    for f in dev_files:
        data = json.loads(f.read_text(encoding="utf-8"))
        counts["dev_files"] += 1
        for x in data["data"]:
            for p in x["paragraphs"]:
                runs |= shingles(p["context"])
                questions |= {norm(q["question"]) for q in p["qas"]}
    return runs, questions, counts


def name_mentions() -> dict[str, int]:
    names = {"allganize": "RAG-Evaluation-Dataset-KO", "multihop": "MultiHopRAG"}
    hits = {}
    for key, needle in names.items():
        n = 0
        for f in repo_text_files():
            try:
                n += needle in f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
        hits[key] = n
    return hits


def audit(cache: Path, dev_files: list[Path]) -> dict[str, Any]:
    p, digest = prereg()
    seed = p["seed"]
    runs, used_q, counts = used_material(dev_files)
    report: dict[str, Any] = {
        "preregistration_sha256": digest,
        "used_material": counts,
        "name_mentions": name_mentions(),
    }
    # Allganize
    meta = json.loads((cache / "allganize" / "meta.json").read_text(encoding="utf-8"))
    sp = allganize_split(cache, seed)
    ok = [d for d in sp["docs"] if d["status"] == "ok"]
    doc_overlap = {d["name"]: overlap(sp["shingles"][d["name"]], runs) for d in ok}
    eligible = sp["eligible"]
    search = {d for d, s in sp["side"].items() if s == "search"}
    final = {d for d, s in sp["side"].items() if s == "final"}
    qsh = {q["id"]: shingles(q["question"]) for q in eligible}
    cross = 0
    test_ids = [q["id"] for q in eligible if sp["split"][q["id"]] == "test"]
    other_ids = [q["id"] for q in eligible if sp["split"][q["id"]] != "test"]
    nq = {q["id"]: norm(q["question"]) for q in eligible}
    for a in test_ids:
        for b in other_ids:
            if nq[a] == nq[b] or (qsh[a] and overlap(qsh[a], qsh[b]) >= DUP_Q):
                cross += 1
    answer_in_q = sum(bool(norm(q["answer"])) and norm(q["answer"]) in nq[q["id"]] for q in eligible)
    final_vs_search = max((overlap(sp["shingles"][a], sp["shingles"][b]) for a in final for b in search), default=0.0)
    report["allganize"] = {
        "license": {"registered": p["datasets"]["allganize"]["license"], "card": meta["card_license"]},
        "files_sha256": meta["files_sha256"],
        "documents": {
            "listed": len(sp["docs"]),
            "obtained": len(ok),
            "status": dict(Counter(d["status"] for d in sp["docs"])),
            "obtained_hosts": dict(Counter(urllib.parse.urlparse(d["url"]).netloc for d in ok)),
            "rights": p["datasets"]["allganize"]["document_rights"],
            "sha256": {f"d{d['doc']:02d}": d["sha256"] for d in ok},
        },
        "questions": {
            "total": len(sp["questions"]),
            "eligible": len(eligible),
            "excluded": sp["excluded"],
            "split": dict(Counter(sp["split"].values())),
            "by_type_test": dict(Counter(q["type"] for q in eligible if sp["split"][q["id"]] == "test")),
            "by_domain_test": dict(Counter(q["domain"] for q in eligible if sp["split"][q["id"]] == "test")),
        },
        "groups": {"count": sp["groups"], "merged_by_content": sp["merged_by_content"]},
        "overlap_with_development": {
            "docs_at_or_over_10pct": sum(v >= SHARED for v in doc_overlap.values()),
            "max_doc_overlap": round(max(doc_overlap.values(), default=0.0), 4),
            "same_question_as_dev": sum(nq[q["id"]] in used_q for q in eligible),
        },
        "leakage": {
            "documents_in_both_sides": len(search & final),
            "test_questions_duplicating_search_questions": cross,
            "max_final_doc_shingle_overlap_with_search_doc": round(final_vs_search, 4),
            "answer_text_inside_question": answer_in_q,
        },
    }
    # MultiHop
    meta = json.loads((cache / "multihop" / "meta.json").read_text(encoding="utf-8"))
    corpus, rows, info = multihop_rows(cache, seed, 60)
    art = [shingles(a["title"] + " " + a["body"]) for a in corpus]
    mo = [overlap(s, runs) for s in art]
    nq = [norm(r["question"]) for r in rows]
    report["multihop"] = {
        "license": {"registered": p["datasets"]["multihop"]["license"], "card": meta["card_license"]},
        "files_sha256": meta["files_sha256"],
        "corpus": len(corpus),
        "questions": {"eligible": info["eligible"], "excluded": info["excluded"], "sample": len(rows)},
        "sample_by_type": dict(Counter(r["type"] for r in rows)),
        "overlap_with_development": {
            "articles_at_or_over_10pct": sum(v >= SHARED for v in mo),
            "max_article_overlap": round(max(mo, default=0.0), 4),
            "same_question_as_dev": sum(q in used_q for q in nq),
        },
        "leakage": {
            "config_search": "없음(구성 탐색 안 함, 표본 전부 잠근 test)",
            "duplicate_questions_in_sample": len(nq) - len(set(nq)),
            "answer_text_inside_question": sum(
                bool(norm(r["answer"])) and norm(r["answer"]) in q for r, q in zip(rows, nq, strict=True)
            ),
            "yes_no_answers": sum(norm(r["answer"]) in ("yes", "no") for r in rows),
        },
        "duplicate_titles": info["duplicate_titles"],
    }
    report["contamination"] = p["checks"]["contamination"]
    return report


# ---------------------------------------------------------------- 실제 Studio 실행


class Lab:
    """시험용 Studio 하나(같은 프로세스, 작업 실행기 없이 run_pending으로 처리)."""

    def __init__(self, root: Path, language: str) -> None:
        from fastapi.testclient import TestClient

        from rag_studio.app import create_app
        from rag_studio.settings import Settings
        from rag_studio.storage.migrate import upgrade

        url = f"sqlite:///{(root / 'app.db').as_posix()}"
        upgrade(url)
        self.app = create_app(Settings(data_dir=root / "d", database_url=url, static_dir=root, run_worker=False))
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.pid = self.post("/api/v1/projects", {"name": "v6 독립 평가", "language": language})["id"]
        self.base = f"/api/v1/projects/{self.pid}"
        self.times: dict[str, float] = {}

    def drain(self) -> None:
        from rag_studio.application import jobs

        jobs.run_pending(self.app.state.db, self.app.state.files)

    def get(self, path: str) -> Any:
        r = self.client.get(path)
        if not r.is_success:
            raise RuntimeError(f"{path}: {r.status_code} {r.text[:400]}")
        return r.json()["data"]

    def post(self, path: str, body: dict[str, Any]) -> Any:
        r = self.client.post(path, json=body)
        if not r.is_success:
            raise RuntimeError(f"{path}: {r.status_code} {r.text[:600]}")
        return r.json()["data"]

    def upload(self, files: list[tuple[str, bytes]]) -> None:
        t0 = time.perf_counter()
        for i in range(0, len(files), 10):
            r = self.client.post(f"{self.base}/sources", files=[("files", f) for f in files[i : i + 10]])
            if not r.is_success:
                raise RuntimeError(f"upload: {r.status_code} {r.text[:300]}")
            self.drain()
        self.post(f"{self.base}/snapshots", {})
        self.drain()
        self.times["ingest_s"] = round(time.perf_counter() - t0, 1)

    def revisions(self) -> dict[str, tuple[str, str]]:
        from sqlalchemy import select

        from rag_studio.storage.models_data import Document

        with self.app.state.db.session() as s:
            return {
                d.name: (d.id, d.current_revision_id)
                for d in s.scalars(select(Document).where(Document.project_id == self.pid))
                if d.current_revision_id
            }

    def page_range(self, rev: str, page: int) -> tuple[int, int] | None:
        files = self.app.state.files
        path = f"parsed/{rev}/blocks.json"
        if not files.exists(self.pid, path):
            return None
        blocks = [b for b in json.loads(files.get(self.pid, path)) if b.get("page") == page]
        if not blocks:
            return None
        start = min(b["locator"]["char_start"] for b in blocks)
        end = max(b["locator"]["char_end"] for b in blocks)
        return (start, end) if end > start else None

    def version(self, spec: dict[str, Any], note: str, activate: bool = False) -> str:
        self.client.put(f"{self.base}/pipelines/default/draft", json=spec).raise_for_status()
        self.post(f"{self.base}/indexes", {})
        self.drain()
        vid = self.post(f"{self.base}/pipelines/default/versions", {"note": note})["id"]
        if activate:
            self.post(f"{self.base}/pipelines/default/versions/{vid}:activate", {})
        return vid

    def spec_of(self, vid: str) -> dict[str, Any]:
        return next(v for v in self.get(f"{self.base}/pipelines/default/versions") if v["id"] == vid)["spec"]

    def dataset(self, name: str, split: str, rows: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
        """공식 문항으로 들인 뒤 gold를 붙이고 검토·잠근다. rows: {id, question, answer, gold:[locator]|quotes}."""
        did = self.post(f"{self.base}/datasets", {"name": name})["id"]
        body = []
        for r in rows:
            row = {"external_id": r["id"], "question": r["question"], "reference_answer": r["answer"]}
            if r.get("quotes"):
                row["gold_quotes"] = r["quotes"]
            body.append(row)
        out = self.post(f"{self.base}/datasets/{did}:commit-questions", {"rows": body, "official_split": split})
        info: dict[str, Any] = {"unresolved_quotes": len(out["unresolved_quotes"]), "no_gold": 0}
        cases = {c["external_id"]: c for c in self.get(f"{self.base}/datasets/{did}/cases")}
        for r in rows:
            c = cases[r["id"]]
            for g in r.get("gold") or []:
                self.post(f"{self.base}/cases/{c['id']}/gold-locators", g)
            has = bool(r.get("gold")) or bool(c.get("gold_locators"))
            if not has:
                info["no_gold"] += 1
                continue
            self.client.patch(f"{self.base}/cases/{c['id']}", json={"review_status": "reviewed"}).raise_for_status()
        frozen = self.post(f"{self.base}/datasets/{did}:freeze", {})["frozen"]["id"]
        info["leaks"] = self.client.get(f"{self.base}/datasets/{frozen}/leaks").json().get("data")
        info["case_map"] = {c["external_id"]: c["id"] for c in self.get(f"{self.base}/datasets/{frozen}/cases")}
        return frozen, info

    def _body(self, did: str, vid: str, split: str, mode: str, k: int, metrics: list[str]) -> dict[str, Any]:
        body = {"dataset_id": did, "version_id": vid, "split": split, "mode": mode, "k": k, "metrics": metrics}
        body["limits"] = {"timeout_s": 300}
        if split == "test":
            body["confirm_final"] = True
        return body

    def _result(self, eid: str, metrics: list[str], seconds: float) -> dict[str, Any]:
        r = self.get(f"{self.base}/evaluations/{eid}")
        rows = self.get(f"{self.base}/evaluations/{eid}/cases")
        return {
            "evaluation_id": eid,
            "status": r.get("status"),
            "total": r.get("total"),
            "executed": r.get("executed"),
            "failed": sum(bool(x.get("failed")) for x in rows),
            "metrics": {
                m: {x: (r["metrics"].get(m) or {}).get(x) for x in ("value", "eligible", "failed")} for m in metrics
            },
            "answered": sum(x.get("answer_status") == "answered" for x in rows),
            "latency_ms": r.get("latency_ms"),
            "resources": r.get("resources"),
            "seconds": seconds,
        }

    def evaluate(self, did: str, vid: str, split: str, mode: str, k: int, metrics: list[str]) -> dict[str, Any]:
        t0 = time.perf_counter()
        eid = self.post(f"{self.base}/evaluations", self._body(did, vid, split, mode, k, metrics))["evaluation_id"]
        self.drain()
        return self._result(eid, metrics, round(time.perf_counter() - t0, 1))

    def evaluate_pair(
        self, did: str, base: str, cand: str, mode: str, k: int, metrics: list[str]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """한 번뿐인 test 문항을 기준·후보 한 쌍으로 예약해 함께 잰다(제품 최종 평가 규칙, 자동 최적화와 같은 방식)."""
        from rag_studio.application import evaluations

        t0 = time.perf_counter()
        with self.app.state.db.session() as s:
            first, _ = evaluations.create(s, self.pid, self._body(did, base, "test", mode, k, metrics))
            second, _ = evaluations.create(
                s, self.pid, self._body(did, cand, "test", mode, k, metrics), final_pair=first
            )
            ids = (first.id, second.id)
        self.drain()
        sec = round(time.perf_counter() - t0, 1)
        return self._result(ids[0], metrics, sec), self._result(ids[1], metrics, sec)


MECHANICS = {"only": False}  # 이 컴퓨터에서 흐름만 볼 때: 생성 모델 대신 추출형 답(사전등록 실행 아님)


def answer_node(p: dict[str, Any], **extra: Any) -> dict[str, Any]:
    if MECHANICS["only"]:
        return {"id": "answer", "type": "answer.extractive", "params": {}}
    g = p["models"]["generator"]
    params = {
        "provider_id": "ollama",
        "model": g["model"],
        "temperature": g["temperature"],
        "prompt_profile": g["prompt_profile"],
        "evidence_k": 5,
        "max_tokens": 192,
    } | extra
    return {"id": "answer", "type": "answer.llm", "params": params}


def baseline_spec(lab: Lab, p: dict[str, Any]) -> dict[str, Any]:
    from rag_studio.application import learning, research_plan

    with lab.app.state.db.session() as s:
        snap = lab.get(f"{lab.base}/snapshots")[0]["id"]
        fast = next(c for c in learning.recommend(s, lab.pid, snap, "unknown", k=5)["candidates"] if c["id"] == "fast")
    return research_plan.attach_answer(copy.deepcopy(fast["spec"]), answer_node(p))


def collect(lab: Lab, kit: str, base: str, cand: str, metric: str, source: str, **extra: Any) -> dict[str, Any]:
    body = {
        "kit": kit,
        "baseline_evaluation_id": base,
        "candidate_evaluation_id": cand,
        "metric": metric,
        "source": source,
        "collected_by": "scripts/studio_v6_independent_eval.py",
        "collected_at": time.strftime("%Y-%m-%d"),
    } | extra
    return lab.post(f"{lab.base}/acceptance:collect-pair", body)


def same_records(lab: Lab, kit: str, eid: str, metric: str, source: str, why: str) -> dict[str, Any]:
    """후보가 기준과 같을 때(추천·적용 가능한 수정이 없음): 문항마다 같은 점수로 차이 0을 적는다."""
    rows = lab.get(f"{lab.base}/evaluations/{eid}/cases")
    recs = []
    for x in rows:
        v = (x.get("values") or {}).get(metric) or {}
        if v.get("status") == "scored":
            recs.append({"case_id": x["case_id"], "baseline": v["value"], "candidate": v["value"]})
    return {
        "kit": kit,
        "source": source,
        "collected_by": "scripts/studio_v6_independent_eval.py",
        "collected_at": time.strftime("%Y-%m-%d"),
        "description": f"{metric} · 후보 없음({why}) · 기준 {eid}",
        "records": recs,
        "collector": {"name": "same_as_baseline", "reason": why},
    }


def score(payload: dict[str, Any]) -> dict[str, Any]:
    from rag_studio.application import acceptance_kits

    return acceptance_kits.score(payload)


def ollama_tags() -> list[dict[str, Any]]:
    import httpx

    try:
        r = httpx.get("http://127.0.0.1:11434/api/tags", timeout=10)
        return [{"name": m["name"], "digest": m["digest"], "size": m["size"]} for m in r.json()["models"]]
    except Exception as exc:  # noqa: BLE001
        return [{"error": type(exc).__name__}]


def run_allganize(
    lab: Lab, cache: Path, p: dict[str, Any], kits: list[str], pilot: int | None, out: dict[str, Any]
) -> None:
    seed = p["seed"]
    sp = allganize_split(cache, seed)
    ok = [d for d in sp["docs"] if d["status"] == "ok"]
    lab.upload([(f"d{d['doc']:02d}.pdf", d["path"].read_bytes()) for d in ok])
    revs = lab.revisions()
    by_name = {d["name"]: f"d{d['doc']:02d}.pdf" for d in ok}
    rows: dict[str, list[dict[str, Any]]] = {"dev": [], "check": [], "test": []}
    no_text: Counter[str] = Counter()
    for q in sorted(sp["eligible"], key=lambda q: order_key(seed, q["id"])):
        doc_id, rev = revs[by_name[q["file"]]]
        gold = []
        for page in q["pages"]:
            rng = lab.page_range(rev, page)
            if rng:
                gold.append(
                    {"document_id": doc_id, "revision_id": rev, "page": page, "char_start": rng[0], "char_end": rng[1]}
                )
        if gold:
            rows[sp["split"][q["id"]]].append(q | {"gold": gold})
        else:
            no_text[sp["split"][q["id"]]] += 1  # 정답 쪽에 글자 층이 없다(사전등록: gold 없음으로 뺌)
    out["page_text_missing"] = dict(no_text)
    if pilot:
        rows = {k: v[:pilot] for k, v in rows.items()}
    source = "sample" if pilot else "independent"
    sets, infos = {}, {}
    for name, split in (("dev", "dev"), ("check", "test"), ("test", "test")):
        sets[name], info = lab.dataset(f"allganize-{name}", split, rows[name])
        infos[name] = {k: v for k, v in info.items() if k != "case_map"}
    out["datasets"] = {k: {"questions": len(rows[k]), **infos[k]} for k in rows}
    base_v = lab.version(baseline_spec(lab, p), "고정 구조(기준)", activate=True)
    metrics = ["recall", "ndcg", "mrr", "answer_overall_f1", "citation_validity"]
    t0 = time.perf_counter()
    out["evaluations"] = {}
    acceptance: dict[str, Any] = {}

    def final(cand: str | None, name: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """test 문항은 이 프로젝트에서 한 번만 쓴다: 후보가 있으면 기준과 한 쌍, 없으면 기준만."""
        if cand is None:
            b = lab.evaluate(sets["test"], base_v, "test", "answer", 5, metrics)
            out["evaluations"]["baseline_test"] = b
            return b, None
        b, c = lab.evaluate_pair(sets["test"], base_v, cand, "answer", 5, metrics)
        out["evaluations"] |= {"baseline_test": b, name: c}
        return b, c

    if {"B03", "D05"} & set(kits):
        body = {
            "dataset_id": sets["dev"],
            "final_dataset_id": sets["check"],
            "mode": "retrieve",
            "k": 5,
            "stages": RETRIEVE_STAGES,
            "cache": True,
            "seed": 42,
            "limits": {"max_candidates": 3, "max_evaluations": 24, "max_minutes": 300},
            "confirmed": True,
        }
        t1 = time.perf_counter()
        run = lab.post(f"{lab.base}/research:optimize", body)
        lab.drain()
        r = lab.get(f"{lab.base}/research/{run['id']}")
        rec = r.get("recommended_version_id")
        out["optimize"] = {
            "research_id": run["id"],
            "status": r.get("status"),
            "reason": r.get("reason"),
            "recommended_version_id": rec,
            "used_evaluations": r.get("used_evaluations"),
            "rounds": [
                {
                    "stage": x["stage"],
                    "candidates": [
                        {
                            "label": c["label"],
                            "outcome": c["outcome"],
                            "value": (c.get("metrics") or {}).get(x["primary_metric"], {}).get("value"),
                        }
                        for c in x["candidates"]
                    ],
                }
                for x in r.get("rounds") or []
            ],
            "review": (r.get("review") or {}).get("paired"),
            "seconds": round(time.perf_counter() - t1, 1),
        }
        base_test, cand_test = final(rec, "optimized_test")
        if rec and cand_test is not None:
            if "B03" in kits:
                acceptance["B03"] = collect(
                    lab, "B03", base_test["evaluation_id"], cand_test["evaluation_id"], "recall", source
                )
            if "D05" in kits:
                try:
                    lab.post(f"{lab.base}/research/{run['id']}:approve", {"confirmed": True, "accept_unreviewed": True})
                    approved = True
                except RuntimeError as exc:
                    approved, out["optimize"]["approve_error"] = False, str(exc)[:300]
                if approved:
                    lab.post(f"{lab.base}/research/{run['id']}:rollback", {"confirmed": True})
                acceptance["D05"] = collect(
                    lab,
                    "D05",
                    base_test["evaluation_id"],
                    cand_test["evaluation_id"],
                    "recall",
                    source,
                    rolled_back_research_ids=[run["id"]] if approved else [],
                )
                out["optimize"]["approved_then_rolled_back"] = approved
        else:
            for kit in {"B03", "D05"} & set(kits):
                acceptance[kit] = same_records(
                    lab, kit, base_test["evaluation_id"], "recall", source, "자동 추천이 기준 구성 유지"
                )
    if "D01" in kits:
        t1 = time.perf_counter()
        dev = lab.evaluate(sets["dev"], base_v, "dev", "answer", 5, metrics)
        diag = lab.get(f"{lab.base}/evaluations/{dev['evaluation_id']}/failure-diagnosis")
        plan = [x for x in diag.get("fix_plan") or [] if x.get("applicable")]
        plan.sort(
            key=lambda x: (-len(x.get("case_ids") or []), TAG_ORDER.index(x["tag"]) if x["tag"] in TAG_ORDER else 9)
        )
        out["diagnosis"] = {
            "dev_evaluation": dev,
            "tags": {x["tag"]: len(x.get("case_ids") or []) for x in diag.get("fix_plan") or []},
            "applicable": [x["tag"] for x in plan],
            "blockers": {
                x["tag"]: [b.get("code") for b in x.get("apply_blockers") or []] for x in diag.get("fix_plan") or []
            },
            "rerun_blocker": diag.get("rerun_blocker"),
        }
        fixed = None
        if plan and not diag.get("rerun_blocker"):
            try:
                fix = lab.post(
                    f"{lab.base}/evaluations/{dev['evaluation_id']}/failure-fix",
                    {"tag": plan[0]["tag"], "confirmed": True},
                )
                lab.drain()
                fixed = fix["version_id"]
                out["diagnosis"] |= {"chosen": plan[0]["tag"], "changes": fix["changes"]}
                after = lab.get(f"{lab.base}/evaluations/{fix['evaluation_id']}")
                out["diagnosis"]["dev_after"] = {m: (after["metrics"].get(m) or {}).get("value") for m in metrics}
            except RuntimeError as exc:
                out["diagnosis"]["fix_error"] = str(exc)[:400]
        base_test, cand = final(fixed, "failure_fix_test")
        if fixed and cand is not None:
            acceptance["D01"] = collect(lab, "D01", base_test["evaluation_id"], cand["evaluation_id"], "recall", source)
        else:
            acceptance["D01"] = same_records(
                lab, "D01", base_test["evaluation_id"], "recall", source, "적용 가능한 단일 변수 수정 없음"
            )
        out["diagnosis"]["seconds"] = round(time.perf_counter() - t1, 1)
    if "D09" in kits:
        plan = lab.post(
            f"{lab.base}/routing",
            {"question": rows["test"][0]["question"] if rows["test"] else "질문", "priority": "balanced"},
        )
        m = plan.get("model") or {}
        out["routing_smoke"] = {
            "tier": m.get("tier"),
            "model": m.get("model"),
            "high_model": (m.get("upgrade") or {}).get("model"),
            # 2026-12-30까지는 없는 키(model.blockers·model.high)를 적어 늘 null이었다.
            # 막는 이유는 upgrade.blockers, 고른 이유는 reasons다.
            "reasons": [r.get("code") for r in m.get("reasons") or [] if isinstance(r, dict)],
            "upgrade_blockers": (m.get("upgrade") or {}).get("blockers"),
            "note": "외부 고성능 모델 기준이 없어 D09 비용 판정은 키가 필요한 검증으로 남김(인수 기록 아님)",
        }
    out["kit_seconds"] = round(time.perf_counter() - t0, 1)
    out["acceptance"] = {k: {"payload": v, "score": score(v)} for k, v in acceptance.items()}


def run_multihop(
    lab: Lab, cache: Path, p: dict[str, Any], kits: list[str], pilot: int | None, out: dict[str, Any]
) -> None:
    corpus, rows, info = multihop_rows(cache, p["seed"], 60)
    if pilot:
        rows = rows[:pilot]
    source = "sample" if pilot else "independent"
    lab.upload([(f"mh{i:03d}.txt", (a["title"] + "\n\n" + a["body"]).encode()) for i, a in enumerate(corpus)])
    data = [r | {"quotes": [{"doc": f"mh{g['doc']:03d}.txt", "quote": g["quote"]} for g in r["facts"]]} for r in rows]
    did, dinfo = lab.dataset("multihop-test", "test", data)
    out["datasets"] = {
        "test": {"questions": len(rows), **{k: v for k, v in dinfo.items() if k != "case_map"}},
        "info": info,
    }
    base_spec = baseline_spec(lab, p)
    base_v = lab.version(base_spec, "고정 구조(기준)", activate=True)
    acceptance: dict[str, Any] = {}
    metrics = ["recall", "ndcg", "answer_overall_f1", "key_fact_recall", "citation_validity"]
    out["evaluations"] = {}
    if "C05" in kits:
        keep_spec = copy.deepcopy(base_spec)
        for n in keep_spec["nodes"]:
            if n["type"] == "answer.llm":
                n["params"]["context_keep"] = 0.6
            elif MECHANICS["only"] and n["type"] == "answer.extractive":
                n["params"]["evidence_k"] = 3  # 흐름 확인용(추출형에는 문맥 예산이 없다)
        keep_v = lab.version(keep_spec, "문맥 줄이기 0.6")
        a, b = lab.evaluate_pair(did, base_v, keep_v, "answer", 5, metrics)
        out["evaluations"] |= {"baseline_test": a, "context_keep_test": b}
        acceptance["C05"] = collect(lab, "C05", a["evaluation_id"], b["evaluation_id"], "answer_overall_f1", source)
    limit = min(40, len(rows))
    g = p["models"]["generator"]
    for kit in ("C04", "C02"):
        if kit in kits and limit:
            t1 = time.perf_counter()
            acceptance[kit] = lab.post(
                f"{lab.base}/agent:compare",
                {
                    "kit": kit,
                    "dataset_id": did,
                    "limit": limit,
                    "provider_id": "ollama",
                    "model": g["model"],
                    "source": source,
                    "collected_by": "scripts/studio_v6_independent_eval.py",
                },
            )
            out[f"{kit}_seconds"] = round(time.perf_counter() - t1, 1)
    out["acceptance"] = {k: {"payload": v, "score": score(v)} for k, v in acceptance.items()}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--cache", type=Path, required=True)
    f.add_argument("--set", choices=("allganize", "multihop"), required=True)
    a = sub.add_parser("audit")
    a.add_argument("--cache", type=Path, required=True)
    a.add_argument("--dev-file", type=Path, action="append", default=[], help="KorQuAD·SQuAD 형식 개발 자료")
    a.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("run")
    r.add_argument("--cache", type=Path, required=True)
    r.add_argument("--set", choices=("allganize", "multihop"), required=True)
    r.add_argument("--kits", required=True, help="쉼표로: B03,D05,D01,D09 또는 C05,C04,C02")
    r.add_argument("--phase", choices=("pilot", "full"), required=True)
    r.add_argument("--models", type=Path, help="로컬 임베딩·재순위 모델 폴더")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--mechanics-only", action="store_true", help="생성 모델 없이 흐름만 확인(근거 아님, pilot만)")
    args = ap.parse_args()
    if args.cmd == "fetch":
        meta = fetch_hf(args.set, args.cache)
        print(json.dumps(meta, ensure_ascii=False))
        if args.set == "allganize":
            man = fetch_allganize_pdfs(args.cache)
            print("PDF", dict(Counter(m["status"] for m in man)))
        return
    if args.cmd == "audit":
        rep = audit(args.cache, args.dev_file)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(rep, ensure_ascii=False, indent=1)[:4000])
        return
    import studio_research_agent as base

    from rag_studio.application import pipelines

    p, digest = prereg()
    kits = [k.strip() for k in args.kits.split(",") if k.strip()]
    allowed = {"allganize": ({"B03", "D05", "D09"}, {"D01"}), "multihop": ({"C05", "C04", "C02"},)}[args.set]
    if not any(set(kits) <= g for g in allowed):
        raise SystemExit(f"한 프로젝트에서 test 문항은 한 번만 써요. 이 묶음으로 나눠 실행하세요: {allowed}")
    pilot = p["pilot"]["questions"] if args.phase == "pilot" else None
    if args.mechanics_only:
        if args.phase != "pilot":
            raise SystemExit("--mechanics-only는 pilot에서만 써요")
        MECHANICS["only"] = True
    out: dict[str, Any] = {
        "preregistration": {"id": p["id"], "sha256": digest},
        "phase": args.phase,
        "mechanics_only": args.mechanics_only,
        "set": args.set,
        "kits": kits,
        "environment": {"platform": platform.platform(), "python": sys.version.split()[0], "cpu": platform.machine()},
        "git_commit": subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
        ).stdout.strip(),
        "ollama_models": ollama_tags(),
    }
    base.guard_network()
    t0 = time.perf_counter()
    status = "completed"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        lab = Lab(Path(tmp), "ko" if args.set == "allganize" else "en")
        if args.models:
            pipelines.configure_models(args.models)
        try:
            (run_allganize if args.set == "allganize" else run_multihop)(lab, args.cache, p, kits, pilot, out)
        except Exception as exc:  # noqa: BLE001 — 실패도 결과 파일에 남긴다
            status = f"error: {type(exc).__name__}: {str(exc)[:600]}"
        out["timings"] = lab.times
    out["status"] = status
    out["seconds"] = round(time.perf_counter() - t0, 1)
    out["external_connections_blocked"] = list(base.BLOCKED)
    out["peak_rss_mib"] = base.peak_mib()
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.set}-{args.phase}-{'-'.join(kits)}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8"
    )
    for kit, v in (out.get("acceptance") or {}).items():
        (args.out / "acceptance").mkdir(exist_ok=True)
        (args.out / "acceptance" / f"{kit}.json").write_text(
            json.dumps(v["payload"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        print(kit, json.dumps(v["score"], ensure_ascii=False))
    print(
        "상태",
        status,
        "· 걸린 시간",
        out["seconds"],
        "s · 최대 메모리",
        out["peak_rss_mib"],
        "MiB · 외부 연결 시도",
        len(base.BLOCKED),
    )
    if status != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
