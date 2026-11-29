import json
import os
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "data_dir": "./dados",
    "host": "0.0.0.0",
    "port": 8000,
}


def load_config() -> Dict[str, Any]:
    """Lê o arquivo config.json na raiz do projeto (ou cria com valores padrão)."""
    if not CONFIG_FILE.exists():
        save_config(DEFAULT_CONFIG)
        return dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            merged = dict(DEFAULT_CONFIG)
            merged.update(data)
            return merged
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(new_config: Dict[str, Any]) -> Dict[str, Any]:
    """Salva configurações no arquivo config.json e garante a criação das pastas."""
    merged = dict(DEFAULT_CONFIG)
    merged.update(new_config)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
    ensure_data_directories(merged["data_dir"])
    return merged


def get_data_dir() -> Path:
    """Retorna o caminho absoluto da pasta de dados configurada."""
    cfg = load_config()
    raw_path = cfg.get("data_dir", "./dados")
    path_obj = Path(raw_path)
    if not path_obj.is_absolute():
        path_obj = (BASE_DIR / path_obj).resolve()
    ensure_data_directories(path_obj)
    return path_obj


def ensure_data_directories(data_dir_input: Any = None) -> Dict[str, Path]:
    """Garante que a pasta de dados e as subpastas anexos/ e backups/ existam."""
    if data_dir_input is None:
        cfg = load_config()
        raw_path = cfg.get("data_dir", "./dados")
        base_data = Path(raw_path)
    else:
        base_data = Path(data_dir_input)

    if not base_data.is_absolute():
        base_data = (BASE_DIR / base_data).resolve()

    anexos_dir = base_data / "anexos"
    backups_dir = base_data / "backups"

    os.makedirs(base_data, exist_ok=True)
    os.makedirs(anexos_dir, exist_ok=True)
    os.makedirs(backups_dir, exist_ok=True)

    return {
        "data_dir": base_data,
        "db_path": base_data / "sistema.db",
        "anexos_dir": anexos_dir,
        "backups_dir": backups_dir,
    }
