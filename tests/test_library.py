import json

import pytest

from ytc.library import (MARKER, Library, LibraryError, add_video, prune, storage_ready,
                         sweep_partials)
from ytc.schedule import Item, now_playing


def item(vid, dur=100.0, base="/s/x"):
    return Item(vid, vid.upper(), "d-" + vid, dur, f"{base}/{vid}.ts")


def lib_with(tmp_path, **channels):
    lib = Library(tmp_path / "state.json")
    t = 1000.0
    for handle, vids in channels.items():
        cs = lib.channel("@" + handle)
        last = None
        for n, vid in enumerate(vids):
            add_video(cs, item(vid, base=f"/s/{handle}"), now=t, published=100.0 - n, size=10,
                      after_id=last)
            last = vid
    return lib


def on_air(cs, now):
    idx, off = now_playing(cs.items, cs.anchor, now)
    return cs.items[idx].video_id, round(off, 3)


def test_first_video_starts_the_channel(tmp_path):
    cs = Library(tmp_path / "s.json").channel("@Foo")
    add_video(cs, item("a"), now=500.0, published=1.0, size=5)
    assert [i.video_id for i in cs.items] == ["a"] and cs.anchor == 500.0
    assert "a" in cs.known_ids


def test_new_video_slots_in_after_the_one_on_air(tmp_path):
    lib = lib_with(tmp_path, foo=["a", "b", "c"])
    cs = lib.channel("@foo")
    before = on_air(cs, 1130.0)                 # b, 30 s in
    add_video(cs, item("n", 80.0), now=1130.0, published=200.0, size=5)
    assert [i.video_id for i in cs.items] == ["a", "b", "n", "c"]
    assert on_air(cs, 1130.0) == before == ("b", 30.0)


def test_batch_lands_newest_first_using_after_id(tmp_path):
    lib = lib_with(tmp_path, foo=["n1", "n2", "n3"])
    assert [i.video_id for i in lib.channel("@foo").items] == ["n1", "n2", "n3"]


def test_known_video_is_not_added_twice(tmp_path):
    lib = lib_with(tmp_path, foo=["a", "b"])
    cs = lib.channel("@foo")
    assert add_video(cs, item("a"), now=1150.0, published=1.0, size=5) is False
    assert [i.video_id for i in cs.items] == ["a", "b"]


def test_prune_keeps_newest_and_never_the_one_on_air(tmp_path):
    lib = lib_with(tmp_path, foo=["a", "b", "c", "d"])       # a newest ... d oldest
    cs = lib.channel("@foo")
    now = 1000.0 + 350.0                                     # d is on air, 50 s in
    before = on_air(cs, now)
    gone = prune(lib, keep=2, cap_bytes=10**9, now=now)
    assert sorted(gone) == ["/s/foo/b.ts", "/s/foo/c.ts"]     # oldest two that are not on air
    assert [i.video_id for i in cs.items] == ["a", "d"]
    assert on_air(cs, now) == before == ("d", 50.0)
    assert {"b", "c"} <= cs.known_ids                         # pruned videos are not fetched again


def test_prune_never_removes_a_channels_last_video(tmp_path):
    lib = lib_with(tmp_path, foo=["a"], bar=["x"])
    assert prune(lib, keep=1, cap_bytes=1, now=2000.0) == []
    assert len(lib.channel("@foo").items) == 1 and len(lib.channel("@bar").items) == 1


def test_cap_removes_oldest_across_channels(tmp_path):
    lib = lib_with(tmp_path, foo=["a", "b", "c"], bar=["x", "y", "z"])   # 6 x 10 bytes
    now = 1010.0                                                          # a and x on air
    gone = prune(lib, keep=20, cap_bytes=40, now=now)
    assert sorted(gone) == ["/s/bar/z.ts", "/s/foo/c.ts"]
    assert on_air(lib.channel("@foo"), now) == ("a", 10.0)
    assert lib.total_bytes() == 40


def test_save_and_load_round_trip(tmp_path):
    lib = lib_with(tmp_path, foo=["a", "b"])
    cs = lib.channel("@foo")
    cs.title, cs.avatar_url, cs.last_ok, cs.last_error = "Foo TV", "http://x/a.jpg", 12.5, "boom"
    cs.dispatcharr = {"channel_id": 7, "number": 3000}
    lib.enabled = True
    lib.save()
    again = Library(tmp_path / "state.json")
    again.load()
    c2 = again.channel("@foo")
    assert again.enabled is True and again.handles() == ["@foo"]
    assert (c2.title, c2.avatar_url, c2.last_ok, c2.last_error) == ("Foo TV", "http://x/a.jpg", 12.5, "boom")
    assert c2.items == cs.items and c2.anchor == cs.anchor and c2.known_ids == cs.known_ids
    assert c2.dispatcharr == {"channel_id": 7, "number": 3000} and c2.meta == cs.meta


def test_missing_state_file_is_an_empty_library(tmp_path):
    lib = Library(tmp_path / "nope.json")
    lib.load()
    assert lib.handles() == [] and lib.enabled is False


def test_truncated_state_file_raises_and_is_left_alone(tmp_path):
    p = tmp_path / "state.json"
    p.write_text('{"version": 1, "channels": {"foo": {"han')
    with pytest.raises(LibraryError):
        Library(p).load()
    assert p.read_text().endswith('{"han')


def test_handles_are_case_insensitive(tmp_path):
    lib = Library(tmp_path / "s.json")
    assert lib.channel("@Foo") is lib.channel("@foo")
    lib.remove_channel("@FOO")
    assert lib.handles() == []


def test_sweep_finds_partials_and_orphans_only(tmp_path):
    store = tmp_path / "store"
    (store / "foo").mkdir(parents=True)
    keep = store / "foo" / "a.ts"
    keep.write_bytes(b"x")
    for name in ("b.ts.tmp", "c.part.mp4", "orphan.ts", "d.f251.webm.part"):
        (store / "foo" / name).write_bytes(b"x")
    (store / MARKER).write_text("x")
    (store / "state.json").write_text("{}")
    lib = Library(store / "state.json")
    add_video(lib.channel("@foo"), Item("a", "A", "", 10.0, str(keep)), now=1.0, published=1.0, size=1)
    found = sorted(p.name for p in sweep_partials(store, lib))
    assert found == ["b.ts.tmp", "c.part.mp4", "d.f251.webm.part", "orphan.ts"]


def test_storage_ready_creates_and_marks_an_empty_folder(tmp_path):
    d = tmp_path / "new" / "yt"
    assert storage_ready(d) is None and (d / MARKER).exists()
    assert storage_ready(d) is None                     # second call is fine


def test_storage_ready_refuses_a_folder_with_other_peoples_files(tmp_path):
    d = tmp_path / "media"
    d.mkdir()
    (d / "movie.mkv").write_bytes(b"x")
    msg = storage_ready(d)
    assert msg and "not empty" in msg and not (d / MARKER).exists()


def test_storage_ready_reports_an_unusable_path(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    assert "cannot" in storage_ready(f / "sub").lower()
