"""영어 화면의 오류 글이 백엔드의 한국어 글과 어긋나지 않는지 코드를 읽어 확인한다.

한 오류 코드가 여러 뜻으로 쓰이므로, 뜻이 둘 이상이거나 값이 들어가는 글은 글마다 영어가 있어야 한다.
"""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CODE = re.compile(r"[A-Z][A-Z0-9]+(_[A-Z0-9]+)+")
HANGUL = re.compile("[가-힣]")


def _text(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        return None if left is None and right is None else (left or "{}") + (right or "{}")
    return None


def backend_messages() -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)

    def add(code: str | None, message: str | None) -> None:
        if code and message and CODE.fullmatch(code) and HANGUL.search(message):
            found[code].add(message.strip())

    for path in (ROOT / "backend/src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                values = [_text(x) for x in node.args] + [_text(k.value) for k in node.keywords]
                for code, message in zip(values, values[1:], strict=False):
                    add(code, message)
            elif isinstance(node, ast.Tuple) and len(node.elts) >= 2:
                add(_text(node.elts[0]), _text(node.elts[1]))
            elif isinstance(node, ast.Dict):
                pairs = {_text(k): _text(v) for k, v in zip(node.keys, node.values, strict=True)}
                add(pairs.get("code"), pairs.get("message"))
    return found


def catalog(name: str) -> str:
    return (ROOT / "frontend/src/i18n" / name).read_text(encoding="utf-8")


def test_every_backend_error_has_its_own_english():
    entry = re.compile(r'^  ("(?:[^"\\]|\\.)*"): "', re.M)
    english = {json.loads(key) for name in ("errors-en.ts", "server-en.ts") for key in entry.findall(catalog(name))}
    codes = set(re.findall(r"^  ([A-Z][A-Z0-9_]+): \"", catalog("server-en.ts"), re.M))
    messages = backend_messages()
    assert len(messages) > 300
    missing = [
        (code, text)
        for code, texts in sorted(messages.items())
        for text in sorted(texts)
        if text not in english and (code not in codes or len(texts) > 1 or "{}" in text)
    ]
    assert missing == []
