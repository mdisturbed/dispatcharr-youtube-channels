from ytc.schedule import Item, now_playing, programmes, reanchor

A = Item("a", "A", "", 100, "a.ts")
B = Item("b", "B", "", 50, "b.ts")
C = Item("c", "C", "", 150, "c.ts")


def test_now_playing_wraps_the_loop():
    assert now_playing([A, B, C], anchor=1000, now=1000) == (0, 0.0)
    assert now_playing([A, B, C], anchor=1000, now=1120) == (1, 20.0)
    assert now_playing([A, B, C], anchor=1000, now=1000 + 300 + 260) == (2, 110.0)


def test_now_before_anchor_still_lands_inside_the_loop():
    assert now_playing([A, B, C], anchor=1000, now=990) == (2, 140.0)


def test_programmes_cover_window_without_gaps():
    progs = programmes([A, B, C], anchor=1000, start=1120, end=1500)
    assert [(s, e, i.video_id) for s, e, i in progs] == [
        (1100, 1150, "b"), (1150, 1300, "c"), (1300, 1400, "a"), (1400, 1450, "b"), (1450, 1600, "c")]


def test_reanchor_keeps_current_video_and_offset():
    N = Item("n", "N", "", 80, "n.ts")
    new = [A, B, N, C]
    anchor2 = reanchor(new, current_id="b", offset=20.0, now=1120)
    assert now_playing(new, anchor2, 1120) == (1, 20.0)
    assert now_playing(new, anchor2, 1150) == (2, 0.0)


def test_empty_and_single():
    assert now_playing([], 0, 5) is None
    assert programmes([], 0, 0, 10) == []
    assert now_playing([A], 0, 250) == (0, 50.0)


def test_zero_length_items_cannot_hang_the_guide():
    Z = Item("z", "Z", "", 0, "z.ts")
    assert now_playing([Z], 0, 5) is None
    assert programmes([Z], 0, 0, 10) == []
    assert [i.video_id for _, _, i in programmes([Z, A], 0, 0, 150)] == ["a", "a"]
