"""Load and validate YAML run configs; import referenced user modules."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

import yaml

from atg.config.schema import Config


def load_config(path: str | Path) -> Config:
    path = Path(path)
    with open(path) as f:
        raw = yaml.safe_load(f) or {}
    return Config.model_validate(raw)


def import_run_modules(config: Config, config_dir: Path) -> None:
    """Import the Python files/modules listed under run.modules.

    File paths are resolved relative to the config file's directory; the directory is
    added to sys.path so `module:function` references resolve in the same way in every
    worker process.
    """
    if str(config_dir) not in sys.path:
        sys.path.insert(0, str(config_dir))
    for mod in config.run.modules:
        if mod.endswith(".py"):
            file = (config_dir / mod).resolve()
            name = file.stem
            spec = importlib.util.spec_from_file_location(name, file)
            if spec is None or spec.loader is None:
                raise ImportError(f"cannot import module file {file}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        else:
            importlib.import_module(mod)


def resolve_ref(ref: str) -> Any:
    """Resolve a "module:attribute" reference to the attribute."""
    if ":" not in ref:
        raise ValueError(f"expected 'module:attribute' reference, got {ref!r}")
    module_name, attr = ref.split(":", 1)
    module = importlib.import_module(module_name)
    try:
        return getattr(module, attr)
    except AttributeError as e:
        raise ImportError(f"module {module_name!r} has no attribute {attr!r}") from e
