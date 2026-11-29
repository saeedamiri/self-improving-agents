import pytest

from sia.agents.planner import order_subtasks
from sia.core.broker import EventBroker
from sia.schemas import Subtask, TaskGraph


def _graph(*subtasks: Subtask) -> TaskGraph:
    return TaskGraph(goal="g", subtasks=list(subtasks))


def test_order_respects_dependencies():
    graph = _graph(
        Subtask(id="s2", title="second", depends_on=["s1"]),
        Subtask(id="s1", title="first"),
        Subtask(id="s3", title="third", depends_on=["s1", "s2"]),
    )
    assert order_subtasks(graph) == ["s1", "s2", "s3"]


def test_order_detects_cycles():
    graph = _graph(
        Subtask(id="a", title="a", depends_on=["b"]),
        Subtask(id="b", title="b", depends_on=["a"]),
    )
    with pytest.raises(ValueError, match="circular"):
        order_subtasks(graph)


async def test_broker_pubsub_and_unsubscribe():
    broker = EventBroker()
    queue = broker.subscribe("r1")
    await broker.publish("r1", {"type": "x", "seq": 1})
    assert (await queue.get())["seq"] == 1

    broker.unsubscribe("r1", queue)
    await broker.publish("r1", {"type": "y", "seq": 2})
    assert queue.empty()
