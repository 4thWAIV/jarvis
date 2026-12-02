"""The path index: every item's path, parent, ancestors, depth, type and the
rights that apply to it, held resident and answering children, subtree,
type-under-path and depth questions without reading a record (#210, the
spec's part 1 and 4; requirements-uds `one-path`, `gate-everything`,
`rights-inherit`).

An item is one ordinal (the document store's) at one path. The path index
keeps the ordinals in path order (`order`: a subtree is one contiguous
range of it, found by bisecting the resident key column), and the sets
that answer the other questions: `by_parent`, `by_type` and `by_depth`. It
is kept current by the store's own apply listener, in the same step that
makes a write visible, so it never describes an item that is not there and
never misses one that is.

Rights are held with it. A grant on a path covers that path and everything
below it (`rights.Rights`), so what one reader may see is a union of
subtrees: `Reader` turns the grants that name a person (or everyone) into
those subtrees once (cached against `Rights.version`), and answers from them
which ordinals a read's candidates may include before any record is fetched,
which paths carry hidden fields for the reader, and whether the reader holds
the content right. A denied path looks missing (`denied-looks-missing`).

Memory: an ordinal in `order`, a set slot in each of three dictionaries; the
key bytes are the document store's resident column, never copied.
"""
from __future__ import annotations

import bisect
import threading
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Optional

from jarvis.knowledge import kinds, paths
from jarvis.knowledge.documents import DOC_HEAD, DocumentStore
from jarvis.knowledge.rights import ANYONE, OWNER, Rights
from jarvis.knowledge.store import DOCS
from jarvis.knowledge.wal import Op


def folder_of(key: bytes) -> bytes:
    """The parent of an item's path in bytes ("" for the root's children)."""
    return key[:key.rfind(b"/")]


def type_of_key(key: bytes) -> str:
    """The type suffix of an item's path (`paths.type_of`, on bytes)."""
    stem, dot, suffix = key[key.rfind(b"/") + 1:].rpartition(b".")
    word = suffix.decode()
    return word.lower() if dot and stem and word and len(word) <= paths.TYPE_MAX else paths.FOLDER


def depth_of_key(key: bytes) -> int:
    return key.count(b"/")


@dataclass(frozen=True)
class Span:
    """One subtree the reader may see: the item at `root` and every item
    below it (`/` is everything)."""
    root: str

    def holds(self, path: str) -> bool:
        return self.root == "/" or path == self.root or path.startswith(self.root + "/")


class Reader:
    """What one person may see, worked out from the grants (the path index's
    rights): the subtrees where the data right is held, those where the
    content right is, and the paths that hide fields. `everything` for the
    owner."""

    def __init__(self, person: str, rights: Rights) -> None:
        self.person = person
        self.everything = person == OWNER
        self.data: list[Span] = []
        self.content: list[Span] = []
        self.hiding: list[str] = []         # paths whose subtree hides some field
        if self.everything:
            return
        with rights._lock:
            grants = {at: list(g) for at, g in rights.grants.items()}
        for at, held in grants.items():
            for g in held:
                if g["person"] not in (person, ANYONE):
                    continue
                if g["data"]:
                    self.data.append(Span(at))
                if g["content"] and g["data"]:
                    self.content.append(Span(at))
                if g["hidden"]:
                    self.hiding.append(at)
        # A subtree inside another adds nothing.
        self.data = _minimal(self.data)
        self.content = _minimal(self.content)

    def sees(self, path: str) -> bool:
        return self.everything or any(s.holds(path) for s in self.data)

    def sees_content(self, path: str) -> bool:
        return self.everything or any(s.holds(path) for s in self.content)

    @property
    def sees_nothing(self) -> bool:
        return not self.everything and not self.data

    @property
    def unrestricted(self) -> bool:
        """No path is cut off and no field hidden: nothing is checked."""
        return self.everything or (any(s.root == "/" for s in self.data) and not self.hiding)


