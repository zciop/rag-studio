"""RAG Studio Python SDK: 이 PC에서 실행 중인 Studio API를 코드에서 부른다(v6 F11·F12를 v5 API에 연결).

- 이 PC 주소(127.0.0.1·localhost·::1)만 받는다. 다른 주소는 만들 때 거절한다.
- 환경 변수의 프록시를 쓰지 않고(trust_env=False), 다른 주소로 옮기는 응답(redirect)을 따라가지 않는다.
- 비용 확인(`confirm_cost`)과 외부 전송 승인(`transfer_id`)은 보내지 않는다. 유료 모델 질문은 서버의 기존 관문이
  막고, SDK는 그 결과(오류 코드)를 그대로 돌려준다. 승인은 화면에서 사람이 한다.
- 프로젝트 격리는 서버가 지킨다(다른 프로젝트의 평가 ID는 404).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MAX_RESPONSE_BYTES = 8_000_000


class StudioError(RuntimeError):
    """서버가 돌려준 오류. code는 서버의 오류 코드(예: NOT_FOUND, COST_CONFIRM_REQUIRED)."""

    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status = code, message, status


class StudioClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or (parts.hostname or "") not in LOOPBACK or parts.username or parts.password:
            raise ValueError("SDK는 이 PC의 RAG Studio(http://127.0.0.1:포트)에만 연결해요")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("주소에는 경로를 넣지 마세요(예: http://127.0.0.1:8765)")
        if not 0 < timeout <= 600:
            raise ValueError("timeout은 0초보다 크고 600초 이하여야 해요")
        self._http = httpx.Client(
            base_url=f"{parts.scheme}://{parts.netloc}/api/v1",
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    @classmethod
    def over(cls, http: Any) -> StudioClient:
        """이미 만든 같은 프로세스 안의 연결(서버 없는 `rag-studio core`)을 쓴다. 주소 검사는 만든 쪽 책임이다."""
        c = cls.__new__(cls)
        c._http = http
        return c

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> StudioClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise StudioError(
                "CONNECTION_FAILED", "RAG Studio에 연결하지 못했어요. 앱이 켜져 있는지 확인하세요"
            ) from exc
        if len(r.content) > MAX_RESPONSE_BYTES:
            raise StudioError("RESPONSE_TOO_LARGE", "응답이 너무 커요", r.status_code)
        if 300 <= r.status_code < 400:
            raise StudioError("REDIRECT_REFUSED", "다른 주소로 옮기는 응답은 따라가지 않아요", r.status_code)
        try:
            payload = r.json()
        except ValueError as exc:
            raise StudioError("INVALID_RESPONSE", "JSON이 아닌 응답이에요", r.status_code) from exc
        if r.status_code >= 400 or (isinstance(payload, dict) and "error" in payload):
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            raise StudioError(
                str(err.get("code", "HTTP_ERROR")), str(err.get("message", r.reason_phrase)), r.status_code
            )
        return payload.get("data") if isinstance(payload, dict) else payload

    # 읽기
    def projects(self) -> list[dict[str, Any]]:
        return self._call("GET", "/projects")

    def project(self, pid: str) -> dict[str, Any]:
        return self._call("GET", f"/projects/{_id(pid)}")

    def evaluations(self, pid: str) -> list[dict[str, Any]]:
        return self._call("GET", f"/projects/{_id(pid)}/evaluations")

    def evaluation(self, pid: str, eid: str) -> dict[str, Any]:
        return self._call("GET", f"/projects/{_id(pid)}/evaluations/{_id(eid)}")

    def breakdown(self, pid: str, eid: str, by: str = "type") -> Any:
        if by not in ("type", "language"):
            raise ValueError("by는 type 또는 language예요")
        return self._call("GET", f"/projects/{_id(pid)}/evaluations/{_id(eid)}/breakdown", params={"by": by})

    # 질문(비용 확인·외부 전송 승인은 보내지 않는다)
    def ask(self, pid: str, question: str, *, mode: str = "answer", version_id: str | None = None) -> dict[str, Any]:
        if mode not in ("answer", "retrieve"):
            raise ValueError("mode는 answer 또는 retrieve예요")
        if not question.strip():
            raise ValueError("질문을 입력하세요")
        body: dict[str, Any] = {"question": question, "mode": mode}
        if version_id:
            body["version_id"] = _id(version_id)
        return self._call("POST", f"/projects/{_id(pid)}/query", json=body)


def _id(value: str) -> str:
    """경로에 들어갈 ID. 경로를 바꾸는 글자는 받지 않는다."""
    if not value or not all(c.isalnum() or c in "_-" for c in value):
        raise ValueError(f"올바르지 않은 ID예요: {value!r}")
    return value
