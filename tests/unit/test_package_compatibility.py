"""Compatibility between the desktop import paths and standalone frame packages."""

from importlib import import_module

import pytest

import protobench_core as core
import protobench_frames as frames
from protobench_frames import checksums as frame_checksums
from protobench.application import frame_engine
from protobench.domain import checksums, devices, receive, validation
from protobench.domain.model import layout, protocol, types
from protobench.domain.resolve import resolver


def test_shared_channel_and_validation_types() -> None:
    assert devices.ChannelKind is core.ChannelKind is frames.ChannelKind
    assert validation.Issue is core.Issue is frames.Issue
    assert validation.Level is core.Level is frames.Level
    assert validation.issue is core.issue is frames.issue
    assert all(isinstance(kind, core.ChannelKind) for kind in devices.KIND_ORDER)


def test_frame_types_and_operations_have_one_implementation() -> None:
    assert protocol.Protocol is frames.Protocol
    assert receive.Received is frames.Received
    assert receive.ResponsePlan is frames.ResponsePlan
    assert types.Invalid is frames.Invalid
    assert checksums.CrcParams is frames.CrcParams
    assert checksums.algorithm is frames.algorithm
    assert resolver.resolve is frames.resolve_command
    assert frame_engine.resolve_and_build is frames.resolve_and_build
    assert frame_engine.build_frame is frames.build_frame


def test_layout_checksum_and_algorithm_contract_stay_distinct() -> None:
    assert layout.Checksum is frames.Checksum
    assert checksums.Checksum is frame_checksums.Checksum
    assert len({layout.Checksum, checksums.Checksum}) == 2


def test_desktop_protocol_round_trips_through_standalone_framer() -> None:
    blocks = (layout.Code("opcode"), frames.Const("data", b"BC"))
    model = protocol.Protocol(
        blocks=blocks,
        commands=(frames.Command("echo", b"A", response=blocks),),
        settings=protocol.Settings(receive=frames.Receive("fixed", size=3)),
    )
    command = frames.resolve_command(model, "echo", channel=devices.ChannelKind.SERIAL)
    built = frame_engine.build_frame(command)
    assert built.wire == b"ABC"
    framer = receive.ResponsePlan.for_command(command).create_framer()
    assert isinstance(framer, frames.ResponseFramer)
    assert framer.feed(built.wire[:1], 10) == []
    (packet,) = framer.feed(built.wire[1:], 20)
    assert isinstance(packet, frames.Received)
    assert packet.matches and packet.problem is None
    assert packet.wire == built.wire
    assert framer.finish(30) == []

    failed = frames.resolve_and_build(model, "unknown")
    assert not failed.wire
    assert isinstance(failed.issues[0], validation.Issue)


# Freeze the original public names independently of both sides of the migration.
_DOMAIN_EXPORTS = {
    "checksums": (
        "CATALOGUE MAX_CUSTOM_WIDTH CatalogueEntry Checksum CrcParams Rejected algorithm "
        "catalogue_entry crc_algorithm make_crc_params names reverse_words"
    ),
    "checksums.base": (
        "Checksum Rejected as_bytes byte_size is_int is_flag HEX_DIGITS_SHOWN format_hex"
    ),
    "checksums.catalogue": "Row ROWS",
    "checksums.crc": (
        "MAX_CUSTOM_WIDTH reflect CrcParams make_crc_params table_crc Crc CrcHqx Crc32Reflected "
        "crc_algorithm"
    ),
    "checksums.registry": "CatalogueEntry CATALOGUE names catalogue_entry algorithm",
    "checksums.sums": "sum8 sum16 xor8 lrc8 rfc1071 fletcher16 adler32 Sum SUMS",
    "checksums.transforms": "reverse_words",
    "expr": (
        "BUILTINS CONSTANTS DEFAULT_LIMITS Budget CallSite ChecksumHook Clock Code Counter "
        "Environment ExprError Expression FixedClock Function FunctionRegistry Limits Mode Node "
        "StepCounter UNITS_PER_STEP Value evaluate parse"
    ),
    "expr.errors": "Code INTERNAL_FAILURES ExprError",
    "expr.evaluator": "CONSTANTS evaluate HINT_NAME_CHARS HINT_CANDIDATES nearest",
    "expr.functions": (
        "Mode Counter Clock ChecksumHook StepCounter FixedClock Environment CostedChecksumHook "
        "CallSite Impl Function FunctionRegistry ENCODINGS BUILTINS"
    ),
    "expr.lexer": "Tok Token KEYWORDS RESERVED char_class is_surrogate surrogate_error tokenize",
    "expr.limits": "Limits MAX_DEPTH MAX_BITS DEFAULT_LIMITS UNITS_PER_STEP Budget",
    "expr.nodes": (
        "Value Literal Name Unary Binary Logic Conditional Call Index Slice Node children"
    ),
    "expr.parser": (
        "BP_IF BP_OR BP_AND BP_NOT BP_CMP BP_UNARY BP_POWER BINARY_BP COMPARISONS Expression parse"
    ),
    "expr.values": (
        "type_name is_number is_int checked_int checked_float check_size check_text checked"
    ),
    "frame.buffer": "ByteOrigin Snapshot escape_scheme Buffer",
    "frame.builder": (
        "Context BuiltFrame length_bytes checksum_algorithm checksum_bytes DEFAULT_CONTEXT build"
    ),
    "frame.escape": "EscapeScheme make_escape_scheme xor_scheme SLIP HDLC DLE PRESETS",
    "frame.values": "MAX_EXPANSION_STEPS RESERVED_PARAMS Context names Values",
    "model.layout": (
        "MAX_FRAME Order SpanRange Size TextFormat Const Raw Code Payload Field Address BitField "
        "Bits Length Checksum Repeat Block PatchLiteral Property Set Insert Remove Move "
        "Operation default_escape_bounds"
    ),
    "model.protocol": (
        "Timing Receive Escaping Settings Overrides Variant Group Parameter Table Match Command "
        "Protocol"
    ),
    "model.rules": "SetByte InsertBytes RemoveBytes ByteRule",
    "model.types": "Invalid reject bounded represent encode decode",
    "receive": (
        "BlockValue ResponseFramer ResponsePlan ReceivePlan validate_receive Deframer Received"
    ),
    "receive.decoder": "Reading response",
    "receive.fields": (
        "MAX_REPEAT_DEPTH MAX_REPEAT_COUNT MAX_FRAME_NODES MAX_UNIT MAX_SEPARATOR BlockValue "
        "DecodeResult cached_expression finite_number DecodeShared LayoutDecoder "
        "has_free_position"
    ),
    "receive.framer": "ResponseFramer",
    "receive.matcher": "ResponseMatcher",
    "receive.response": "ResponsePlan",
    "receive.settings": (
        "Search Compiler MAX_TIMEOUT_MS MAX_PATTERN DEFAULT_GAP_MS length_width target width "
        "Window validate_receive Trailer Marker ReceivePlan"
    ),
    "receive.stream": "Received Framer Deframer",
    "resolve.layout": "valid_id Layout",
    "resolve.resolver": "ResolvedCommand NO_OVERRIDES resolve",
}


@pytest.mark.parametrize("module", _DOMAIN_EXPORTS)
def test_domain_imports_retain_public_objects(module: str) -> None:
    desktop = import_module(f"protobench.domain.{module}")
    library = import_module(f"protobench_frames.{module}")
    exports = _DOMAIN_EXPORTS[module].split()
    for name in exports:
        assert getattr(desktop, name) is getattr(library, name), name
    if module in {"checksums", "expr"}:
        assert desktop.__all__ == exports
