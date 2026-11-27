"""hozen: 設備保全の文書を読むエージェント (設計書 §4)。

置き場: PDF・抽出物・索引・実行の記録は data/ の下 (git に入れない)。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
