import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

from fakes import fake_models
from ytc.dispatcharr import EPG_SOURCE_NAME, Adapter, AdapterError
from ytc.library import ChannelState
from ytc.schedule import Item

GUIDE = "/tmp/ytc-test-guide/guide.xml"


def cs(handle="@BourbonMoth", title="Bourbon Moth Woodworking", avatar="http://x/a.jpg"):
    return ChannelState(handle=handle, title=title, avatar_url=avatar)


def test_ensure_channel_creates_everything_once():
    m = fake_models()
    a = Adapter(m)
    c = cs()
    ids = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    ch = m.Channel.objects.filter(id=ids["channel_id"]).first()
    st = m.Stream.objects.filter(id=ids["stream_id"]).first()
    assert (ch.name, ch.channel_number, ch.channel_group.name) == ("Bourbon Moth Woodworking", 3000, "YouTube")
    assert st.url == "http://127.0.0.1:8799/ch/bourbonmoth"
    assert st.stream_profile_id == m.StreamProfile.objects.filter(name="Proxy").first().id
    assert ch.stream_profile_id == st.stream_profile_id
    link = m.ChannelStream.objects.first()
    assert (link.channel, link.stream, link.order) == (ch, st, 0)
    src = m.EPGSource.objects.first()
    assert (src.name, src.source_type, src.is_active) == (EPG_SOURCE_NAME, "xmltv", True)
    assert (src.file_path, src.url, src.refresh_interval) == (GUIDE, None, 12)
    assert ET.parse(GUIDE).getroot().tag == "tv"        # the file exists before the source does
    epg = m.EPGData.objects.filter(id=ids["epg_data_id"]).first()
    assert epg.tvg_id == "3000" and epg.epg_source is src
    assert ch.epg_data is epg and ch.tvg_id == "3000"
    assert ch.logo.url == "http://x/a.jpg" and ids["logo_id"] == ch.logo.id and ids["number"] == 3000


def test_ensure_channel_again_updates_in_place():
    m = fake_models()
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    c.title = "Renamed"
    ids2 = a.ensure_channel(c, 3005, "YouTube", 8800, GUIDE)
    assert {k: ids2[k] for k in ("channel_id", "stream_id", "epg_data_id")} == \
           {k: c.dispatcharr[k] for k in ("channel_id", "stream_id", "epg_data_id")}
    assert m.Channel.objects.all().count() == 1 and m.Stream.objects.all().count() == 1
    ch = m.Channel.objects.first()
    assert (ch.name, ch.channel_number, ch.tvg_id) == ("Renamed", 3005, "3005")
    assert m.Stream.objects.first().url.startswith("http://127.0.0.1:8800/")
    assert m.EPGData.objects.first().tvg_id == "3005" and m.EPGData.objects.all().count() == 1


def test_ensure_channel_recreates_if_someone_deleted_it():
    m = fake_models()
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    m.Channel.objects.first().delete()
    ids2 = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    assert m.Channel.objects.all().count() == 1 and ids2["channel_id"] != c.dispatcharr["channel_id"]
    assert m.Stream.objects.all().count() == 1          # the old stream was reused, not duplicated


def test_no_proxy_profile_is_a_clear_error():
    with pytest.raises(AdapterError) as e:
        Adapter(fake_models(with_proxy=False)).ensure_channel(cs(), 3000, "YouTube", 8799, GUIDE)
    assert "proxy" in str(e.value).lower()


def test_number_clashes_ignore_owned_channels():
    m = fake_models()
    mine = m.Channel.objects.create(name="Mine", channel_number=3000)
    m.Channel.objects.create(name="ESPN", channel_number=3001.0)
    assert Adapter(m).number_clashes([3000, 3001, 3002], {mine.id}) == {3001: "ESPN"}


def test_write_guide_replaces_future_rows_only():
    m = fake_models()
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    epg = m.EPGData.objects.first()
    utc = lambda t: datetime.fromtimestamp(t, timezone.utc)
    m.ProgramData.objects.create(epg=epg, tvg_id="3000", title="old", start_time=utc(100), end_time=utc(900))
    m.ProgramData.objects.create(epg=epg, tvg_id="3000", title="stale", start_time=utc(950), end_time=utc(1500))
    other = m.ProgramData.objects.create(epg="someone else", tvg_id="9", title="theirs",
                                         start_time=utc(950), end_time=utc(5000))
    A, B = Item("a", "Video A", "about a", 300, "a.ts"), Item("b", "Video B", "", 600, "b.ts")
    n = a.write_guide(c, [(900.0, 1200.0, A), (1200.0, 1800.0, B)], now=1000.0)
    rows = sorted(m.ProgramData.objects.filter(epg=epg), key=lambda r: r.start_time)
    assert n == 2 and [r.title for r in rows] == ["old", "Video A", "Video B"]
    assert rows[1].start_time == utc(900) and rows[1].end_time == utc(1200)
    assert rows[1].description == "about a" and rows[2].description == "Video B"
    assert rows[1].tvg_id == "3000" and rows[1].start_time.tzinfo is not None
    assert other in m.ProgramData.objects.rows


