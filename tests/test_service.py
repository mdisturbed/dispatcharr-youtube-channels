import threading
import time
from pathlib import Path

from fakes import fake_models
from ytc.config import ChannelSpec, load_config
from ytc.dispatcharr import Adapter
from ytc.fetcher import Fetched, FetchError, Upload
from ytc.library import MARKER
from ytc.schedule import Item, now_playing
from ytc.service import (Store, apply_channels, assign_numbers, preview_text, refresh_once,
                         remove_all, run_service, status_text)


class FakeFetcher:
    def __init__(self, uploads, fail=None, bad_videos=()):
        self.uploads, self.fail, self.bad, self.fetched = uploads, fail or {}, set(bad_videos), []

    def channel_info(self, handle):
        if handle.lower() in self.fail:
            raise FetchError(self.fail[handle.lower()], f"{handle}: nope")
        return handle.strip("@").title() + " TV", None

    def list_uploads(self, handle, limit):
        if handle.lower() in self.fail:
            raise FetchError(self.fail[handle.lower()], f"{handle}: nope")
        return self.uploads.get(handle.lower(), [])[:limit]

    def wanted(self, u, cfg):
        return not u.is_live and u.duration is not None and u.duration >= 90

    def fetch(self, u, cfg, dest):
        if u.video_id in self.bad:
            raise FetchError("disk" if u.video_id.startswith("full") else "other", f"{u.video_id} failed")
        Path(dest).mkdir(parents=True, exist_ok=True)
        p = Path(dest) / f"{u.video_id}.ts"
        p.write_bytes(b"x" * 100)
        self.fetched.append(u.video_id)
        return Fetched(Item(u.video_id, u.title, u.description, u.duration, str(p)), None, 100)


def ups(*ids, dur=600.0):
    return [Upload(i, i.upper(), "about " + i, dur, False) for i in ids]


def setup(tmp_path, channels="@foo\n@bar", **extra):
    cfg, errs = load_config({"channels": channels, "storage_dir": str(tmp_path / "yt"), **extra})
    return cfg, Store(cfg.storage_dir), Adapter(fake_models())


def test_assign_numbers_pins_first_and_keeps_recorded():
    specs = [ChannelSpec("@a", None), ChannelSpec("@b", 3000), ChannelSpec("@c", None)]
    assert assign_numbers(specs, 3000, {}) == {"@a": 3001, "@b": 3000, "@c": 3002}
    assert assign_numbers(specs, 3000, {"a": 3007}) == {"@a": 3007, "@b": 3000, "@c": 3001}


