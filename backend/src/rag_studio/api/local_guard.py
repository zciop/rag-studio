"""로컬 모드의 Host·Origin 검사.

로컬 서버는 로그인 없이 이 PC의 자료와 설정을 다룬다. 127.0.0.1에만 열어도 두 가지 길이 남는다.
- DNS 리바인딩: 악성 사이트가 자기 도메인을 127.0.0.1로 바꿔 같은 출처처럼 요청한다 → Host가 이 PC 주소가 아니면 막는다.
- 사이트 간 요청: 다른 사이트가 본문 없는 POST나 파일 폼을 보낸다 → 바꾸는 요청의 Origin이 이 앱이 아니면 막는다.
명령줄·스크립트처럼 Origin을 보내지 않는 요청은 그대로 받는다.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..runtime.local_host import local_host
from ..settings import Mode

SAFE = {"GET", "HEAD", "OPTIONS"}
DEV_ORIGINS = {f"http://{host}:5173" for host in ("127.0.0.1", "localhost")}  # frontend/vite.config.ts


def own_origin(request: Request) -> bool:
    """바꾸는 요청이 이 앱의 화면에서 왔는가. Origin이 없으면 브라우저의 교차 출처 요청이 아니다."""
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return False
    origin = request.headers.get("origin")
    if origin is None:
        return True
    if origin in DEV_ORIGINS:
        return True
    return origin.lower() == f"{request.url.scheme}://{request.headers.get('host', '')}".lower()


def _fail(code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "retryable": False, "request_id": "local_guard"}},
        status_code=403,
        headers={"Cache-Control": "no-store"},
    )


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        if app.state.settings.mode != Mode.LOCAL:
            return await call_next(request)  # 배포 모드는 owner_auth가 출처와 CSRF를 검사한다
        if not local_host(request):
            return _fail("HOST_NOT_ALLOWED", "이 PC의 주소(127.0.0.1)로 접속한 요청만 받아요")
        if request.method not in SAFE and not own_origin(request):
            return _fail("ORIGIN_NOT_ALLOWED", "다른 사이트에서 보낸 요청이라 막았어요")
        return await call_next(request)