def test_write_guide_drops_rows_older_than_a_day():
    m = fake_models()
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    epg = m.EPGData.objects.first()
    utc = lambda t: datetime.fromtimestamp(t, timezone.utc)
    m.ProgramData.objects.create(epg=epg, tvg_id="3000", title="ancient", start_time=utc(0), end_time=utc(10))
    a.write_guide(c, [], now=10 + 86400 + 1)
    assert m.ProgramData.objects.filter(epg=epg).count() == 0


def test_remove_channel_deletes_only_what_it_was_given():
    m = fake_models()
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    epg = m.EPGData.objects.first()
    m.ProgramData.objects.create(epg=epg, tvg_id="3000", title="x", start_time=None, end_time=None)
    grp = m.ChannelGroup.objects.first()
    bystander = m.Channel.objects.create(name="Not mine", channel_number=3001, channel_group=grp)
    a.remove_channel(c.dispatcharr)
    a.remove_channel(c.dispatcharr)                      # second call tolerates missing rows
    assert m.Channel.objects.rows == [bystander]
    for model in (m.Stream, m.ChannelStream, m.EPGData, m.ProgramData, m.Logo):
        assert model.objects.rows == []
    assert m.ChannelGroup.objects.rows == [grp]          # the group is never deleted
    a.remove_epg_source_if_empty()
    assert m.EPGSource.objects.rows == []


def test_shared_logo_is_not_deleted():
    m = fake_models()
    existing = m.Logo.objects.create(name="theirs", url="http://x/a.jpg")
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    assert c.dispatcharr["logo_owned"] is False
    a.remove_channel(c.dispatcharr)
    assert m.Logo.objects.rows == [existing]


def test_epg_source_kept_while_another_channel_uses_it():
    m = fake_models()
    a = Adapter(m)
    c1, c2 = cs(), cs("@Other", "Other", None)
    c1.dispatcharr = a.ensure_channel(c1, 3000, "YouTube", 8799, GUIDE)
    c2.dispatcharr = a.ensure_channel(c2, 3001, "YouTube", 8799, GUIDE)
    a.remove_channel(c1.dispatcharr)
    a.remove_epg_source_if_empty()
    assert m.EPGSource.objects.all().count() == 1


def test_existing_source_is_pointed_at_a_moved_guide_file(tmp_path):
    m = fake_models()
    a = Adapter(m)
    c = cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    moved = str(tmp_path / "guide.xml")
    a.ensure_channel(c, 3000, "YouTube", 8799, moved)
    assert m.EPGSource.objects.first().file_path == moved and m.EPGSource.objects.all().count() == 1


def test_new_channel_is_switched_on_in_every_channel_profile():
    m = fake_models()
    family, kids = m.ChannelProfile.objects.create(name="Family"), m.ChannelProfile.objects.create(name="Kids")
    ids = Adapter(m).ensure_channel(cs(), 3000, "YouTube", 8799, GUIDE)
    ch = m.Channel.objects.filter(id=ids["channel_id"]).first()
    rows = m.ChannelProfileMembership.objects.filter(channel=ch)
    assert sorted((r.channel_profile.name, r.enabled) for r in rows) == [("Family", True), ("Kids", True)]


def test_apply_again_adds_missing_profiles_but_keeps_one_switched_off():
    m = fake_models()
    family = m.ChannelProfile.objects.create(name="Family")
    a, c = Adapter(m), cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    ch = m.Channel.objects.filter(id=c.dispatcharr["channel_id"]).first()
    m.ChannelProfileMembership.objects.filter(channel=ch, channel_profile=family).first().enabled = False
    m.ChannelProfile.objects.create(name="Kids")
    a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    rows = m.ChannelProfileMembership.objects.filter(channel=ch)
    assert sorted((r.channel_profile.name, r.enabled) for r in rows) == [("Family", False), ("Kids", True)]


def test_channel_made_by_an_older_version_gets_its_profiles_on_apply():
    m = fake_models()
    a, c = Adapter(m), cs()
    c.dispatcharr = a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)      # no profiles existed
    m.ChannelProfile.objects.create(name="Family")
    a.ensure_channel(c, 3000, "YouTube", 8799, GUIDE)
    assert [(r.channel_profile.name, r.enabled) for r in m.ChannelProfileMembership.objects.all()] == [("Family", True)]
