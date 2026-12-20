import http.client
import shutil
import subprocess
import threading
import time

import pytest

from ytc.fetcher import convert_args
from ytc.library import Library, add_video
from ytc.playout import PlayoutServer, concat_script, ffmpeg_args, loops_for
from ytc.schedule import Item

A = Item("a", "A", "", 100, "/s/a.ts")
B = Item("b", "B", "", 50, "/s/b.ts")
C = Item("c", "C", "", 150, "/s/it's c.ts")
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_concat_script_starts_mid_video_and_loops():
    lines = concat_script([A, B, C], 1, 20.0, loops=3).splitlines()
    assert lines[0] == "ffconcat version 1.0"
    assert lines[1:3] == ["file '/s/b.ts'", "inpoint 20.000"]
    files = [l for l in lines if l.startswith("file ")]
    assert files[:4] == ["file '/s/b.ts'", "file '/s/it'\\''s c.ts'", "file '/s/a.ts'", "file '/s/b.ts'"]
    assert len(files) == 9 and sum(l.startswith("inpoint") for l in lines) == 1


def test_concat_script_skips_unplayable_items():
    Z = Item("z", "Z", "", 0, "/s/z.ts")
    files = [l for l in concat_script([A, Z, B], 0, 0.0, loops=1).splitlines() if l.startswith("file ")]
    assert files == ["file '/s/a.ts'", "file '/s/b.ts'"]


def test_ffmpeg_args_copy_without_reencoding():
    assert ffmpeg_args("/x/list.ffconcat") == [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-f", "concat", "-safe", "0",
        "-i", "/x/list.ffconcat", "-c", "copy", "-f", "mpegts", "pipe:1"]


def test_loops_cover_a_day_but_stay_bounded():
    assert loops_for(total_seconds=3600, n_items=3) == 25
    assert loops_for(total_seconds=10, n_items=20) == 100          # capped at 2000 entries
    assert loops_for(total_seconds=0, n_items=0) == 1


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    out = []
    for n, size in enumerate(["640x360", "1280x720"]):
        src, dst = d / f"s{n}.mp4", d / f"v{n}.ts"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=25", "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "6", "-pix_fmt", "yuv420p", str(src)], check=True)
        subprocess.run(convert_args(str(src), str(dst), 720), check=True)
        out.append(Item(f"v{n}", f"V{n}", "", 6.0, str(dst)))
    return d, out


@pytest.fixture
def server(clips, tmp_path):
    d, items = clips
    lib = Library(tmp_path / "state.json")
    cs = lib.channel("@Foo")
    add_video(cs, items[0], now=time.time(), published=2.0, size=1)
    add_video(cs, items[1], now=time.time(), published=1.0, size=1, after_id="v0")
    lib.channel("@Empty")
    with running(lib, tmp_path) as srv:
        yield srv


class running:
    """Run the server's accept loop the way Dispatcharr's service thread will."""

    def __init__(self, lib, tmp_path):
        self.srv = PlayoutServer(lambda: lib, port=0, work_dir=tmp_path / ".playout")
        self.stop = threading.Event()

    def __enter__(self):
        self.srv.bind()
        self.thread = threading.Thread(target=self.srv.serve_until, args=(self.stop,), daemon=True)
        self.thread.start()
        return self.srv

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=10)
        assert not self.thread.is_alive()
        self.srv.close()


def get(srv, path):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    c.request("GET", path)
    return c, c.getresponse()


@needs_ffmpeg
def test_stream_is_mpeg_ts(server):
    c, r = get(server, "/ch/foo")
    assert r.status == 200 and r.getheader("Content-Type") == "video/mp2t"
    data = r.read(188 * 40)
    assert len(data) == 188 * 40 and all(data[i] == 0x47 for i in range(0, len(data), 188))
    c.close()


@needs_ffmpeg
def test_unknown_channel_is_404_and_empty_channel_is_503(server):
    c, r = get(server, "/ch/nope")
    assert r.status == 404
    c.close()
    c, r = get(server, "/ch/empty")
    assert r.status == 503 and b"no videos" in r.read().lower()
    c.close()
    c, r = get(server, "/health")
    assert r.status == 200
    c.close()


@needs_ffmpeg
def test_missing_file_is_503_not_a_hang(clips, tmp_path):
    lib = Library(tmp_path / "state.json")
    add_video(lib.channel("@Gone"), Item("x", "X", "", 60.0, str(tmp_path / "x.ts")),
              now=time.time(), published=1.0, size=1)
    with running(lib, tmp_path) as srv:
        c, r = get(srv, "/ch/gone")
        assert r.status == 503 and b"missing" in r.read().lower()
        c.close()


