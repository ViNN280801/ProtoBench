"""The application and storage clients exchange the very same models and errors."""

from dataclasses import replace
from importlib import import_module

import pytest

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.domain.formats import descriptors, document, migrations, project
from protobench.domain.model import experiment, experiment_preflight
from protobench.domain.serial import SerialSettings
from protobench.domain.simulator import binding, protocol, scenario
from protobench.infrastructure import connection_tree, formats, receive_regex
from protobench.infrastructure.formats import device, ini, readers
from protobench_storage import (
    connection_tree as portable_tree,
    experiment as model,
    experiment_preflight as checks,
    formats as codecs,
    receive_regex as patterns,
)
from protobench_storage.formats import (
    descriptors as schema,
    device as devices,
    document as nodes,
    ini as ini_reader,
    migrations as steps,
    project as projection,
    readers as parsers,
)
from protobench_storage.simulator import (
    binding as compiler,
    protocol as simulator,
    scenario as validator,
)

pytestmark = pytest.mark.unit


def test_application_imports_keep_the_original_type_identities() -> None:
    assert formats.Codec is codecs.Codec
    assert formats.ExperimentCodec is codecs.ExperimentCodec
    assert formats.Document is codecs.Document
    assert formats.FormatError is document.FormatError is codecs.FormatError
    assert descriptors.RECORDS is schema.RECORDS
    assert document.Node is nodes.Node
    assert migrations.Migration is steps.Migration
    assert project.Projection is projection.Projection
    assert experiment.ExperimentDocument is model.ExperimentDocument
    assert experiment.SendStep is model.SendStep
    assert experiment_preflight.BoundProtocol is checks.BoundProtocol
    assert experiment_preflight.preflight is checks.preflight
    assert device.DeviceCodec is devices.DeviceCodec
    assert binding.compile_device is compiler.compile_device
    assert protocol.ProtocolDevice is simulator.ProtocolDevice
    assert scenario.validate_device is validator.validate_device
    assert ini.Ini is ini_reader.Ini
    assert readers.Budget is parsers.Budget
    assert connection_tree.parse is portable_tree.parse
    assert receive_regex.compile_pattern is patterns.compile_pattern


def test_embedded_protocol_reads_only_the_profile_payload() -> None:
    codec = codecs.Codec(import_module)
    profile = ConnectionProfile("Meter", ChannelDraft(SerialSettings(port="meter")))
    assert codec.embedded(profile) is None

    data = (
        b'{"format":"protobench.protocol","format_version":1,"app":{"version":"1.0.0.0"},'
        b'"protocol":{"id":"meter","name":"Meter"},'
        b'"defaults":{"layout":{"blocks":[]}},"commands":[]}'
    )
    assert codec.embedded(replace(profile, protocol=data)) == codec.decode(data)
    with pytest.raises(formats.FormatError) as caught:
        codec.embedded(replace(profile, protocol=b"{}"), source="meter.json")
    assert caught.value.problem.source == "meter.json"
    assert caught.value.problem.path == "format"
