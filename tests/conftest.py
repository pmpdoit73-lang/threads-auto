"""테스트에서 src/ 모듈(images, draft ...)을 바로 import할 수 있게 길을 잡아 준다."""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
