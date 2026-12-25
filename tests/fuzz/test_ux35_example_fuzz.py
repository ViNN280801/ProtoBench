"""Pure Hypothesis properties for the UX35 photometer example builders."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from protobench.application.photometer_example import (
    EXAMPLE_ROLE_ID,
    photometer_connection_profile,
    photometer_profile_draft,
    photometer_program_model,
)
from protobench.domain.devices import ChannelKind
from protobench.domain.model.experiment import ExperimentDocument, SendStep
from protobench.domain.model.experiment_preflight import path_escapes, validate_static
from protobench.domain.network import TcpSettings
from protobench.domain.simulator.world_protocol import photometer_protocol
from protobench.domain.validation import Level

VERSION = "0.1.0.0"
COMMAND_IDS = frozenset(c.id for c in photometer_protocol().commands)


@given(
    loop_count=st.integers(min_value=1, max_value=25),
    pause_ms=st.integers(min_value=1, max_value=2000),
    label=st.text(alphabet="abcdef0123456789 ", min_size=1, max_size=24),
)
def test_program_builder_roundtrip_fuzz(loop_count: int, pause_ms: int, label: str) -> None:
    model = photometer_program_model(
        f"Demo {label}".strip() or "Demo",
        VERSION,
        loop_count=loop_count,
        pause_ms=pause_ms,
    )
    errors = [i for i in validate_static(model) if i.level is Level.ERROR]
    assert errors == []
    rebuilt = ExperimentDocument.from_tree(model.to_tree())
    assert rebuilt.to_tree() == model.to_tree()
    for step in model.all_steps():
        if isinstance(step, SendStep):
            assert step.send.command in COMMAND_IDS
            assert step.send.role == EXAMPLE_ROLE_ID
    ref = model.roles[0].protocol
    assert ref.id and ref.file and not path_escapes(ref.file)


@given(port=st.integers(min_value=1, max_value=65535))
def test_profile_draft_valid_ports_fuzz(port: int) -> None:
    draft = photometer_profile_draft(port)
    assert draft.kind is ChannelKind.TCP_CLIENT
    assert isinstance(draft.settings, TcpSettings)
    assert draft.settings.host == "127.0.0.1" and draft.settings.port == port
    assert draft.error() == ""
    draft.check_identity()
    profile = photometer_connection_profile(f"Sim {port}", port)
    assert profile.channel == draft


@given(port=st.integers().filter(lambda p: not 1 <= p <= 65535))
def test_profile_draft_rejects_out_of_range_ports_fuzz(port: int) -> None:
    try:
        photometer_profile_draft(port)
    except ValueError:
        return
    raise AssertionError(f"accepted invalid port {port}")
