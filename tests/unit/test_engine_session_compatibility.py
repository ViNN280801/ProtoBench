"""Legacy session imports retain one runtime identity across package boundaries."""

from protobench.application.transport import delivery, lease, ports, session
from protobench.domain import transport
from protobench.infrastructure.transports import timing, worker
import protobench_engine as engine
from protobench_engine import timing as engine_timing, transport as engine_transport
from protobench_frames import events
from protobench_observation import events as observed


def test_session_workers_and_delivery_use_the_library_implementations() -> None:
    assert session.ChannelSession is engine.ChannelSession
    assert session.Transaction is engine.Transaction
    assert session.EventKind is engine.EventKind
    assert lease.Lease is engine.Lease
    assert ports.WorkerFactory is engine.WorkerFactory
    assert ports.WorkerBinding is engine.WorkerBinding
    assert ports.ChannelWorkerPort is engine.ChannelWorkerPort
    assert delivery.SessionDelivery is engine.SessionDelivery
    assert worker.ChannelWorker is engine.ChannelWorker
    assert worker.ReconnectPolicy is engine.ReconnectPolicy
    assert timing.scheduled_wait is engine_timing.scheduled_wait
    assert transport.SendRequest is engine_transport.SendRequest
    assert transport.SessionClosed is engine_transport.SessionClosed


def test_observers_and_sessions_share_frame_events() -> None:
    assert observed.Frame is transport.Frame is engine_transport.Frame is events.Frame
    assert observed.Rx is transport.Rx is engine_transport.Rx is events.Rx
    assert observed.Tx is transport.Tx is engine_transport.Tx is events.Tx
    assert observed.TxStatus is transport.TxStatus is engine.TxStatus is events.TxStatus
    assert observed.ChannelState is transport.ChannelState is events.ChannelState
    assert engine.ChannelState is events.ChannelState
    assert observed.TransactionDone is transport.TransactionDone is events.TransactionDone
    assert engine_transport.TransactionDone is events.TransactionDone