def test_apply_creates_channels_and_reports_bad_handles(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo\n@ghost\nnot-a-handle")
    done, problems = apply_channels(cfg, ["'not-a-handle': bad"], store, FakeFetcher({}, {"@ghost": "not_found"}), ad)
    assert done == ["@foo -> channel 3000"]
    assert any("@ghost" in p for p in problems) and any("not-a-handle" in p for p in problems)
    lib = store.read()
    assert lib.enabled is True and lib.handles() == ["@foo"]
    assert lib.channel("@foo").title == "Foo TV" and lib.channel("@foo").dispatcharr["number"] == 3000
    assert ad.m.Channel.objects.all().count() == 1 and (cfg.storage_dir / MARKER).exists()


def test_apply_refuses_a_number_someone_else_uses(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo=3000\n@bar")
    theirs = ad.m.Channel.objects.create(name="ESPN", channel_number=3000)
    done, problems = apply_channels(cfg, [], store, FakeFetcher({}), ad)
    assert done == ["@bar -> channel 3001"]
    assert any("3000" in p and "ESPN" in p for p in problems)
    assert theirs in ad.m.Channel.objects.rows and store.read().handles() == ["@bar"]


def test_apply_refuses_a_storage_folder_with_other_files(tmp_path):
    cfg, store, ad = setup(tmp_path)
    cfg.storage_dir.mkdir()
    (cfg.storage_dir / "movie.mkv").write_bytes(b"x")
    done, problems = apply_channels(cfg, [], store, FakeFetcher({}), ad)
    assert done == [] and "not empty" in problems[0]
    assert ad.m.Channel.objects.all().count() == 0 and (cfg.storage_dir / "movie.mkv").exists()


def test_apply_removes_a_channel_dropped_from_settings(tmp_path):
    cfg, store, ad = setup(tmp_path)
    f = FakeFetcher({"@foo": ups("a"), "@bar": ups("x")})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad)
    cfg2, _ = load_config({"channels": "@foo", "storage_dir": str(cfg.storage_dir)})
    done, problems = apply_channels(cfg2, [], store, f, ad)
    assert store.read().handles() == ["@foo"] and ad.m.Channel.objects.all().count() == 1
    assert not (cfg.storage_dir / "bar").exists() and (cfg.storage_dir / "foo" / "a.ts").exists()
    assert any("@bar" in d and "removed" in d for d in done)


def test_refresh_fetches_newest_first_and_writes_the_guide(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", keep=2)
    f = FakeFetcher({"@foo": ups("n1", "n2", "n3") + [Upload("short", "S", "", 30.0, False)]})
    apply_channels(cfg, [], store, f, ad)
    rep = refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    cs = store.read().channel("@foo")
    assert f.fetched == ["n1", "n2"] and [i.video_id for i in cs.items] == ["n1", "n2"]
    assert rep.fetched == 2 and "2 new" in rep.per_channel["@foo"] and cs.last_ok == 10_000.0
    rows = sorted(ad.m.ProgramData.objects.rows, key=lambda r: r.start_time)
    assert [r.title for r in rows[:3]] == ["N1", "N2", "N1"]
    assert (rows[-1].end_time - rows[0].start_time).total_seconds() >= 48 * 3600
    guide = (cfg.storage_dir / "guide.xml").read_text()
    assert "<title>N1</title>" in guide and 'channel="3000"' in guide
    assert ad.m.EPGSource.objects.first().file_path == str(cfg.storage_dir / "guide.xml")
    again = refresh_once(cfg, store, f, ad, clock=lambda: 10_100.0)
    assert again.fetched == 0 and f.fetched == ["n1", "n2"]


def test_new_upload_plays_next_and_oldest_is_pruned(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", keep=2)
    f = FakeFetcher({"@foo": ups("n1", "n2")})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    f.uploads["@foo"] = ups("n0", "n1", "n2")
    rep = refresh_once(cfg, store, f, ad, clock=lambda: 10_100.0)          # n1 is on air
    cs = store.read().channel("@foo")
    assert [i.video_id for i in cs.items] == ["n1", "n0"] and rep.deleted == 1
    idx, off = now_playing(cs.items, cs.anchor, 10_100.0)
    assert (cs.items[idx].video_id, off) == ("n1", 100.0)
    assert not (cfg.storage_dir / "foo" / "n2.ts").exists()


def test_one_bad_channel_does_not_stop_the_others(tmp_path):
    cfg, store, ad = setup(tmp_path)
    f = FakeFetcher({"@foo": ups("a"), "@bar": ups("x")})
    apply_channels(cfg, [], store, f, ad)
    f.fail = {"@foo": "not_found"}
    rep = refresh_once(cfg, store, f, ad)
    lib = store.read()
    assert "not_found" in rep.per_channel["@foo"] and "1 new" in rep.per_channel["@bar"]
    assert lib.channel("@foo").last_error and lib.channel("@bar").last_error is None


def test_one_bad_video_is_skipped_and_given_up_on_after_three_tries(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo")
    f = FakeFetcher({"@foo": ups("bad", "ok")}, bad_videos=["bad"])
    apply_channels(cfg, [], store, f, ad)
    for _ in range(3):
        refresh_once(cfg, store, f, ad)
    cs = store.read().channel("@foo")
    assert [i.video_id for i in cs.items] == ["ok"] and "bad" in cs.known_ids


def test_full_disk_stops_fetching_deletes_nothing_and_still_writes_guides(tmp_path):
    cfg, store, ad = setup(tmp_path)
    f = FakeFetcher({"@foo": ups("a"), "@bar": ups("x")})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    f.uploads = {"@foo": ups("full1", "a"), "@bar": ups("y", "x")}
    f.bad = {"full1"}
    before = ad.m.ProgramData.objects.all().count()
    rep = refresh_once(cfg, store, f, ad, clock=lambda: 20_000.0)
    assert rep.fetched == 0 and rep.deleted == 0 and "y" not in f.fetched
    assert "disk" in rep.per_channel["@foo"] and "skipped" in rep.per_channel["@bar"]
    assert ad.m.ProgramData.objects.all().count() >= before
    assert (cfg.storage_dir / "foo" / "a.ts").exists()


def test_refresh_clears_half_fetched_files(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo")
    f = FakeFetcher({"@foo": ups("a")})
    apply_channels(cfg, [], store, f, ad)
    (cfg.storage_dir / "foo").mkdir()
    junk = cfg.storage_dir / "foo" / "zzz.part.mp4"
    junk.write_bytes(b"x")
    refresh_once(cfg, store, f, ad)
    assert not junk.exists() and (cfg.storage_dir / "foo" / "a.ts").exists()


def test_refresh_reports_unusable_storage_without_raising(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo")
    blocker = tmp_path / "file"
    blocker.write_text("x")
    cfg2, _ = load_config({"channels": "@foo", "storage_dir": str(blocker / "sub")})
    rep = refresh_once(cfg2, Store(cfg2.storage_dir), FakeFetcher({}), ad)
    assert rep.storage_error and "cannot" in rep.storage_error.lower()


def test_preview_lists_plan_and_changes_nothing(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo=3005\n@bar")
    ad.m.Channel.objects.create(name="ESPN", channel_number=3005)
    text = preview_text(cfg, ["'x': bad line"], store, ad)
    assert "@bar" in text and "3000" in text and "ESPN" in text and "bad line" in text
    assert ad.m.Channel.objects.all().count() == 1 and not cfg.storage_dir.exists()


def test_status_describes_each_channel(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo")
    f = FakeFetcher({"@foo": ups("a")})
    assert "not set up" in status_text(cfg, store, clock=lambda: 1.0).lower()
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    text = status_text(cfg, store, clock=lambda: 10_050.0)
    assert "3000" in text and "1 video" in text and "on now: A" in text and "50 GB" in text


def test_remove_all_deletes_only_plugin_objects_and_files(tmp_path):
    cfg, store, ad = setup(tmp_path)
    f = FakeFetcher({"@foo": ups("a"), "@bar": ups("x")})
    theirs = ad.m.Channel.objects.create(name="ESPN", channel_number=5)
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad)
    msg = remove_all(cfg, store, ad)
    assert ad.m.Channel.objects.rows == [theirs] and ad.m.Stream.objects.rows == []
    assert ad.m.EPGSource.objects.rows == [] and not cfg.storage_dir.exists()
    assert "2 channel" in msg


def test_remove_all_leaves_a_folder_it_did_not_mark(tmp_path):
    cfg, store, ad = setup(tmp_path)
    cfg.storage_dir.mkdir()
    (cfg.storage_dir / "movie.mkv").write_bytes(b"x")
    remove_all(cfg, store, ad)
    assert (cfg.storage_dir / "movie.mkv").exists()


def test_service_waits_until_applied_then_serves_and_schedules_refresh(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", port=0)
    settings = {"channels": "@foo", "storage_dir": str(cfg.storage_dir), "port": 18799}
    stop, dispatched, seen = threading.Event(), [], {}
    t = threading.Thread(target=run_service, daemon=True, kwargs=dict(
        stop_event=stop, get_settings=lambda: settings, dispatch=lambda a, p: dispatched.append(a),
        log=lambda m: None, first_refresh_after=0.2, idle_wait=0.1, poll=0.05,
        on_bound=lambda srv: seen.setdefault("port", srv.port)))
    t.start()
    time.sleep(0.5)
    assert dispatched == [] and "port" not in seen           # nothing applied yet: idle
    apply_channels(cfg, [], store, FakeFetcher({}), ad)
    deadline = time.time() + 5
    while time.time() < deadline and not dispatched:
        time.sleep(0.05)
    stop.set()
    t.join(timeout=5)
    assert not t.is_alive() and seen["port"] == 18799 and dispatched[0] == "refresh"


def test_apply_stays_inside_its_time_budget(tmp_path):
    cfg, store, ad = setup(tmp_path, "@a\n@b\n@c")
    t = {"now": 0.0}

    class Slow(FakeFetcher):
        def channel_info(self, handle):
            t["now"] += 20.0                               # each lookup takes 20 s
            return super().channel_info(handle)

    f = Slow({})
    done, problems = apply_channels(cfg, [], store, f, ad, clock=lambda: t["now"], budget=35.0)
    lib = store.read()
    assert len(done) == 3 and problems == []
    assert [lib.channel(h).title for h in ("@a", "@b", "@c")] == ["A TV", "B TV", "@c"]
    assert "name is filled in" in done[2]


def test_refresh_fills_in_a_missing_channel_name(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo")
    f = FakeFetcher({"@foo": ups("a")})
    apply_channels(cfg, [], store, f, ad, clock=lambda: 0.0, budget=-1.0)   # no time for lookups
    assert store.read().channel("@foo").title == "@foo"
    refresh_once(cfg, store, f, ad)
    assert store.read().channel("@foo").title == "Foo TV"
    assert ad.m.Channel.objects.first().name == "Foo TV" and ad.m.Channel.objects.all().count() == 1


def test_second_refresh_at_the_same_time_backs_off(tmp_path):
    import fcntl
    cfg, store, ad = setup(tmp_path, "@foo")
    f = FakeFetcher({"@foo": ups("a")})
    apply_channels(cfg, [], store, f, ad)
    with open(cfg.storage_dir / ".refresh.lock", "a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)                     # another refresh is running
        rep = refresh_once(cfg, store, f, ad)
    assert rep.busy is True and f.fetched == [] and "already running" in rep.summary()
    assert refresh_once(cfg, store, f, ad).fetched == 1      # and it works once the other is done


def test_guide_stays_a_sensible_size_for_very_short_videos(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", skip_shorts=False)
    f = FakeFetcher({"@foo": [u for u in ups("a", "b", dur=95.0)]})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    rows = ad.m.ProgramData.objects.all().count()
    assert 500 <= rows <= 1000                                # capped, not 48 h of 95-second rows


def test_stored_size_is_recorded_and_a_new_setting_refetches_stored_videos(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", keep=2)
    f = FakeFetcher({"@foo": ups("n1", "n2")})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    cs = store.read().channel("@foo")
    assert [cs.meta[i.video_id]["height"] for i in cs.items] == [720, 720]
    refresh_once(cfg, store, f, ad, clock=lambda: 10_050.0)
    assert f.fetched == ["n1", "n2"]                                    # same size: nothing redone
    big, _ = load_config({"channels": "@foo", "storage_dir": str(tmp_path / "yt"), "keep": 2,
                          "max_height": "1080"})
    rep = refresh_once(big, store, f, ad, clock=lambda: 10_100.0)       # n1 is on air, 100 s in
    cs = store.read().channel("@foo")
    assert sorted(f.fetched[2:]) == ["n1", "n2"] and rep.fetched == 0
    assert [i.video_id for i in cs.items] == ["n1", "n2"]
    assert [cs.meta[i.video_id]["height"] for i in cs.items] == [1080, 1080]
    assert "2 re-sized" in rep.per_channel["@foo"]
    idx, off = now_playing(cs.items, cs.anchor, 10_100.0)
    assert (cs.items[idx].video_id, off) == ("n1", 100.0)


def test_videos_stored_before_sizes_were_recorded_count_as_720(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", keep=2)
    f = FakeFetcher({"@foo": ups("n1")})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    with store.txn() as lib:
        lib.channel("@foo").meta["n1"].pop("height")
    refresh_once(cfg, store, f, ad, clock=lambda: 10_050.0)
    assert f.fetched == ["n1"]


def test_a_failed_resize_keeps_the_old_copy_playing(tmp_path):
    cfg, store, ad = setup(tmp_path, "@foo", keep=2)
    f = FakeFetcher({"@foo": ups("n1")})
    apply_channels(cfg, [], store, f, ad)
    refresh_once(cfg, store, f, ad, clock=lambda: 10_000.0)
    big, _ = load_config({"channels": "@foo", "storage_dir": str(tmp_path / "yt"), "keep": 2,
                          "max_height": "1080"})
    f.bad = {"n1"}
    rep = refresh_once(big, store, f, ad, clock=lambda: 10_100.0)
    cs = store.read().channel("@foo")
    assert [i.video_id for i in cs.items] == ["n1"] and cs.meta["n1"]["height"] == 720
    assert (cfg.storage_dir / "foo" / "n1.ts").exists() and "n1 failed" in rep.per_channel["@foo"]
