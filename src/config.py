"""读取项目根目录 .env 中的环境变量。

轻量实现,不引入 python-dotenv:
- 只支持 KEY=VALUE 行,忽略空行与 # 注释
- 已存在的环境变量优先(不覆盖),便于命令行临时覆盖 .env
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_env(path: str | None = None) -> None:
    env_path = Path(path) if path else ROOT / ".env"
    try:
        text = env_path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if not key:
            continue
        os.environ.setdefault(key, value.strip().strip('"').strip("'"))
