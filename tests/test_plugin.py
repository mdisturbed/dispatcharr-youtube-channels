import json
import logging
import struct
import threading
from pathlib import Path

import plugin as plugin_module
from fakes import fake_models
from plugin import Plugin
from test_service import FakeFetcher, ups
from ytc.dispatcharr import Adapter

ROOT = Path(__file__).resolve().parents[1] / "youtube_channels"


def make(tmp_path, fetcher=None, channels="@foo"):
    models = fake_models()
    p = Plugin()
    p._adapter_factory = lambda: Adapter(models)
    p._fetcher_factory = lambda code_dir, data_dir: fetcher or FakeFetcher({"@foo": ups("a", "b")})
    ctx = {"settings": {"channels": channels, "storage_dir": str(tmp_path / "yt")},
           "code_dir": str(ROOT), "data_dir": str(tmp_path / "data"),
           "logger": logging.getLogger("test"), "report_progress": lambda pct, msg: None}
    return p, ctx, models


def test_manifest_matches_the_plugin_class():
    man = json.loads((ROOT / "plugin.json").read_text())
    assert man["manifest_version"] == 1
    assert (man["name"], man["version"]) == (Plugin.name, Plugin.version)
    assert man["fields"] == Plugin.fields and man["actions"] == Plugin.actions
    assert set(man["capabilities"]) == {"persistent_service", "network_listener", "subprocess",
                                        "outbound_network", "filesystem_write", "background_tasks",
                                        "external_dependencies"}
    assert man["min_dispatcharr_version"] == "v0.34.0"


def test_fields_cover_every_setting_with_spec_defaults():
    by_id = {f["id"]: f for f in Plugin.fields if f["type"] != "info"}
    assert set(by_id) == {"channels", "group", "start_number", "keep", "max_height", "cap_gb",
                          "skip_shorts", "max_hours", "check_minutes", "storage_dir", "port"}
    assert (by_id["group"]["default"], by_id["start_number"]["default"], by_id["keep"]["default"]) == ("YouTube", 3000, 20)
    assert (by_id["cap_gb"]["default"], by_id["max_height"]["default"], by_id["port"]["default"]) == (50, "720", 8799)
    assert by_id["storage_dir"]["default"] == "" and by_id["skip_shorts"]["default"] is True


def test_actions_and_confirmation():
    by_id = {a["id"]: a for a in Plugin.actions}
    assert list(by_id) == ["preview", "apply", "refresh", "status", "remove"]
    assert by_id["refresh"]["async"] is True
    assert by_id["remove"]["confirm"]["required"] is True
    assert by_id["remove"]["confirm"]["title"] == "Remove all YouTube channels and stored videos?"


def test_preview_changes_nothing(tmp_path):
    p, ctx, m = make(tmp_path)
    r = p.run("preview", {}, ctx)
    assert r["status"] == "ok" and "@foo would get channel 3000" in r["message"]
    assert m.Channel.objects.all().count() == 0 and not (tmp_path / "yt").exists()


def test_apply_then_refresh_then_status_then_remove(tmp_path):
    p, ctx, m = make(tmp_path)
    theirs = m.Channel.objects.create(name="ESPN", channel_number=5)
    r = p.run("apply", {}, ctx)
    assert r["status"] == "ok" and "@foo -> channel 3000" in r["message"]
    r = p.run("refresh", {}, ctx)
    assert r["status"] == "ok" and "2 new" in r["message"]
    r = p.run("status", {}, ctx)
    assert "2 videos" in r["message"] and "on now: A" in r["message"]
    r = p.run("remove", {}, ctx)
    assert r["status"] == "ok" and m.Channel.objects.rows == [theirs] and not (tmp_path / "yt").exists()


def test_apply_with_problems_is_partial_and_with_nothing_done_is_error(tmp_path):
    p, ctx, m = make(tmp_path, FakeFetcher({}, {"@ghost": "not_found"}), channels="@foo\n@ghost")
    r = p.run("apply", {}, ctx)
    assert r["status"] == "partial" and "@ghost" in r["message"]
    p2, ctx2, _ = make(tmp_path / "b", FakeFetcher({}, {"@ghost": "not_found"}), channels="@ghost")
    assert p2.run("apply", {}, ctx2)["status"] == "error"


