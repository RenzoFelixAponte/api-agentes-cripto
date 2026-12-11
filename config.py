"""Configuracion: secretos desde .env / entorno; reglas en constitucion.yaml."""
import os
from pathlib import Path

ROOT = Path(__file__).parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "si")


WALLBIT_API_KEY = os.environ.get("WALLBIT_API_KEY", "")
WALLBIT_BASE = "https://api.wallbit.io/api/public/v1"

# true = las ordenes y transferencias se simulan (cartera de papel). Seguro por defecto.
DRY_RUN = _bool("DRY_RUN", True)

KILL_FILE = ROOT / "KILL"  # si existe, se bloquea toda operacion
LOG_DIR = ROOT / "logs"  # legado (se migra a SQLite)
DB_PATH = ROOT / "data" / "copilot.db"
CONSTITUTION_PATH = ROOT / "constitucion.yaml"
