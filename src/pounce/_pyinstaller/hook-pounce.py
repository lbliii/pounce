"""PyInstaller hook for the pounce package.

Loaded by path from ``get_hook_dirs()``. Collects template data files and
``bengal-pounce`` metadata so a frozen app can render banners and read
``pounce.__version__`` from distribution metadata when that metadata is packed.
"""

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

datas = [
    *collect_data_files("pounce"),
    *copy_metadata("bengal-pounce"),
]
