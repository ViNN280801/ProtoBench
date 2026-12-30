# protobench-core

Shared contracts for Python 3.12 and 3.13. This package defines channel
kinds and structured validation issues. Its only runtime dependency is
the Python standard library. Selecting a channel kind opens no device.

```python
from protobench_core import ChannelKind, Level, issue

problem = issue("example.missing_port", path="port", channel=ChannelKind.SERIAL.value)
assert problem.level == Level.ERROR
assert problem.arguments() == {"channel": "serial"}
```

The caller provides the message catalogue for issue codes. The example uses
a key defined by the caller. The desktop application and `protobench-frames`
share these types.

The MIT license and copyright notice are in `LICENSE`.
