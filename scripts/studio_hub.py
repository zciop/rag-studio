"""이 저장소의 내려받기 도우미를 파일로 직접 불러온다.

보호 회귀는 이 스크립트들을 예전 런타임(PYTHONPATH)에 붙여 기준값을 잰다. rag_studio에서 가져오면
그 런타임에 없는 함수를 찾다가 측정이 시작도 못 하고 실패한다.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "backend/src/rag_studio/runtime/hub.py"
_spec = importlib.util.spec_from_file_location("studio_hub_runtime", _PATH)
assert _spec is not None and _spec.loader is not None
_hub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_hub)
hub_file = _hub.hub_file
hub_retry = _hub.hub_retry
