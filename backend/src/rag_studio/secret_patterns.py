"""비밀값·금지 파일 패턴(CLAUDE.md 절대 규칙 8). 표준 라이브러리만 쓴다.

scripts/check_secrets.py(저장소 검사)와 내보내기 패키지 검사가 같은 규칙을 쓴다.
"""

from __future__ import annotations

import re

PATTERNS = {
    "OpenAI 키": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    "Anthropic 키": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "GitHub 토큰": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"),
    "AWS 액세스 키": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Google API 키": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "Hugging Face 토큰": re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),
    "Vercel 토큰": re.compile(r"\bvercel_blob_rw_[A-Za-z0-9_]{20,}"),
    "개인 키": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "Slack 토큰": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "NVIDIA 키": re.compile(r"\bnvapi-[A-Za-z0-9_-]{20,}"),
    "PyPI 토큰": re.compile(r"\bpypi-[A-Za-z0-9_-]{16,}"),
    # Nebius Token Factory 키는 JWT 또는 'v1.' 꼴로 알려져 있다. 실제 형식은 키를 받은 뒤 확인한다.
    "JWT": re.compile(r"(?<![\w-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    "Nebius 키": re.compile(r"(?<![\w.-])v1\.[A-Za-z0-9_-]{40,}"),
    # 형식을 몰라도 이름이 키라고 말하는 대입문. 값이 변수 참조·자리표시면 잡지 않는다.
    "키 환경 변수 값": re.compile(
        r"\b[A-Z][A-Z0-9_]*(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|AUTH_TOKEN)[\"']?\s*[=:]\s*[\"']?"
        r"(?=[A-Za-z0-9._~+/-]*\d)[A-Za-z0-9._~+/-]{16,}"
    ),
    "비밀번호가 든 DB URL": re.compile(r"\b(?:postgres(?:ql)?|mysql)(?:\+\w+)?://[^:\s/]+:[^@\s/]{3,}@"),
}
# 저장소 검사(PATTERNS)에는 없지만 밖으로 내보낼 때는 가려야 하는 것
SERVICES = {
    "개인 키": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    "Tavily 키": re.compile(r"\btvly-[A-Za-z0-9_-]{8,}"),
    "LangSmith 키": re.compile(r"\blsv2_[A-Za-z0-9_]{8,}"),
    "Composio 키": re.compile(r"\b(?:ak|ck|comp)_[A-Za-z0-9_-]{12,}"),
    "인증 토큰": re.compile(r"(?i:\bbearer )[A-Za-z0-9._~+/=-]{8,}|(?<![\w-])eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"),
    "비밀 설정값": re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|passwd|password)\s?[=:]\s?[\"']?(?=[\w./+-]*\d)[\w./+-]{6,}"
    ),
}
LOOSE = ("인증 토큰", "Composio 키")  # 보통 글과도 맞는 넓은 규칙
FORBIDDEN = re.compile(
    r"(^|/)\.env(\..+)?$|\.db$|\.db-wal$|\.sqlite3?$|\.(onnx|safetensors|pt|pth|ckpt|gguf)$|(^|/)models/"
    r"|\.(pem|p12|pfx|jks|keystore)$|(^|/)(credentials|service[-_]account[^/]*|client_secret[^/]*)\.json$"
    r"|(^|/)(id_rsa|id_ed25519|id_ecdsa|\.pypirc|\.netrc|\.npmrc)$"
)
ALLOW_FILE = re.compile(r"(^|/)\.env\.example$")
ALLOW_LINE = "check-secrets: allow"  # 테스트 fixture 등 의도된 가짜 값 표시


def scan_line(line: str) -> list[str]:
    """한 줄에서 찾은 비밀 패턴 이름들. 의도된 가짜 값 표시가 있으면 빈 목록."""
    if ALLOW_LINE in line:
        return []
    return [name for name, pat in PATTERNS.items() if pat.search(line)]


def find(text: str) -> list[str]:
    """내보내는 글에서 찾은 비밀값 이름들. 저장소용 '허용' 표시는 사용자 자료에도 적을 수 있으므로 따르지 않는다."""
    return [
        name
        for name, pat in {**SERVICES, **PATTERNS}.items()
        if name != "비밀 설정값" and any(name not in LOOSE or _random(m.group()) for m in pat.finditer(text))
    ]


def _random(value: str) -> bool:
    """'Bearer authentication', 'comp_total_2024' 같은 보통 글을 키로 보지 않는다. 키는 대소문자와 숫자가 섞여 있다."""
    value = value.split(None, 1)[-1].split("_", 1)[-1]
    return any(c.isdigit() for c in value) and value.lower() != value != value.upper()


def forbidden_path(path: str) -> bool:
    norm = path.replace("\\", "/")
    return bool(FORBIDDEN.search(norm)) and not ALLOW_FILE.search(norm)
