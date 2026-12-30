"""Read existing v1 documents before testing interchange across file formats."""

import sys
import unittest
from importlib import import_module
from importlib.util import find_spec

from protobench_storage.experiment import ExperimentDocument, LogStep
from protobench_storage.formats import Codec, ExperimentCodec, FormatError
from protobench_storage.formats.device import DeviceCodec

PROTOCOL = (
    b'{"format":"protobench.protocol","format_version":1,"app":{"version":"1.2.3.4"},'
    b'"protocol":{"id":"meter","name":"Meter","x-note":{"label":"50%"}},'
    b'"defaults":{"layout":{"blocks":[{"id":"code","kind":"code"}]}},'
    b'"commands":[{"id":"read","name":"Read","code":"01","payload":[],"await":"none"}]}'
)
EXPERIMENT = (
    b'{"format":"protobench.experiment","format_version":1,"app":{"version":"1.2.3.4"},'
    b'"id":"run","name":"Run","roles":[{"id":"sensor","protocol":{"id":"meter"}}],'
    b'"program":[{"id":"note","kind":"log","message":"start"}]}'
)
DEVICE = (
    b'{"format":"protobench.device","format_version":1,"app":{"version":"1.2.3.4"},'
    b'"protocol":"meter","rules":[{"id":"first","command":"read","fault":"silence"}]}'
)


class DocumentTests(unittest.TestCase):
    def test_document_readers_work_without_the_desktop_or_drivers(self) -> None:
        forbidden = {"protobench", "PySide6", "shiboken6", "pyqtgraph", "serial", "usb", "hid"}
        self.assertEqual(forbidden.intersection(sys.modules), set())

    def test_projects_existing_models_and_retains_extensions(self) -> None:
        protocol = Codec(import_module).decode(PROTOCOL, source="meter.json")
        self.assertEqual(protocol.issues[0].source, "meter.json")
        self.assertEqual(protocol.issues[0].path, "protocol.x-note")
        self.assertEqual(protocol.root.tree()["protocol"]["x-note"], {"label": "50%"})
        codec = ExperimentCodec(import_module)
        model = codec.decode(EXPERIMENT).experiment
        self.assertIsInstance(model, ExperimentDocument)
        self.assertEqual(model.roles[0].protocol.id, "meter")
        self.assertEqual(model.program, (LogStep(id="note", message="start"),))
        self.assertEqual(codec.from_model(model).experiment, model)

    def check_interchange(self, fmt: str) -> None:
        for codec, data in (
            (Codec(import_module), PROTOCOL),
            (ExperimentCodec(import_module), EXPERIMENT),
            (DeviceCodec(import_module), DEVICE),
        ):
            with self.subTest(shape=codec.shape, fmt=fmt):
                original = codec.decode(data)
                document = codec.decode(codec.encode(original, fmt), fmt)
                self.assertEqual(codec.encode(document), data)
                self.assertEqual(document.digest, original.digest)

    def test_json_and_ini(self) -> None:
        for fmt in ("json", "ini"):
            self.check_interchange(fmt)

    @unittest.skipUnless(find_spec("yaml"), "PyYAML is optional")
    def test_yaml(self) -> None:
        self.check_interchange("yaml")

    def test_wrong_document_reports_source_and_path(self) -> None:
        with self.assertRaises(FormatError) as caught:
            ExperimentCodec(import_module).decode(PROTOCOL, source="meter.json")
        problem = caught.exception.problem
        self.assertEqual(problem.code, "experiment.wrong_kind")
        self.assertEqual(problem.path, "format")
        self.assertEqual(problem.source, "meter.json")


if __name__ == "__main__":
    unittest.main()
