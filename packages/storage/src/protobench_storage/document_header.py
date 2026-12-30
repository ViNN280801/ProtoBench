"""Shared format identifiers and writer version syntax for portable documents."""

KIND = "protobench.protocol"
EXPERIMENT_KIND = "protobench.experiment"
DEVICE_KIND = "protobench.device"
VERSION = 1
WRITER_PATTERN = r"^[0-9]+(?:\.[0-9]+){3}(?![\s\S])"
