"""`rag-studio` 명령: DB 마이그레이션 후 127.0.0.1:8765에서 앱을 띄우고 브라우저를 연다.

`rag-studio table-check <pdf>` 서브커맨드는 앱을 띄우지 않고 오프라인 표 안전 검사 리포트만 낸다(runtime.table_check).
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

from .settings import Mode, Settings
from .storage.migrate import upgrade


def main(argv: list[str] | None = None) -> None:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "table-check":
        from .runtime.table_check import cli as table_check_cli

        code = table_check_cli(args_list[1:])
        if code:
            raise SystemExit(code)
        return
    ap = argparse.ArgumentParser(
        prog="rag-studio",
        description="RAG Studio 로컬 실행",
        epilog="표 안전 검사: rag-studio table-check <pdf>",
    )
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않음")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--local", action="store_true", help="클라우드 DB 환경 변수를 무시하고 로컬 SQLite로 실행")
    ap.add_argument("--migrate-only", action="store_true", help="DB 마이그레이션만 실행")
    ap.add_argument("--recover-legacy-db", action="store_true", help="0011 SQLite 누락 원장을 별도 복사본에서만 복구")
    args = ap.parse_args(args_list)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    overrides: dict[str, object] = {"port": args.port} if args.port is not None else {}
    if args.local:
        overrides.update(mode=Mode.LOCAL, database_url="", host="127.0.0.1", run_worker=True)
    settings = Settings.from_env(**overrides)
    if not 1 <= settings.port <= 65535:
        ap.error("포트는 1~65535 사이여야 해요")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if args.recover_legacy_db:
        if not args.local or args.migrate_only:
            ap.error("--local과 함께 사용하고 --migrate-only는 제외하세요")
        from .storage.legacy_recovery import recover_0011_copy

        try:
            recovered = recover_0011_copy(settings.data_dir / "app.db")
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
        print(f"복구 DB 복사본: {recovered} (원본 app.db 보존, 자동 교체 안 함)")
        return
    upgrade(settings.database_url)
    if args.migrate_only:
        print(f"마이그레이션 완료 ({'SQLite' if settings.is_sqlite else 'PostgreSQL'})")
        return

    import uvicorn

    from .app import create_app

    url = f"http://{settings.host}:{settings.port}/"
    print(f"RAG Studio: {url}  (데이터 폴더: {settings.data_dir})")
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    # 로컬 서버 앞에는 프록시가 없다. 요청이 적어 온 X-Forwarded-*를 믿지 않는다.
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info", proxy_headers=False)


if __name__ == "__main__":
    main()
