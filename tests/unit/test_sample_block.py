"""Counted reply windows keep device timing even when replies overlap or arrive late."""

import importlib

import pytest

from protobench.domain.model.experiment import (
    ExperimentDocument,
    ProtocolRef,
    Role,
    SampleBlock,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
)
from protobench.domain.model.experiment_preflight import validate_static
from protobench.domain.sample_block import SampleWindow
from protobench.infrastructure.formats import ExperimentCodec


def test_overlapping_windows_replay_and_clip_final_reply() -> None:
    window = SampleWindow(SampleBlock(100, 5), 1_000_000_000)
    assert window.read(b"0000", 1_004_000_000) == ()
    assert window.read(b"0002,-2.125,+1.250\r\n", 1_200_000_000) == (
        (1_100_000_000, 1.25),
        (1_200_000_000, -2.125),
    )
    assert window.read(b"2,99,99", 1_230_000_000) == ()
    assert window.read(b"4,4,3,-2.125", 1_422_000_000) == (
        (1_300_000_000, 3.0),
        (1_400_000_000, 4.0),
    )
    assert window.read(b"6,6,5,4", 1_680_000_000) == ((1_500_000_000, 5.0),)
    assert window.received == 5


def test_gap_and_truncated_input_never_fabricate_samples() -> None:
    window = SampleWindow(SampleBlock(1, 8), 0)
    for bad in (None, b"1,NaN", b"2,1e309", b"1,2,3", b"1,2" * 5000, b"123,1", b"1,-", b"0,0"):
        assert window.read(bad, 0) == ()
    assert window.read(b"2,broken,1", 2_000_000) == ((1_000_000, 1.0),)
    assert window.read(b"3,3,2", 3_000_000) == ((2_000_000, 2.0), (3_000_000, 3.0))
    assert window.read(b"8,8,7", 8_000_000) == ((7_000_000, 7.0), (8_000_000, 8.0))
    assert window.received == 5


@pytest.mark.parametrize("period,samples", [(100, 300), (0, 1), (1, 0), (1000, 90000)])
def test_block_declaration_is_validated_and_preserved(period: int, samples: int) -> None:
    doc = ExperimentDocument(
        id="capture",
        name="Sample capture",
        app_version="0.1.0.0",
        roles=(Role("meter", ProtocolRef("meter"), response_timeout_ms=500),),
        program=(SendStep(id="get", send=SendSpec(role="meter", command="read")),),
        series=(
            Series(
                "values",
                source=SeriesSource("meter", "read", "packet", SampleBlock(period, samples)),
            ),
        ),
    )
    if (period, samples) != (100, 300):
        assert any(e.code == "experiment.step_shape" for e in validate_static(doc))
        return
    codec = ExperimentCodec(importlib.import_module)
    assert codec.decode(codec.encode(codec.from_model(doc))).experiment == doc
