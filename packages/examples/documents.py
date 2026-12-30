"""Build an experiment, convert it to INI and reopen the resulting JSON."""

from importlib import import_module

from protobench_storage.experiment import ExperimentDocument, LogStep, ProtocolRef, Role
from protobench_storage.formats import ExperimentCodec


def main() -> None:
    experiment = ExperimentDocument(
        id="warmup",
        name="Warmup",
        roles=(Role("sensor", ProtocolRef("thermometer")),),
        program=(LogStep(id="start", message="Begin measurement"),),
    )
    codec = ExperimentCodec(import_module)
    document = codec.from_model(experiment)
    ini = codec.encode(document, "ini")
    data = codec.encode(codec.decode(ini, "ini"), "json")
    restored = codec.decode(data)
    if restored.digest != document.digest:
        raise ValueError("The document changed during conversion")
    model = restored.experiment
    print(model.name, model.roles[0].protocol.id, model.program[0].id)


if __name__ == "__main__":
    main()
