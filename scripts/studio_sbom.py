"""배포물의 부품 목록(SBOM, CycloneDX 1.6)과 라이선스 검사. 인터넷을 쓰지 않는다.

파이썬은 uv.lock에서 실제로 설치되는 것(개발 도구 제외)을, 화면은 pnpm이 설치한 실행용 패키지를 적는다.
AGPL·GPL·SSPL처럼 배포할 수 없는 라이선스가 있거나 라이선스를 확인하지 못한 부품이 있으면 종료 코드 1로 끝난다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BLOCKED = re.compile(r"\b(AGPL|SSPL|(?<!L)GPL)|Affero|(?<!Lesser )(?<!Library )General Public|Server Side Public", re.I)
UNKNOWN = re.compile(r"^(unknown|unlicensed|none|see license.*|)$", re.I)
CLASSIFIER = "License :: OSI Approved :: "


def license_of(name: str) -> tuple[str | None, str]:
    try:
        info = metadata.metadata(name)
    except metadata.PackageNotFoundError:
        return None, "이 컴퓨터에 설치되지 않음(다른 운영체제용)"
    if text := info.get("License-Expression"):
        return text, "License-Expression"
    found = [c.removeprefix(CLASSIFIER) for c in info.get_all("Classifier") or [] if c.startswith(CLASSIFIER)]
    if found:
        return " AND ".join(found), "Classifier"
    text = (info.get("License") or "").strip()
    return (text.splitlines()[0][:80], "License") if text else (None, "적혀 있지 않음")


def python_parts() -> list[dict[str, Any]]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    hashes = {
        (p["name"], p.get("version")): (p.get("sdist") or next(iter(p.get("wheels", [])), {})).get("hash")
        for p in lock["package"]
    }
    text = subprocess.run(
        ["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes", "--format", "requirements-txt"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    out = []
    for name, version, marker in re.findall(r"^([\w.\-]+)==([^\s;]+)(?:\s*;\s*(.*))?$", text, re.M):
        license_id, source = license_of(name)
        out.append(
            {
                "ecosystem": "pypi",
                "name": name,
                "version": version,
                "license": license_id,
                "source": source,
                "hash": hashes.get((name, version)),
                "marker": marker or None,
            }
        )
    return out


def frontend_parts() -> list[dict[str, Any]]:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise SystemExit("pnpm이 필요해요")
    ran = subprocess.run(
        [pnpm, "licenses", "list", "--prod", "--json"],
        cwd=ROOT / "frontend",
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return [
        {"ecosystem": "npm", "name": p["name"], "version": v, "license": p.get("license"), "source": "package.json"}
        for rows in json.loads(ran.stdout).values()
        for p in rows
        for v in p["versions"]
    ]


def cyclonedx(parts: list[dict[str, Any]]) -> dict[str, Any]:
    components = []
    for p in parts:
        name = p["name"].replace("@", "%40") if p["ecosystem"] == "npm" else p["name"]
        c: dict[str, Any] = {
            "type": "library",
            "name": p["name"],
            "version": p["version"],
            "purl": f"pkg:{p['ecosystem']}/{name}@{p['version']}",
        }
        c["bom-ref"] = c["purl"]
        if p["license"]:
            c["licenses"] = [{"license": {"name": p["license"]}}]
        if p.get("hash"):
            c["hashes"] = [{"alg": "SHA-256", "content": p["hash"].removeprefix("sha256:")}]
        components.append(c)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {"type": "application", "name": "rag-studio", "licenses": [{"license": {"id": "MIT"}}]}
        },
        "components": components,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    parts = sorted([*python_parts(), *frontend_parts()], key=lambda x: (x["ecosystem"], x["name"], x["version"]))
    for x in parts:
        if x["license"] and UNKNOWN.match(x["license"].strip()):
            x["license"] = None
    bom = json.dumps(cyclonedx(parts), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(bom, encoding="utf-8")
    blocked = [f"{x['name']} {x['license']}" for x in parts if x["license"] and BLOCKED.search(x["license"])]
    unknown = [f"{x['name']} ({x['source']})" for x in parts if not x["license"] and not x.get("marker")]
    elsewhere = [x["name"] for x in parts if not x["license"] and x.get("marker")]
    report = {
        "components": len(parts),
        "python": sum(x["ecosystem"] == "pypi" for x in parts),
        "frontend": sum(x["ecosystem"] == "npm" for x in parts),
        "blocked": blocked,
        "unknown": unknown,
        "not_installed_here": elsewhere,
        "sbom_sha256": hashlib.sha256(bom.encode()).hexdigest(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=1))
    if blocked or unknown:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
