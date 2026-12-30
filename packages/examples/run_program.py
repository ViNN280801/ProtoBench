"""Read a virtual thermometer three times at 100 ms intervals without a device."""

from collections.abc import Mapping

from protobench_engine.runner import DryRunDriver, DryRunReply, ProgramRunner, RunOutcome
from protobench_frames.expr import Value
from protobench_storage.experiment import (
    ExperimentDocument,
    LoopStep,
    ProtocolRef,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
)


def thermometer(
    role: str, command: str, params: Mapping[str, Value], sent_ns: int
) -> DryRunReply | None:
    if role != "probe" or command != "read":
        return None
    return DryRunReply({"value": 20.0 + sent_ns / 1_000_000_000})


def main() -> None:
    read = SendStep(id="read", send=SendSpec("probe", "read"))
    save = RecordStep(id="save", series=("temperature",))
    program = ExperimentDocument(
        "temperature",
        "Temperature",
        roles=(Role("probe", ProtocolRef("thermometer"), response_timeout_ms=50),),
        series=(Series("temperature", unit="C", source=SeriesSource("probe", "read", "value")),),
        program=(LoopStep(id="cycle", count=3, period_ms=100, steps=(read, save)),),
    )
    runner = ProgramRunner.start(program, now=0, bindings={"probe": "virtual"})
    driver = DryRunDriver(runner, clock_ns=0, latency_ms=5, responder=thermometer)
    result = driver.run()
    if result.outcome is not RunOutcome.COMPLETED:
        raise RuntimeError(result.outcome.value)
    for record in driver.records:
        temperature = record.values["temperature"]
        if not isinstance(temperature, float):
            raise ValueError("Expected a temperature reading in degrees Celsius")
        print(f"{record.at_ns / 1_000_000:g} ms  {temperature} C")


if __name__ == "__main__":
    main()