@needs_ffmpeg
def test_leaving_stops_ffmpeg_and_viewers_are_counted(server):
    c1, r1 = get(server, "/ch/foo")
    c2, r2 = get(server, "/ch/foo")
    r1.read(188)
    r2.read(188)
    assert server.active() == {"foo": 2}
    for c, r in ((c1, r1), (c2, r2)):
        r.close()
        c.close()
    deadline = time.time() + 8
    while time.time() < deadline and server.active():
        time.sleep(0.2)
    assert server.active() == {}
    assert not list((server.work_dir).glob("*.ffconcat"))


@needs_ffmpeg
def test_listens_on_loopback_only(server):
    assert server.address[0] == "127.0.0.1"


@needs_ffmpeg
def test_playback_continues_across_the_join_between_two_videos(server, tmp_path):
    c, r = get(server, "/ch/foo")
    out, end = tmp_path / "cap.ts", time.time() + 9          # clips are 6 s each
    with open(out, "wb") as fh:
        while time.time() < end:
            fh.write(r.read1(65536))
    c.close()
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "packet=dts_time", "-of", "csv=p=0", str(out)],
                           capture_output=True, text=True)
    pts = [float(x.strip(",")) for x in probe.stdout.split() if x.strip(",").replace(".", "", 1).isdigit()]
    assert probe.stderr.strip() == ""
    assert len(pts) > 200 and pts == sorted(pts)             # ~30 fps for 8 s, never going backwards
    assert pts[-1] - pts[0] > 7.0                            # ran past the 6 s join
    assert max(b - a for a, b in zip(pts, pts[1:])) < 0.5    # no gap at the join


@needs_ffmpeg
def test_close_ends_every_running_stream(clips, tmp_path):
    d, items = clips
    lib = Library(tmp_path / "state.json")
    add_video(lib.channel("@Foo"), items[0], now=time.time(), published=1.0, size=1)
    with running(lib, tmp_path) as srv:
        c, r = get(srv, "/ch/foo")
        r.read(188)
        assert srv.active() == {"foo": 1}
    assert srv.active() == {}
    assert r.read() is not None                      # the stream ended instead of hanging
    c.close()


def test_tick_is_called_while_serving(tmp_path):
    lib = Library(tmp_path / "state.json")
    srv = PlayoutServer(lambda: lib, port=0, work_dir=tmp_path / ".playout")
    srv.bind()
    stop, ticks = threading.Event(), []

    def tick():
        ticks.append(1)
        if len(ticks) >= 2:
            stop.set()
    srv.serve_until(stop, tick=tick, poll=0.05)
    srv.close()
    assert len(ticks) == 2


def test_bind_retries_then_reports_a_port_in_use(tmp_path):
    lib = Library(tmp_path / "state.json")
    first = PlayoutServer(lambda: lib, port=0, work_dir=tmp_path / "a")
    first.bind()
    second = PlayoutServer(lambda: lib, port=first.port, work_dir=tmp_path / "b")
    with pytest.raises(OSError):
        second.bind(retries=2, wait=0.05)
    first.close()


@needs_ffmpeg
def test_stream_keeps_going_across_a_change_of_picture_size(tmp_path):
    """While stored videos are being re-sized a channel briefly holds two sizes."""
    items = []
    for n, (size, h) in enumerate([("640x360", 720), ("1280x720", 1080)]):
        src, dst = tmp_path / f"s{n}.mp4", tmp_path / f"v{n}.ts"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=25", "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "4", "-pix_fmt", "yuv420p", str(src)], check=True)
        subprocess.run(convert_args(str(src), str(dst), h), check=True)
        items.append(Item(f"v{n}", f"V{n}", "", 4.0, str(dst)))
    script, out = tmp_path / "list.ffconcat", tmp_path / "cap.ts"
    script.write_text(concat_script(items, 0, 0.0, loops=1))
    args = [a for a in ffmpeg_args(str(script)) if a != "-re"]
    with open(out, "wb") as fh:
        res = subprocess.run(args, stdout=fh, stderr=subprocess.PIPE, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "packet=dts_time", "-of", "csv=p=0", str(out)], capture_output=True, text=True)
    pts = [float(x.strip(",")) for x in probe.stdout.split() if x.strip(",").replace(".", "", 1).isdigit()]
    assert len(pts) > 200 and pts == sorted(pts) and pts[-1] - pts[0] > 7.0
    assert max(b - a for a, b in zip(pts, pts[1:])) < 0.5
