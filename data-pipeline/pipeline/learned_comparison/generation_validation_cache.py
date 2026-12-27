"""Private, generation-admission-local pure reuse; never artifact authority."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from fractions import Fraction
import struct
import sys
import threading

_ACTIVE = ContextVar("generation_pure_cache", default=None)
_SEGMENT = ContextVar("generation_pure_segment", default=None)
_STREAM_GRAPH = ContextVar("generation_stream_curvature", default=None)
MISSING = object()
MAX_NODES = 8192
MAX_DEPTH = 64


def supported():
    return sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12) and struct.calcsize("P") == 8


def native_tree(value, depth=0, seen=None, budget=None):
    if depth > MAX_DEPTH:
        return False
    budget = [MAX_NODES, 2**20] if budget is None else budget
    budget[0] -= 1
    if budget[0] < 0:
        return False
    kind = type(value)
    if kind in (str, int, float, bool, type(None)):
        cost = len(value) * 6 + 2 if kind is str else ((value.bit_length() + 2) if kind is int else 32)
        budget[1] -= cost
        return budget[1] >= 0
    if kind not in (list, dict):
        return False
    seen = set() if seen is None else seen
    if id(value) in seen:
        return False
    seen.add(id(value))
    budget[1] -= 2 + len(value)
    if budget[1] < 0:
        return False
    if kind is dict:
        return all(type(k) is str and native_tree(k, depth + 1, seen, budget)
                   and native_tree(v, depth + 1, seen, budget) for k, v in value.items())
    return all(native_tree(v, depth + 1, seen, budget) for v in value)


def schema_eligible(schema, depth=0):
    if depth > MAX_DEPTH:
        return False
    if type(schema) is dict:
        forbidden = {"$ref", "$dynamicRef", "$recursiveRef", "$anchor", "$dynamicAnchor"}
        if forbidden.intersection(schema) or depth and "$id" in schema:
            return False
        if "$schema" in schema and schema["$schema"] != "https://json-schema.org/draft/2020-12/schema":
            return False
        return all(schema_eligible(v, depth + 1) for v in schema.values())
    if type(schema) is list:
        return all(schema_eligible(v, depth + 1) for v in schema)
    return True


def immutable_tree(value, depth=0, remaining=None):
    remaining = [MAX_NODES] if remaining is None else remaining
    remaining[0] -= 1
    if depth > MAX_DEPTH or remaining[0] < 0:
        return False
    if type(value) is tuple:
        return all(immutable_tree(v, depth + 1, remaining) for v in value)
    return type(value) in (str, bytes, int, float, bool, Fraction, type(None))


def heap_size(value):
    """Overcharge each owned object, allocator rounding, and Fraction internals."""
    seen = set()
    def visit(item, depth):
        if depth > MAX_DEPTH or len(seen) >= MAX_NODES:
            raise ValueError("cache accounting traversal bound")
        if id(item) in seen:
            return 0
        seen.add(id(item))
        charge = ((sys.getsizeof(item) + 15) // 16) * 16 + 64
        if type(item) in (tuple, list):
            charge += sum(visit(v, depth + 1) for v in item)
        elif type(item) is dict:
            charge += sum(visit(k, depth + 1) + visit(v, depth + 1) for k, v in item.items())
        elif type(item) is Fraction:
            charge += visit(item.numerator, depth + 1) + visit(item.denominator, depth + 1)
        elif type(item) not in (str, bytes, int, float, bool, type(None)):
            raise ValueError("unsupported retained cache type")
        return charge
    return visit(value, 0)


def freeze(value):
    if type(value) is dict:
        return ("dict", tuple((k, freeze(v)) for k, v in value.items()))
    if type(value) is list:
        return ("list", tuple(freeze(v) for v in value))
    return ("scalar", value)


def thaw(value):
    tag, item = value
    if tag == "dict":
        return {k: thaw(v) for k, v in item}
    if tag == "list":
        return [thaw(v) for v in item]
    return item


class GenerationValidationCache:
    def __init__(self, owner):
        self.owner = owner
        self.epoch = object()
        self.max_bytes = 16 * 2**20
        self.max_entry_bytes = 2**20
        self.entries = OrderedDict()
        self.lock = threading.Lock()
        self.closed = False
        self.segment = None
        self.entry_bytes = 0
        self.retained_bytes = 0
        self.stats = dict(hit=0, miss=0, insert=0, evict=0, bypass=0)
        self._account()

    def live(self):
        return (not self.closed and self.owner._scope_live and self.owner.admitted
                and not self.owner._scope_closed and self.owner.failure is None)

    def usable(self):
        return (self.live() and self.segment is not None and _SEGMENT.get() is self.segment
                and _ACTIVE.get() is self)

    def _account(self):
        # Reserve twice the ACTUAL allocated table plus fixed cache/lock/counter
        # storage. Empty caches release tables too and report zero retained data.
        if not self.entries:
            self.entries = OrderedDict()  # release an emptied but allocated table
        self.retained_bytes = 0 if self.closed else self.entry_bytes + 2 * sys.getsizeof(self.entries) + 4096

    def clear(self):
        with self.lock:
            self.entries = OrderedDict()
            self.entry_bytes = 0
            self._account()

    def clear_segment(self):
        """Retain guarded pure schema and exact-curvature proofs across segments."""
        with self.lock:
            self.entries = OrderedDict(
                (key, entry) for key, entry in self.entries.items()
                if type(key) is tuple and key and key[0] in ("stream-schema", "stream-curvature", "stream-transform", "stream-graph")
            )
            self.entry_bytes = sum(entry[1] for entry in self.entries.values())
            self._account()

    def close(self):
        self.closed = True
        self.segment = None
        self.clear()

    def get(self, key):
        with self.lock:
            if not self.usable():
                return MISSING
            entry = self.entries.get(key, MISSING)
            if entry is MISSING:
                self.stats["miss"] += 1
                return MISSING
            self.entries.move_to_end(key)
            self.stats["hit"] += 1
            return entry[0]

    def put(self, key, value):
        if not self.usable() or not immutable_tree(key) or not immutable_tree(value):
            return
        try:
            charge = heap_size((key, value, 0))
        except (ValueError, OverflowError, RecursionError):
            return
        if charge + 4352 > self.max_entry_bytes:
            return
        with self.lock:
            if not self.usable() or key in self.entries:
                return
            # Evict BEFORE retaining the candidate. Reserve a further 2x actual
            # table growth on top of accounting's 2x current capacity allowance.
            while self.entries and (self.entry_bytes + charge + 4 * sys.getsizeof(self.entries) + 4096 > self.max_bytes or len(self.entries) >= 4096):
                _, (_, removed) = self.entries.popitem(last=False)
                self.entry_bytes -= removed
                self.stats["evict"] += 1
                self._account()
            if self.entry_bytes + charge + 4 * sys.getsizeof(self.entries) + 4096 > self.max_bytes:
                return
            self.entries[key] = (value, charge)
            self.entry_bytes += charge
            self._account()
            self.stats["insert"] += 1


def active():
    current = _ACTIVE.get()
    if current is None:
        return None
    if not current.live():
        current.close()
        return None
    return current


@contextmanager
def generation_scope(owner):
    current = GenerationValidationCache(owner) if supported() else None
    token = _ACTIVE.set(current)
    try:
        yield current
    finally:
        if current is not None:
            current.close()
        _ACTIVE.reset(token)


@contextmanager
def stream_graph_scope():
    """Limit cross-segment pure reuse to the current stream graph call."""
    current = usable()
    if current is None:
        yield
        return
    token = _STREAM_GRAPH.set((current, current.segment))
    try:
        yield
    finally:
        _STREAM_GRAPH.reset(token)


def stream_graph_active(current):
    scope = _STREAM_GRAPH.get()
    return scope is not None and scope[0] is current and scope[1] is current.segment


@contextmanager
def admission_segment(session):
    current = active()
    if current is None:
        yield
        return
    current.clear_segment()
    current.segment = session
    token = _SEGMENT.set(session)
    try:
        yield
    finally:
        current.segment = None
        current.clear_segment()
        _SEGMENT.reset(token)


def usable():
    current = active()
    return current if current is not None and current.usable() else None


def fail_owner(owner):
    current = _ACTIVE.get()
    if current is not None and current.owner is owner:
        current.close()