def test_refresh_before_apply_says_what_to_do(tmp_path):
    p, ctx, _ = make(tmp_path)
    r = p.run("refresh", {}, ctx)
    assert r["status"] == "error" and "Apply" in r["message"]


def test_unknown_action_and_crash_are_reported_not_raised(tmp_path):
    p, ctx, _ = make(tmp_path)
    assert p.run("nope", {}, ctx)["status"] == "error"
    p._adapter_factory = lambda: (_ for _ in ()).throw(RuntimeError("db down"))
    r = p.run("apply", {}, ctx)
    assert r["status"] == "error" and "db down" in r["message"]


def test_constructing_the_plugin_starts_nothing(tmp_path):
    before = threading.active_count()
    Plugin()
    assert threading.active_count() == before


def test_leader_hook_starts_exactly_one_service(tmp_path, monkeypatch):
    started, ran = [], {}
    monkeypatch.setattr(plugin_module, "run_service", lambda **kw: ran.update(kw))
    ctx = {"get_settings": lambda: {"channels": "@foo"}, "logger": logging.getLogger("test"),
           "data_dir": str(tmp_path / "data"),
           "dispatch_scheduled_task": lambda a, p: "task-1",
           "start_service": lambda target, name=None: started.append((target, name))}
    p = Plugin()
    p.on_leader_acquired(ctx)
    assert len(started) == 1 and started[0][1] == "youtube-channels"
    stop = threading.Event()
    started[0][0](stop)
    assert ran["stop_event"] is stop and ran["get_settings"] is ctx["get_settings"]
    assert ran["dispatch"] is ctx["dispatch_scheduled_task"]
    assert ran["data_dir"] == ctx["data_dir"]          # the service uses the same storage as actions
    assert p.on_leader_lost(ctx) is None and p.stop(ctx) is None


def test_resolution_choices_and_version():
    f = next(f for f in Plugin.fields if f.get("id") == "max_height")
    assert [o["value"] for o in f["options"]] == ["480", "720", "1080", "1440", "2160"]
    assert "720p" not in f["help_text"] and Plugin.version == "0.3.2"


def test_empty_storage_setting_uses_dispatcharrs_data_dir(tmp_path, monkeypatch):
    import ytc.config as config
    monkeypatch.setattr(config, "LEGACY_STORAGE", tmp_path / "legacy")
    p, ctx, _ = make(tmp_path)
    ctx["settings"] = {"channels": "@foo"}             # storage folder left empty
    assert p.run("apply", {}, ctx)["status"] == "ok"
    lib = tmp_path / "data" / "library"
    assert (lib / ".youtube-channels").exists() and not (tmp_path / "legacy").exists()
    assert p.run("refresh", {}, ctx)["status"] == "ok"
    assert str(lib) in p.run("status", {}, ctx)["message"]
    p.run("remove", {}, ctx)
    assert not lib.exists() and (tmp_path / "data").exists()


def test_fetcher_runs_quickjs_from_the_data_dir(tmp_path):
    p = Plugin()
    code = tmp_path / "code"
    (code / "bin").mkdir(parents=True)
    (code / "bin" / "yt-dlp").write_text("#!zip")
    (code / "bin" / "qjs").write_text("elf")
    (code / "bin" / "qjs").chmod(0o644)
    f = p._fetcher_factory(str(code), str(tmp_path / "data"))
    assert f.qjs == tmp_path / "data" / "tools" / "qjs"
    assert (code / "bin" / "qjs").stat().st_mode & 0o777 == 0o644   # code folder untouched


def test_logo_is_a_square_png_beside_plugin_py():
    # Dispatcharr shows logo.png from the plugin's own folder on its Plugins page.
    data = (Path(plugin_module.__file__).parent / "logo.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (512, 512)
