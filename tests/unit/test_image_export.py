"""Image geometry and preflight estimates without allocating a raster."""

from __future__ import annotations


def test_exact_default_pixels_and_physical_width() -> None:
    from protobench.application.export_image import ImagePlan

    for w, h in ((800, 450), (123, 847), (1759, 361)):
        original = ImagePlan.png(w, h, 96)
        assert original.pixels == (w, h)
        assert ImagePlan.png(w, h, 96, round(original.width_mm, 2)).pixels == (w, h)
    assert ImagePlan.png(800, 450, 300, 203.2).pixels == (2400, 1350)
    assert ImagePlan.png(800, 450, 600, 203.2).pixels == (4800, 2700)


def test_heavy_warning_and_cost_account_for_format_load_and_memory() -> None:
    from protobench.application.export_image import ImagePlan, Resources

    a = ImagePlan.png(800, 450, 300)
    b = ImagePlan.png(800, 450, 600)
    assert not a.needs_confirmation(100)
    assert b.needs_confirmation(100)
    assert a.needs_confirmation(250_000)
    assert ImagePlan(600).needs_confirmation(1)
    idle = Resources(4 << 30, 10 << 30, 0.0)
    busy = Resources(4 << 30, 10 << 30, 98.0)
    cost = b.estimate(500, idle)
    assert cost.seconds[1] < b.estimate(500, busy).seconds[1]
    assert cost.seconds[1] > a.estimate(500, idle).seconds[1]
    assert cost.memory[0] >= 5000 * 2812 * 4
    assert 0 < cost.file[0] < cost.file[1] < cost.memory[1]
    assert cost.blocked is None
    assert b.estimate(500, Resources(1, None, None)).blocked == "memory"
    assert b.estimate(500, Resources(None, 1, None)).blocked == "disk"
    assert b.estimate(500, Resources()).blocked is None
    assert ImagePlan(150).estimate(500, idle) == ImagePlan(1200).estimate(500, idle)
    assert ImagePlan(150).estimate(10000, idle).file[1] > ImagePlan(150).estimate(500, idle).file[1]


def test_raster_limits_and_unknown_ram() -> None:
    import pytest
    from protobench.application.export_image import ImagePlan

    assert ImagePlan(96, (32767, 1)).fits
    assert not ImagePlan(96, (32768, 1)).fits
    assert ImagePlan(96, (16000, 8000)).fits
    assert not ImagePlan(96, (16000, 8001)).fits
    assert not ImagePlan.png(400, 300, 72, 0.01).fits
    assert ImagePlan(96, (16000, 8000)).estimate(100).blocked == "unknown_memory"
    with pytest.raises(ValueError):
        ImagePlan(0)
    with pytest.raises(ValueError):
        ImagePlan.png(1, 2, 600, float("nan"))
