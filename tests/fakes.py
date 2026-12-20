"""Tiny in-memory stand-ins for the Dispatcharr models the adapter uses."""
import itertools
from types import SimpleNamespace

_ids = itertools.count(1)


class Obj(SimpleNamespace):
    def save(self, update_fields=None):
        pass

    def delete(self):
        self._mgr.rows = [r for r in self._mgr.rows if r is not self]


def _match(row, cond, want):
    name, _, op = cond.partition("__")
    have = getattr(row, name, None)
    if op == "":
        return have == want
    if op == "gt":
        return have is not None and have > want
    if op == "lt":
        return have is not None and have < want
    if op == "iexact":
        return str(have).lower() == str(want).lower()
    if op == "icontains":
        return str(want).lower() in str(have).lower()
    if op == "in":
        return have in want
    raise NotImplementedError(cond)


class QS:
    def __init__(self, mgr, rows):
        self.mgr, self.rows = mgr, rows

    def filter(self, **kw):
        return QS(self.mgr, [r for r in self.rows if all(_match(r, k, v) for k, v in kw.items())])

    def exclude(self, **kw):
        return QS(self.mgr, [r for r in self.rows if not all(_match(r, k, v) for k, v in kw.items())])

    def first(self):
        return self.rows[0] if self.rows else None

    def count(self):
        return len(self.rows)

    def exists(self):
        return bool(self.rows)

    def delete(self):
        gone = set(map(id, self.rows))
        self.mgr.rows = [r for r in self.mgr.rows if id(r) not in gone]
        return len(gone), {}

    def __iter__(self):
        return iter(list(self.rows))


class Manager:
    def __init__(self, name):
        self.name, self.rows = name, []

    def create(self, **kw):
        row = Obj(id=next(_ids), **kw)
        row._mgr = self
        self.rows.append(row)
        return row

    def bulk_create(self, objs):
        for o in objs:
            o.id = next(_ids)
            o._mgr = self
            self.rows.append(o)
        return objs

    def get_or_create(self, defaults=None, **kw):
        found = self.filter(**kw).first()
        if found:
            return found, False
        return self.create(**kw, **(defaults or {})), True

    def filter(self, **kw):
        return QS(self, self.rows).filter(**kw)

    def all(self):
        return QS(self, self.rows)

    def first(self):
        return self.rows[0] if self.rows else None


def model(name):
    mgr = Manager(name)

    def ctor(**kw):
        return Obj(**kw)
    ctor.objects = mgr
    ctor.__name__ = name
    return ctor


def fake_models(with_proxy=True):
    names = ["Channel", "ChannelGroup", "ChannelStream", "Stream", "Logo", "EPGSource", "EPGData",
             "ProgramData", "StreamProfile", "ChannelProfile",
             "ChannelProfileMembership"]
    m = SimpleNamespace(**{n: model(n) for n in names})
    m.StreamProfile.objects.create(name="ffmpeg")
    if with_proxy:
        m.StreamProfile.objects.create(name="Proxy")
    return m
