"""What a Python function gets with `from silicon import send, state, log` (guide §11)."""
from . import runtime as _rt
from .values import SKIP as skip


def _now():
    if _rt.current is None:
        raise RuntimeError("no silicon is running")
    return _rt.current


def send(*a, **k): return _now().send(*a, **k)
def stop(*a, **k): return _now().stop(*a, **k)
def restart(*a, **k): return _now().restart(*a, **k)
def fork(*a, **k): return _now().fork(*a, **k)
def group(*a, **k): return _now().group(*a, **k)
def log(*a): return _now().log(*a)
def join(items): return "\n".join(str(x) for x in items)


class _State:
    def __getitem__(self, k): return _now().index(_now().state, k)
    def __setitem__(self, k, v): _now().state[k] = v
    def __delitem__(self, k): _now().state.pop(k, None)
    def __contains__(self, k): return k in _now().state
    def get(self, k, default=None): return _now().state.get(k, default)


state = _State()
