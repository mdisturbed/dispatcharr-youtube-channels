import xml.etree.ElementTree as ET

from ytc.guide import ensure_guide_file, write_guide_file
from ytc.schedule import Item


def test_guide_file_is_valid_xmltv(tmp_path):
    p = tmp_path / "guide.xml"
    a = Item("a", "Tom & Jerry <live>", "desc \"one\"", 300, "a.ts")
    b = Item("b", "Second", "", 600, "b.ts")
    write_guide_file(p, [("3000", "Bourbon Moth", [(1766000000.0, 1766000300.0, a), (1766000300.0, 1766000900.0, b)]),
                         ("3001", "Empty & Co", [])])
    root = ET.parse(p).getroot()
    assert root.tag == "tv"
    chans = root.findall("channel")
    assert [c.get("id") for c in chans] == ["3000", "3001"]
    assert chans[1].find("display-name").text == "Empty & Co"
    progs = root.findall("programme")
    assert len(progs) == 2 and progs[0].get("channel") == "3000"
    assert progs[0].get("start") == "20251217193320 +0000" and progs[0].get("stop") == "20251217193820 +0000"
    assert progs[0].find("title").text == "Tom & Jerry <live>" and progs[0].find("desc").text == 'desc "one"'
    assert progs[1].find("desc").text == "Second"
    assert p.read_text().rstrip().endswith("</tv>")
    assert [x.name for x in tmp_path.iterdir()] == ["guide.xml"]      # no temp file left behind


def test_ensure_guide_file_creates_an_empty_valid_file_once(tmp_path):
    p = tmp_path / "sub" / "guide.xml"
    ensure_guide_file(p)
    assert ET.parse(p).getroot().tag == "tv"
    p.write_text("<tv><channel id='1'/></tv>")
    ensure_guide_file(p)
    assert "channel" in p.read_text()                                  # an existing file is left alone
