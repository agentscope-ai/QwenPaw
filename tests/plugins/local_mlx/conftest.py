# -*- coding: utf-8 -*-
"""Load the standalone MLX plugin source for component tests."""
# pylint: disable=wrong-import-position,wrong-import-order
import importlib.util
import sys
from pathlib import Path

source = Path(__file__).resolve().parents[3] / "plugins/provider/local-mlx"
spec = importlib.util.spec_from_file_location(
    "local_mlx",
    source / "__init__.py",
    submodule_search_locations=[str(source)],
)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
