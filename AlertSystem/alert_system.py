"""Threshold evaluation and alert-dispatch service.

The alert system is an independent Kafka consumer. Each message received on the
``to-alert-system`` topic triggers a database scan. For every user whose latest
ticker value is above the upper threshold or below the lower threshold, a
message containing the email address, ticker, condition and value is published
to the ``to-notifier`` topic.
"""

from confluent_kafka import Consumer, Producer
import pymysql
import json
import logging
import db_config
import query_service
from datetime import datetime
import pytz
import time
from create_topic import bootstrap_servers


tz = pytz.timezone('Europe/Rome')

# Logger configuration.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Kafka consumer configuration with manual offset commits.
consumer_config = {
    'bootstrap.servers': ','.join(bootstrap_servers),
    'group.id': 'group1',
    'auto.offset.reset': 'earliest',
    'enable.auto.commit': False,
}

producer_config = {
    'bootstrap.servers': ','.join(bootstrap_servers),
    'acks': 'all',
    'linger.ms': 500,  # Wait up to 500 ms to batch messages.
    'compression.type': 'gzip',
    'max.in.flight.requests.per.connection': 1,
    'retries': 3,
}

in_topic = 'to-alert-system'
out_topic = 'to-notifier'
start_time = 0  # Timestamp used for production-latency tracking.


def poll_loop():
    """Consumes invalidation messages and dispatches alerts until interrupted.

    The message payload is not inspected: its presence guarantees that the data
    collector has completed a database update. After each successful scan the
    consumer offset is committed synchronously.
    """
    logger.info("In attesa di messaggi dal topic 'to-alert-system'...")
    try:
        while True:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                print(f"Consumer error: {msg.error()}")
                continue

            logger.info(f"Messaggio recuperato: {json.loads(msg.value().decode('utf-8'))}")
            logger.info(f"Dettagli messaggio: topic:{msg.topic()}, partizione:{msg.partition()}, offset:{msg.offset()}")

            scan_database_and_notify()

            consumer.commit(asynchronous=False)
            logger.info(f"Offset committato manualmente. topic:{msg.topic()}, partizione:{msg.partition()}, offset:{msg.offset()}")

    except KeyboardInterrupt:
        print("Consumatore interrotto dall'utente.")
    except Exception as e:
        logger.error(f"Errore durante il polling, codice di errore: {e}")
    finally:
        consumer.close()


def check_condition(value, low, high):
    """Determines whether the observed value crossed the configured thresholds.

    Args:
        value: Latest ticker value.
        low: Lower threshold; ``-1`` when unset.
        high: Upper threshold; ``-1`` when unset.

    Returns:
        ``True`` when the alert corresponds to an upper-threshold crossing,
        ``False`` when it corresponds to a lower-threshold crossing.
    """
    higher = False
    if low > -1 and high > -1:
        if value > high:
            higher = True
        elif value < low:
            higher = False
    elif low == - 1 and high > -1:
        higher = True
    else:
        higher = False
    return higher


def delivery_report(err, msg):
    """Kafka delivery callback that logs production latency.

    Args:
        err: Delivery error reported by the producer, or ``None`` on success.
        msg: Delivered Kafka message.
    """
    end_time = time.time()
    if err is not None:
        logger.error(f"delivery_report: Errore nella consegna del messaggio: {err}")
    else:
        latency = end_time - msg.timestamp()[1] / 1000
        logger.info(f"delivery_report: Messaggio consegnato con successo al topic {msg.topic()} "
                    f"nella partizione {msg.partition()} con latenza {latency:.3f}s")


def scan_database_and_notify():
    """Scans the database and publishes one alert message per crossing user.

    The query returns the latest sample for each user whose value is outside the
    configured thresholds. Each matching row is serialized as JSON and produced
    to the ``to-notifier`` topic; the producer is flushed after every message to
    guarantee delivery ordering.
    """
    global start_time
    try:
        conn = pymysql.connect(**db_config.db_config)

        service = query_service.QueryService()
        results = service.handle_get_distinct_users_values(query_service.GetDistinctUsersValuesQuery(conn))
        logger.info(f"\nRESULTS:\n {results}")
        for email, ticker, value, low, high in results:
                is_higher = check_condition(value, low, high)
                message = {
                    "email": email,
                    "ticker": ticker,
                    "condition": f"Aggiornamento {datetime.now(tz)}:\nIl valore di {ticker} ({value}) è salito al di sopra della soglia da te indicata ({high})" if is_higher else f"Aggiornamento {datetime.now(tz)}:\nIl valore di {ticker} ({value}) è sceso al di sotto della soglia da te indicata ({low})",
                    "condition_placeholder": "higher" if is_higher else "lower",
                    "value": float(value)
                }
                logger.info(f"Preparazione per inviare il messaggio: {message}")

                start_time = time.time()
                producer.produce(out_topic, json.dumps(message), callback=delivery_report)

                logger.info("Invio messaggio al producer Kafka...")
                producer.flush()
                logger.info(f"Notifica inviata: {message}")

    except pymysql.MySQLError as e:
        logger.error(f"Errore durante la scansione del database: {e}")
    finally:
        conn.close()


if __name__ == "__main__":
    logger.info("Preparazione dell'alert system...")
    time.sleep(30)

    consumer = Consumer(consumer_config)
    producer = Producer(producer_config)

    consumer.subscribe([in_topic])
    poll_loop()
