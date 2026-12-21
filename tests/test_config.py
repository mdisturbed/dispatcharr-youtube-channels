from pathlib import Path

from ytc.config import MARKER, ChannelSpec, load_config, parse_channel_lines, resolve_storage


def test_parses_handles_and_pins():
    specs, errs = parse_channel_lines("@NASA\n  @veritasium=3005 \n\n# note\n")
    assert specs == [ChannelSpec("@NASA", None), ChannelSpec("@veritasium", 3005)]
    assert errs == []


def test_rejects_bad_lines_and_duplicates():
    specs, errs = parse_channel_lines("NASA\n@a=abc\n@x\n@X\nhttps://youtube.com/@ok")
    assert [s.handle for s in specs] == ["@x", "@ok"]
    assert len(errs) == 3


def test_full_url_with_path_is_reduced_to_handle():
    specs, errs = parse_channel_lines("https://www.youtube.com/@BourbonMoth/videos=3010")
    assert specs == [ChannelSpec("@BourbonMoth", 3010)] and errs == []


def test_defaults_match_spec():
    cfg, errs = load_config({})
    assert errs == []
    assert (cfg.group, cfg.start_number, cfg.keep, cfg.max_height) == ("YouTube", 3000, 20, 720)
    assert cfg.cap_bytes == 50 * 1024**3 and cfg.skip_shorts is True
    assert cfg.max_seconds == 4 * 3600 and cfg.check_minutes == 60
    assert str(cfg.storage_dir) == "/data/youtube-channels" and cfg.port == 8799


def test_clamps_out_of_range_numbers():
    cfg, errs = load_config({"keep": 0, "cap_gb": -5, "check_minutes": 1})
    assert cfg.keep == 1 and cfg.cap_bytes == 1 * 1024**3 and cfg.check_minutes == 15
    assert len(errs) == 3


def test_settings_arrive_as_strings_from_the_ui():
    cfg, errs = load_config({"keep": "5", "max_height": "1080", "skip_shorts": "false",
                             "storage_dir": " /youtube-channels ", "channels": "@a"})
    assert (cfg.keep, cfg.max_height, cfg.skip_shorts) == (5, 1080, False)
    assert str(cfg.storage_dir) == "/youtube-channels" and cfg.channels == [ChannelSpec("@a", None)]


def test_unparseable_number_falls_back_to_default_with_error():
    cfg, errs = load_config({"keep": "lots", "max_height": 999})
    assert cfg.keep == 20 and cfg.max_height == 720 and len(errs) == 2


def test_higher_resolutions_are_accepted():
    for h in (1440, 2160):
        cfg, errs = load_config({"max_height": str(h)})
        assert cfg.max_height == h and errs == []


def test_storage_setting_always_wins(tmp_path):
    assert resolve_storage(" /mnt/big ", tmp_path / "data", tmp_path / "legacy") == Path("/mnt/big")


def test_empty_storage_uses_data_dir_library(tmp_path):
    cfg, errs = load_config({"storage_dir": ""}, tmp_path / "data", tmp_path / "legacy")
    assert errs == [] and cfg.storage_dir == tmp_path / "data" / "library"


def test_existing_videos_in_old_default_folder_are_kept_in_place(tmp_path):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / MARKER).write_text("ours")
    assert resolve_storage("", tmp_path / "data", legacy) == legacy


def test_old_default_folder_that_is_not_ours_is_not_adopted(tmp_path):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "something").write_text("x")
    assert resolve_storage("", tmp_path / "data", legacy) == tmp_path / "data" / "library"


def test_without_a_data_dir_the_old_default_is_used(tmp_path):
    assert resolve_storage("", None, tmp_path / "legacy") == tmp_path / "legacy"