def _minimal(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for s in sorted(set(spans), key=lambda s: (s.root.count("/"), s.root)):
        if not any(o.holds(s.root) for o in out):
            out.append(s)
    return out


class PathIndex:
    def __init__(self, docs: DocumentStore, rights: Rights) -> None:
        self.docs = docs
        self.rights = rights
        self._lock = threading.RLock()
        self.order: list[int] = []                      # ordinals of live items, by path bytes
        self.by_parent: dict[bytes, set[int]] = {}
        self.by_type: dict[str, set[int]] = {}
        self.by_depth: dict[int, set[int]] = {}
        self._key: dict[int, bytes] = {}                # ordinal -> the path it was filed under
        self._readers: dict[str, tuple[int, Reader]] = {}
        self.listeners: list[Callable[[list[tuple[str, int, bytes]]], None]] = []
        self._load()
        docs.store.listeners.append(self._on_apply)

    # -- keeping it ---------------------------------------------------------------
    def _load(self) -> None:
        col = self.docs.columns
        items = []
        for o in col.live():
            key = col.key(o)
            if key is not None and kinds.is_item_key(key):
                items.append((key, o))
        items.sort()
        for key, o in items:
            self._file(o, key)
        self.order = [o for _, o in items]

    def _file(self, o: int, key: bytes) -> None:
        self._key[o] = key
        self.by_parent.setdefault(folder_of(key), set()).add(o)
        self.by_type.setdefault(type_of_key(key), set()).add(o)
        self.by_depth.setdefault(depth_of_key(key), set()).add(o)

    def _unfile(self, o: int) -> None:
        key = self._key.pop(o, None)
        if key is None:
            return
        for table, k in ((self.by_parent, folder_of(key)), (self.by_type, type_of_key(key)),
                         (self.by_depth, depth_of_key(key))):
            group = table.get(k)
            if group is not None:
                group.discard(o)
                if not group:
                    del table[k]

    def _on_apply(self, lsn: int, ops: list[Op]) -> None:
        with self._lock:
            for op in ops:
                if op.family != DOCS or not kinds.is_item_key(op.key):
                    continue
                if op.value is not None:
                    o = DOC_HEAD.unpack_from(op.value, 0)[0]
                    if o in self._key:
                        continue                       # a new version of an item already filed
                    self._file(o, op.key)
                    at = bisect.bisect_left(self.order, op.key, key=self._key_of)
                    self.order.insert(at, o)
                else:
                    o = self._ordinal_of(op.key)
                    if o is None:
                        continue
                    at = bisect.bisect_left(self.order, op.key, key=self._key_of)
                    if at < len(self.order) and self.order[at] == o:
                        del self.order[at]
                    self._unfile(o)

    def _ordinal_of(self, key: bytes) -> Optional[int]:
        """The ordinal filed under `key` (an item's key is unique)."""
        at = bisect.bisect_left(self.order, key, key=self._key_of)
        if at < len(self.order) and self._key[self.order[at]] == key:
            return self.order[at]
        return None

    def _key_of(self, o: int) -> bytes:
        return self._key[o]

    # -- the questions ---------------------------------------------------------------
    def __len__(self) -> int:
        return len(self.order)

    def span(self, prefix: str) -> tuple[int, int]:
        """The range of `order` holding every item under `prefix` (the key
        prefix `paths.under_prefix` gives): two bisects, nothing read."""
        if prefix == "/":
            return 0, len(self.order)
        lo = prefix.encode()
        hi = lo[:-1] + b"0"                          # "/" is followed by "0" in byte order
        a = bisect.bisect_left(self.order, lo, key=self._key_of)
        b = bisect.bisect_left(self.order, hi, key=self._key_of)
        return a, b

    def under_count(self, prefix: str) -> int:
        a, b = self.span(prefix)
        return b - a

    def under(self, prefix: str, after: Optional[str] = None) -> Iterator[int]:
        """Ordinals of the items under `prefix` in path order, those after
        the path `after` only."""
        a, b = self.span(prefix)
        if after is not None:
            a = max(a, bisect.bisect_right(self.order, after.encode(), a, b, key=self._key_of))
        for i in range(a, b):
            yield self.order[i]

    def children(self, parent: str) -> set[int]:
        return self.by_parent.get(b"" if parent == "/" else parent.encode(), set())

    def of_types(self, types: Iterable[str]) -> set[int]:
        out: set[int] = set()
        for t in types:
            out |= self.by_type.get(t, set())
        return out

    def type_count(self, types: Iterable[str]) -> int:
        return sum(len(self.by_type.get(t, ())) for t in set(types))

    def at_depth(self, depth: int) -> set[int]:
        return self.by_depth.get(depth, set())

    def path_of(self, o: int) -> Optional[str]:
        key = self._key.get(o)
        return None if key is None else key.decode()

    def key(self, o: int) -> Optional[bytes]:
        return self._key.get(o)

    def has(self, o: int) -> bool:
        return o in self._key

    def type_of(self, o: int) -> Optional[str]:
        key = self._key.get(o)
        return None if key is None else type_of_key(key)

    def placed(self, o: int, prefix: str, parent: Optional[str], types: Optional[set[str]]) -> bool:
        """Whether the item is under `prefix`, with `parent`, of `types`:
        from its resident path alone."""
        key = self._key.get(o)
        if key is None or not key.startswith(prefix.encode()):
            return False
        if parent is not None and folder_of(key) != (b"" if parent == "/" else parent.encode()):
            return False
        return types is None or type_of_key(key) in types

    # -- rights -----------------------------------------------------------------------
    def reader(self, person: str) -> Reader:
        """The person's rights as subtrees, cached until a grant changes."""
        if person == OWNER:
            return _OWNER
        version = self.rights.version
        held = self._readers.get(person)
        if held is not None and held[0] == version:
            return held[1]
        reader = Reader(person, self.rights)
        self._readers[person] = (version, reader)
        return reader

    def visible(self, reader: Reader, prefix: str = "/") -> Iterator[int]:
        """The items under `prefix` the reader may see, in path order, cut
        at the source: each of the reader's subtrees is its own range of
        `order` (and its root item), so paths outside them are never
        walked."""
        if reader.everything or any(s.root == "/" for s in reader.data):
            yield from self.under(prefix)
            return
        pa, pb = self.span(prefix)
        found: set[int] = set()
        for s in reader.data:
            a, b = self.span(s.root + "/")
            found.update(self.order[max(a, pa):max(min(b, pb), max(a, pa))])
            root = s.root.encode()
            o = self._ordinal_of(root)
            if o is not None and root.startswith(prefix.encode()):
                found.add(o)
        yield from sorted(found, key=self._key_of)

    def health(self) -> dict:
        return {"items": len(self.order), "folders": len(self.by_parent), "types": len(self.by_type)}


_OWNER = Reader.__new__(Reader)
_OWNER.person, _OWNER.everything = OWNER, True
_OWNER.data, _OWNER.content, _OWNER.hiding = [], [], []
