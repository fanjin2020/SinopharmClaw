"""Compatibility imports for existing plugins and configuration. No duplicate module state."""

import importlib
import importlib.abc
import importlib.util
import sys

_LEGACY = __name__
_CURRENT = "sinopharm_extension_api"


class _Alias(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(_LEGACY + "."):
            return None
        name = _CURRENT + fullname[len(_LEGACY) :]
        spec = importlib.util.find_spec(name)
        if spec is None:
            return None
        return importlib.util.spec_from_loader(fullname, self, is_package=spec.submodule_search_locations is not None)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        sys.modules[name] = importlib.import_module(_CURRENT + name[len(_LEGACY) :])


sys.meta_path.insert(0, _Alias())
sys.modules[_LEGACY] = importlib.import_module(_CURRENT)
