"""로컬 프로젝트 이동·백업. ZIP은 검증 후에만 읽고 기존 프로젝트를 덮어쓰지 않는다."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import tempfile
import zipfile
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, Integer, Table, select
from sqlalchemy.orm import Session

from ..domain.schemas import PipelineSpec
from ..errors import DomainError, NotFoundError
from ..runtime import semantic_graph
from ..runtime.chunking import ChunkConfig
from ..runtime.dense import index_from_bytes, index_to_bytes
from ..secret_patterns import PATTERNS
from ..storage.db import Base, Database
from ..storage.files import BlobFileStore, FileStore, LocalFileStore, StorageError, project_key
from . import jobs, model_library, optional_models, projects, snapshots

MAX_ARCHIVE = 256 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024
EXCLUDED = {"usage_records", "budget_reservations", "exports"}
# 나중에 추가한 표. 그 전에 만든 백업에는 없으므로 빈 표로 읽는다.
ADDED_TABLES = (
    "product_contracts",
    "research_runs",
    "research_steps",
    "source_feeds",
    "source_items",
    "source_changes",
    "source_intakes",
    "adoption_events",
    "purpose_sessions",
    "tool_runs",
    "human_studies",
    "human_responses",
)
SAFE_FILE = re.compile(
    r"^(?:project\.json|sources/[\w-]+/[\w-]+\.(?:pdf|docx|txt|md|csv|json|xlsx|png|jpg|jpeg)"
    r"|assessment-originals/[0-9a-f]{64}"
    r"|parsed/[\w-]+/(?:text\.txt|blocks\.json)"
    r"|indexes/[\w-]+/(?:corpus\.json|[\w-]+\.(?:bm25\.json|sparse\.json|dense\.npz|graph\.json))"
    r"|semantic-graphs/[\w-]+\.json)$"
)
TEXT_KEYS = {
    "text",
    "question",
    "answer",
    "name",
    "note",
    "message",
    "reference_answer",
    "failure_reason",
    "external_id",
    "purpose",
    "users",
    "materials",
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _default(value: Any) -> Any:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    raise TypeError(type(value).__name__)


def encode(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_default).encode()


def tables() -> list[Table]:
    return [
        t
        for t in Base.metadata.sorted_tables
        if (t.name == "projects" or "project_id" in t.c) and t.name not in EXCLUDED
    ]


def rows_of(s: Session, pid: str) -> dict[str, list[dict[str, Any]]]:
    projects.get_project(s, pid, include_deleted=True)
    if projects.has_running_jobs(s, pid):
        raise DomainError("PROJECT_BUSY", "작업이 끝난 뒤 백업해 주세요", status_code=423)
    result = {}
    for t in tables():
        scope = t.c.id if t.name == "projects" else t.c.project_id
        result[t.name] = [
            dict(row) for row in s.execute(select(t).where(scope == pid).order_by(*t.primary_key.columns)).mappings()
        ]
    return result


def capture(s: Session, store: FileStore, pid: str) -> bytes:
    rows = rows_of(s, pid)
    if any(h.get("status") == "running" for d in rows["datasets"] for h in (d.get("generation_history") or [])):
        raise DomainError("PROJECT_BUSY", "AI 문항 호출을 끝내거나 복구한 뒤 백업해 주세요", status_code=423)
    raw = encode(rows)
    if any(p.search(raw.decode()) for p in PATTERNS.values()):
        raise DomainError("ARCHIVE_SECRET", "프로젝트 메타데이터에서 비밀값 패턴을 찾았어요. 제거 후 백업하세요")
    entries = {"rows.json": raw}
    total = len(raw)
    skipped = []
    for rel in store.list(pid):
        if not SAFE_FILE.fullmatch(rel):
            skipped.append(rel)  # 다시 만들 수 있는 캐시 등. 무엇을 뺐는지 manifest에 남긴다
            continue
        data = store.get(pid, rel)
        total += len(data)
        if total > MAX_EXPANDED:
            raise DomainError("ARCHIVE_SIZE", "프로젝트가 로컬 이동 용량 상한을 넘어요", status_code=413)
        entries["files/" + rel] = data
    for rev in rows["document_revisions"]:
        rel = rev["storage_key"].split("/", 2)[-1]
        data = entries.get("files/" + rel)
        if data is None or sha(data) != rev["sha256"]:
            raise DomainError("ARCHIVE_SOURCE_HASH", "원문 파일이 없거나 해시가 일치하지 않아요", status_code=409)
    try:
        validate_contents(rows, {n[6:]: v for n, v in entries.items() if n.startswith("files/")})
    except (ValueError, KeyError, TypeError) as e:
        raise DomainError("ARCHIVE_CONTENT", "스냅샷 또는 색인 파일이 불완전해요", status_code=409) from e
    if encode(rows_of(s, pid)) != raw:
        raise DomainError("ARCHIVE_CHANGED", "백업 도중 프로젝트가 변경됐어요. 다시 시도하세요", status_code=409)
    manifest = {
        "format": 1,
        "project_id": pid,
        "project_name": rows["projects"][0]["name"],
        "created_at": datetime.now(UTC).isoformat(),
        "files": {k: sha(v) for k, v in entries.items()},
        "skipped": sorted(skipped),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", encode(manifest))
        for name, data in entries.items():
            z.writestr(name, data)
    result = buf.getvalue()
    if len(result) > MAX_ARCHIVE:
        raise DomainError("ARCHIVE_SIZE", "압축 파일이 256MiB를 넘어요", status_code=413)
    return result


def validate_contents(rows: dict[str, list[dict[str, Any]]], files: dict[str, bytes]) -> None:
    for dataset in rows["datasets"]:
        manifest = dataset.get("import_manifest") or {}
        path = manifest.get("source_path")
        if path is not None and (path not in files or sha(files[path]) != manifest.get("source_sha256")):
            raise ValueError("assessment original hash")
    revisions = {r["id"]: r for r in rows["document_revisions"]}
    documents = {r["id"] for r in rows["documents"]}
    for rev in revisions.values():
        if rev["parse_status"] not in ("parsed", "needs_ocr"):
            continue
        prefix = f"parsed/{rev['id']}/"
        if any(prefix + name not in files for name in ("text.txt", "blocks.json")):
            raise ValueError("missing parsed artifact")
        text = files[prefix + "text.txt"].decode("utf-8")
        blocks = json.loads(files[prefix + "blocks.json"])
        if not isinstance(blocks, list) or len(blocks) != rev["block_count"] or len(text) != rev["char_count"]:
            raise ValueError("parsed artifact count")
        for block in blocks:
            loc = block["locator"]
            start, end = loc["char_start"], loc["char_end"]
            if (
                loc["document_id"] != rev["document_id"]
                or loc["revision_id"] != rev["id"]
                or loc.get("page") != block.get("page")
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start <= end <= len(text)
                or text[start:end] != block["text"]
            ):
                raise ValueError("block source span")
    chunks = rows["chunks"]
    for c in chunks:
        if c["document_id"] not in documents or revisions[c["revision_id"]]["document_id"] != c["document_id"]:
            raise ValueError("chunk scope")
        if sha(c["text"].encode()) != c["content_hash"]:
            raise ValueError("chunk hash")
        text = files[f"parsed/{c['revision_id']}/text.txt"].decode("utf-8")
        start, end = c["char_start"], c["char_end"]
        if not 0 <= start <= end <= len(text) or text[start:end] != c["text"]:
            raise ValueError("chunk source span")
    for sn in rows["snapshots"]:
        cfg = ChunkConfig(**sn["chunk_config"])
        if cfg.hash() != sn["chunk_config_hash"]:
            raise ValueError("chunk config")
        entries = []
        provenance = []
        count = 0
        for rid in sn["revision_ids"]:
            matching = sorted(
                (c for c in chunks if c["revision_id"] == rid and c["config_hash"] == cfg.hash()),
                key=lambda c: c["seq"],
            )
            count += len(matching)
            rev = revisions[rid]
            entries.append((rev["sha256"], [c["content_hash"] for c in matching]))
            if sn.get("provenance_hash") is not None:
                prefix = f"parsed/{rid}/"
                provenance.append(
                    snapshots.revision_provenance(
                        rev["sha256"],
                        rev["parser"],
                        rev["parse_options"] or {},
                        files[prefix + "text.txt"].decode("utf-8"),
                        json.loads(files[prefix + "blocks.json"]),
                        matching,
                    )
                )
        if (
            sn.get("provenance_hash") is not None
            and snapshots.provenance_hash(provenance, cfg.hash()) != sn["provenance_hash"]
        ):
            raise ValueError("snapshot provenance")
        if count != sn["chunk_count"] or snapshots.snapshot_hash(entries, cfg.hash()) != sn["content_hash"]:
            raise ValueError("snapshot hash")
    snapshot_ids = {sn["id"] for sn in rows["snapshots"]}
    for idx in rows["indexes"]:
        if idx["snapshot_id"] not in snapshot_ids:
            raise ValueError("index scope")
        if idx["status"] not in ("ready", "model_missing"):
            continue
        prefix = f"indexes/{idx['id']}/"
        required = [prefix + "corpus.json"]
        for m in idx["models"]:
            extension = {"bm25": "bm25.json", "sparse": "sparse.json", "dense": "dense.npz", "graph": "graph.json"}[
                m["kind"]
            ]
            required.append(prefix + m["node"] + "." + extension)
        if any(name not in files for name in required):
            raise ValueError("missing index artifact")


def read(raw: bytes) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]], dict[str, bytes]]:
    if len(raw) > MAX_ARCHIVE:
        raise DomainError("ARCHIVE_SIZE", "압축 파일이 256MiB를 넘어요", status_code=413)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            if len(names) != len(set(names)) or sum(i.file_size for i in infos) > MAX_EXPANDED:
                raise ValueError("size")
            if any(
                n not in ("manifest.json", "rows.json") and not (n.startswith("files/") and SAFE_FILE.fullmatch(n[6:]))
                for n in names
            ):
                raise ValueError("path")
            m = json.loads(z.read("manifest.json"))
            if m["format"] != 1 or set(m["files"]) != set(names) - {"manifest.json"}:
                raise ValueError("manifest")
            data = {n: z.read(n) for n in m["files"]}
            if any(sha(v) != m["files"][k] for k, v in data.items()):
                raise ValueError("hash")
        raw_rows = data.pop("rows.json")
        if any(p.search(raw_rows.decode()) for p in PATTERNS.values()):
            raise ValueError("secret")
        rows = json.loads(raw_rows)
        for name in ADDED_TABLES:
            rows.setdefault(name, [])
        if set(rows) != {t.name for t in tables()}:
            raise ValueError("schema")
        pid = m["project_id"]
        project_key(pid, "project.json")
        if len(rows["projects"]) != 1 or rows["projects"][0]["id"] != pid:
            raise ValueError("project")
        # 전체 열 및 실제 FK가 패키지 내부에만 존재하는지 확인한다.
        for t in tables():
            for row in rows[t.name]:
                # format 1 이전 백업은 새 선택 필드만 기본값으로 복원한다.
                if t.name == "datasets":
                    row.setdefault("split_policy", "internal")
                    row.setdefault("generation_history", [])
                    row.setdefault("import_manifest", None)
                elif t.name == "snapshots":
                    row.setdefault("provenance_hash", None)
                elif t.name == "eval_cases":
                    row.setdefault("external_id", None)
                    row.setdefault("source_split", None)
                    row.setdefault("answer_only", False)
                if set(row) != set(t.c.keys()) or row.get("project_id", pid) != pid:
                    raise ValueError("row")
                for col in t.c:
                    for fk in col.foreign_keys:
                        value = row[col.name]
                        if value is not None and not any(
                            ref[fk.column.name] == value for ref in rows[fk.column.table.name]
                        ):
                            raise ValueError("foreign key")
        if any(r["status"] not in jobs.TERMINAL for r in rows["jobs"]):
            raise ValueError("running")
        files = {n[6:]: v for n, v in data.items()}
        for rev in rows["document_revisions"]:
            key = rev["storage_key"]
            if not key.startswith(f"projects/{pid}/"):
                raise ValueError("source scope")
            if sha(files[key.split("/", 2)[2]]) != rev["sha256"]:
                raise ValueError("source hash")
        validate_contents(rows, files)
        return m, rows, files
    except (
        zipfile.BadZipFile,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        StorageError,
    ) as e:
        raise DomainError("ARCHIVE_INVALID", "파일 형식·해시·프로젝트 참조를 확인하지 못했어요", status_code=422) from e


def _remap(value: Any, mapping: dict[str, str], key: str = "") -> Any:
    if key == "import_manifest":
        return value
    if isinstance(value, str):
        if key in TEXT_KEYS:
            return value
        if value in mapping:
            return mapping[value]
        if value.startswith("d:") and value[2:] in mapping:
            return "d:" + mapping[value[2:]]
        if key in ("storage_key", "partial_ref"):
            return _path(value, mapping)
        return value
    if isinstance(value, list):
        return [_remap(v, mapping, key) for v in value]
    if isinstance(value, dict):
        return {mapping.get(k, k): _remap(v, mapping, k) for k, v in value.items()}
    return value


def _path(path: str, mapping: dict[str, str]) -> str:
    def part(p: str) -> str:
        stem, dot, ext = p.partition(".")
        return mapping.get(stem, stem) + dot + ext

    return "/".join(part(p) for p in path.split("/"))


def _rewrite(rows: dict[str, list[dict[str, Any]]], mapping: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
    rewritten = _remap(rows, mapping)
    hashes = {}
    for table, spec_key in (("pipeline_versions", "spec"), ("indexes", "offline_spec")):
        for old, new in zip(rows[table], rewritten[table], strict=True):
            spec = PipelineSpec.model_validate(new[spec_key])
            hashes[old["offline_hash"]] = spec.config_hash("offline")
            if table == "pipeline_versions":
                hashes[old["config_hash"]] = spec.config_hash()
    rewritten = _remap(rewritten, hashes)
    for row in rewritten["projects"]:
        # 비용 원장은 복제하지 않으며 신규 실행은 명시적 한도 설정이 필요하다.
        row["budget_limit"] = 0.0
        row["deleted_at"] = None
        row["archived_at"] = None
        row["status"] = "active"
    for row in rewritten["jobs"]:
        row["params"]["imported_history"] = True
    for row in rewritten["research_runs"]:
        if row["status"] == "running":  # 멈춘 연구를 다른 프로젝트에서 이어서 하지 않는다
            row["status"] = "cancelled"
            row["state"] = {**row["state"], "reason": "가져온 이력이에요. 새 연구를 시작하세요", "pending_step": None}
    for row in rewritten["tool_runs"]:
        if row["status"] in ("queued", "running"):
            row["status"] = "cancelled"
    for row in rewritten["evaluations"]:
        row["preflight"]["budget_scope_version"] = None
    for row in rewritten["external_connections"]:
        if row["config"].get("kind") == "program":  # 다른 컴퓨터의 명령이다. 다시 확인해야 평가할 수 있다
            row["capability"], row["tested_at"] = None, None
    for row in rewritten["source_feeds"]:
        row["status"] = "disconnected"  # 가져온 컴퓨터에서 사용자가 다시 연결해야 밖의 자료를 읽는다
    return rewritten


def import_project(db: Database, store: FileStore, raw: bytes, session: Session | None = None) -> dict[str, Any]:
    m, rows, files = read(raw)
    old_pid = m["project_id"]
    pid = projects.new_project_id()
    mapping = {old_pid: pid}
    for t in tables():
        if "id" in t.c and not isinstance(t.c.id.type, Integer):
            for row in rows[t.name]:
                old = row["id"]
                if not isinstance(old, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", old):
                    raise DomainError("ARCHIVE_INVALID", "잘못된 레코드 ID예요", status_code=422)
                if t.name != "projects":
                    if old in mapping:
                        raise DomainError("ARCHIVE_INVALID", "중복 레코드 ID예요", status_code=422)
                    mapping[old] = jobs.new_id(old.split("_", 1)[0][:10])
                    if t.name == "chunks" and re.fullmatch(r"chk_[0-9a-f]{24}", old):
                        # 점수가 같은 조각의 순서를 정하는 앞부분은 지킨다. 그래야 가져온 뒤에도 순위가 같다.
                        mapping[old] = old[:20] + jobs.new_id("x")[2:10]
    dest = store.root / "projects" / pid if isinstance(store, LocalFileStore) else None
    installed = False
    uploaded: list[str] = []
    try:
        rewritten = _rewrite(rows, mapping)
        model_root = store.root / "models" if isinstance(store, LocalFileStore) else model_library.bundled_root()
        local_model = model_library.installed(model_root, verify=True)
        for idx in rewritten["indexes"]:
            usable = optional_models.embedding_status(model_root, idx["models"])
            if usable is not None and idx["status"] in ("ready", "model_missing"):
                idx["status"] = "ready" if usable else "model_missing"
                if not usable:
                    continue
            models = [x for x in idx["models"] if x.get("model_id") == model_library.MODEL_ID]
            legacy = any(x.get("model_id") == model_library.LEGACY_MODEL_ID for x in idx["models"])
            if legacy and idx["status"] in ("ready", "model_missing"):
                idx["status"] = "model_missing"
                continue
            if (
                idx["status"] in ("ready", "model_missing")
                and models
                and (not local_model or any(x.get("revision") != local_model["revision"] for x in models))
            ):
                idx["status"] = "model_missing"
            elif idx["status"] == "model_missing" and models and local_model:
                idx["status"] = "ready"
        if dest is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent if dest else None, prefix=".restore-") as temp:
            stage = Path(temp) / "project"
            stage.mkdir()
            chunk_ids = {row["id"] for row in rows["chunks"]}
            index_ids = {row["id"] for row in rows["indexes"]}
            revision_ids = {row["id"] for row in rows["document_revisions"]}
            document_ids = {row["id"] for row in rows["documents"]}
            snapshot_ids = {row["id"] for row in rows["snapshots"]}
            for rel, data in files.items():
                parts = rel.split("/")
                if parts[0] == "indexes" and parts[1] not in index_ids:
                    raise ValueError("unknown index")
                if parts[0] == "parsed" and parts[1] not in revision_ids:
                    raise ValueError("unknown revision")
                if parts[0] == "sources" and (
                    parts[1] not in document_ids or parts[2].split(".")[0] not in revision_ids
                ):
                    raise ValueError("unknown source")
                new_rel = _path(rel, mapping)
                if rel == "project.json":
                    data = encode({"id": pid, "schema_version": 1})
                elif rel.startswith("parsed/") and rel.endswith("/blocks.json"):
                    data = encode(_remap(json.loads(data), mapping))
                elif rel.startswith("semantic-graphs/"):
                    if parts[1].removesuffix(".json") not in snapshot_ids:
                        raise ValueError("unknown snapshot")
                    graph = json.loads(data)
                    if not set(graph["chunk_ids"]) <= chunk_ids or any(
                        e["chunk_id"] not in chunk_ids for e in graph["edges"]
                    ):
                        raise ValueError("foreign semantic graph")
                    graph = _remap(graph, mapping)
                    for edge in graph["edges"]:  # 관계 ID는 청크 ID로 만들므로 새 ID에 맞춰 다시 계산한다
                        edge["id"] = semantic_graph.edge_id(edge)
                    data = encode(graph)
                elif rel.startswith("indexes/") and rel.endswith(".dense.npz"):
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        if sum(i.file_size for i in z.infolist()) > MAX_EXPANDED:
                            raise ValueError("dense size")
                    index = index_from_bytes(data)
                    if not set(index.ids) <= chunk_ids:
                        raise ValueError("foreign chunk")
                    index.ids = [mapping[i] for i in index.ids]
                    data = index_to_bytes(index)
                elif rel.startswith("indexes/") and rel.endswith(".json"):
                    obj = json.loads(data)
                    if rel.endswith("corpus.json"):
                        if any(
                            c["id"] not in chunk_ids
                            or c.get("meta", {}).get("document_id") not in document_ids
                            or c.get("meta", {}).get("revision_id") not in revision_ids
                            for c in obj
                        ):
                            raise ValueError("foreign corpus")
                    elif rel.endswith(".graph.json"):
                        if any(
                            cid not in chunk_ids or edge["source"] != cid or edge["target"] not in chunk_ids
                            for cid, links in obj["edges"].items()
                            for edge in links
                        ):
                            raise ValueError("foreign graph")
                    elif not set(obj["doc_ids"]) <= chunk_ids:
                        raise ValueError("foreign index")
                    data = encode(_remap(obj, mapping))
                target = stage / new_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            with db.session() if session is None else nullcontext(session) as s:
                # 선언되지 않은 참조가 기존 타 프로젝트의 레코드를 가리키면 가져오지 않는다.
                foreign_ids = set()
                for t in tables():
                    if "id" in t.c and not isinstance(t.c.id.type, Integer):
                        foreign_ids.update(s.scalars(select(t.c.id)))
                foreign_ids -= set(mapping)

                def check_refs(v: Any, key: str = "") -> None:
                    if key in TEXT_KEYS:
                        return
                    if isinstance(v, str) and (
                        v in foreign_ids
                        or (key in ("storage_key", "partial_ref") and foreign_ids.intersection(v.split("/")))
                    ):
                        raise ValueError("cross-project reference")
                    if isinstance(v, list):
                        for item in v:
                            check_refs(item, key)
                    if isinstance(v, dict):
                        for k, item in v.items():
                            check_refs(item, k)

                check_refs(rewritten)
                # 이미 존재하는 다른 프로젝트의 ID를 참조하지 않도록 모든 PK를 새로 발급했다.
                for t in tables():
                    for row in rewritten[t.name]:
                        for col in t.c:
                            if isinstance(col.type, DateTime) and row[col.name] is not None:
                                row[col.name] = datetime.fromisoformat(row[col.name])
                            if col.primary_key and col.autoincrement is True and isinstance(col.type, Integer):
                                row.pop(col.name)
                        s.execute(t.insert().values(**row))
                if dest is not None:
                    if dest.exists():
                        raise ValueError("destination")
                    stage.rename(dest)
                    installed = True
                else:
                    for path in sorted(stage.rglob("*")):
                        if path.is_file():
                            rel = path.relative_to(stage).as_posix()
                            uploaded.append(rel)
                            store.put(pid, rel, path.read_bytes())
                    if isinstance(store, BlobFileStore):
                        from ..storage import pg_vectors

                        for idx in rewritten["indexes"]:
                            if idx["status"] in ("ready", "model_missing"):
                                pg_vectors.populate(s, store, pid, idx["id"], idx["models"])
        return {"project_id": pid, "source_project_id": old_pid, "archive_sha256": sha(raw)}
    except Exception as e:
        if installed and dest is not None:
            shutil.rmtree(dest, ignore_errors=True)
        for rel in uploaded:
            try:
                store.delete(pid, rel)
            except Exception:
                # DB 프로젝트는 롤백된다. 삭제 실패 파일은 다음 운영 점검에서 처리한다.
                continue
        if isinstance(e, DomainError):
            raise
        raise DomainError(
            "ARCHIVE_IMPORT_FAILED", "프로젝트를 가져오지 못했어요. 기존 자료는 유지돼요", status_code=422
        ) from e


def backup(s: Session, store: LocalFileStore, pid: str) -> dict[str, Any]:
    raw = capture(s, store, pid)
    manifest, _, _ = read(raw)
    root = store.root / "backups"
    root.mkdir(parents=True, exist_ok=True)
    bid = jobs.new_id("bak")
    path = root / f"{bid}.rsproj"
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
        tmp = Path(f.name)
        f.write(raw)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return {
        "id": bid,
        "project_id": pid,
        "project_name": manifest["project_name"],
        "created_at": manifest["created_at"],
        "size": len(raw),
        "sha256": sha(raw),
    }


def backup_path(store: LocalFileStore, bid: str) -> Path:
    if not re.fullmatch(r"bak_[0-9a-f]{12}", bid):
        raise NotFoundError("백업")
    p = store.root / "backups" / f"{bid}.rsproj"
    if not p.is_file():
        raise NotFoundError("백업")
    return p


def list_backups(store: LocalFileStore) -> list[dict[str, Any]]:
    out = []
    for p in sorted((store.root / "backups").glob("bak_*.rsproj"), reverse=True):
        try:
            raw = p.read_bytes()
            m, _, _ = read(raw)
            out.append(
                {
                    "id": p.stem,
                    "project_id": m["project_id"],
                    "project_name": m["project_name"],
                    "created_at": m["created_at"],
                    "size": len(raw),
                    "sha256": sha(raw),
                }
            )
        except DomainError:
            out.append(
                {
                    "id": p.stem,
                    "project_id": None,
                    "project_name": "손상된 백업",
                    "created_at": None,
                    "size": p.stat().st_size,
                    "sha256": None,
                }
            )
    return sorted(out, key=lambda x: x["created_at"] or "", reverse=True)
