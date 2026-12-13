"""Durable routes for the ClickHouse ingestion workers."""
from kombu import Exchange, Queue

from listenbrainz.rabbitmq import QUORUM_QUEUE_ARGUMENTS


def _queue(name, exchange, routing_key):
    return Queue(name, exchange=exchange, routing_key=routing_key, durable=True, queue_arguments={
        **QUORUM_QUEUE_ARGUMENTS,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": name + ".dead",
    })


def mapper_queue(config):
    name = config.get("CLICKHOUSE_MAPPER_QUEUE", "clickhouse_mapper")
    return _queue(name, Exchange(config["UNIQUE_EXCHANGE"], "fanout", durable=True), "")


def _direct_queue(name):
    return _queue(name, Exchange(name, "direct", durable=True), name)


def mapped_queue(config):
    return _direct_queue(config.get("CLICKHOUSE_MAPPED_QUEUE", "clickhouse_mapped"))


def delete_queue(config):
    return _direct_queue(config.get("CLICKHOUSE_DELETE_QUEUE", "clickhouse_deletes"))


def dead_letter_queue(queue):
    return Queue(queue.name + ".dead", durable=True, queue_arguments=QUORUM_QUEUE_ARGUMENTS)


def publish_confirmed(producer, queue, body, *, declare=(), direct_to_queue=False):
    """Publish on a confirm-enabled pyamqp connection. An unroutable return raises."""
    producer.publish(body, exchange="" if direct_to_queue else queue.exchange,
                     routing_key=queue.name if direct_to_queue else queue.routing_key,
                     declare=[dead_letter_queue(queue), queue, *declare], mandatory=True, retry=False,
                     delivery_mode=2, content_type="application/octet-stream",
                     content_encoding="binary", confirm_timeout=30)
