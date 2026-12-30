"""Desktop paths share the packaged offline trace readers and writers."""

from pathlib import Path

from protobench.application.exchange import Capture, Record
from protobench.application.i18n.catalogue import Catalogue
from protobench.application.i18n.translator import Translator
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import capture, observation, observation_pcap, pcapng
from protobench_observation import capture as portable
from protobench_observation import observation_pcap as offline
from protobench_observation import pcapng as packets
from protobench_observation import traces


def test_desktop_uses_the_same_file_io() -> None:
    assert observation.read_trace is traces.read_trace
    assert observation.export_trace is traces.export_trace
    assert observation.TraceWriter is traces.TraceWriter
    assert observation.open_trace is traces.open_trace
    assert capture.Writer is portable.Writer
    assert capture.serialize is portable.serialize
    assert observation_pcap.read_pcap is offline.read_pcap
    assert pcapng.header is packets.header
    assert pcapng.packet is packets.packet
    assert pcapng.udp is packets.udp


def test_desktop_translator_and_bound_method_write_identical_text(tmp_path: Path) -> None:
    translator = Translator({"en": Catalogue("en", "en", {"reading": "{value} mV"})}, "en")
    row = Record(
        "s1",
        2,
        17,
        1_123_456_789,
        ChannelKind.USB,
        "event",
        event="reading",
        args=(("value", "2.75"),),
    )
    writer = capture.Writer(Capture(str(tmp_path), "s1", "txt", snapshot=(row,)), translator)
    assert writer.wait(2) and writer.progress.state == "done"
    (path,) = tmp_path.glob("*.txt")
    expected = b"00:00:01.123456 s1 usb event  2.75 mV\n"
    assert path.read_bytes() == expected
    assert portable.serialize(row, "txt", translator=translator.t) == expected
