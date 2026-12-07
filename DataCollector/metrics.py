"""Prometheus metric definitions for the data collector.

All metrics carry the ``uservice`` and ``hostname`` labels. Metric names and
help strings are part of the monitoring contract and must remain stable.
"""

from prometheus_client import Counter
from prometheus_client import Gauge
from prometheus_client import Histogram
import prometheus_client
import socket

# Hostname of the node running the data collector process.
HOSTNAME = socket.gethostname()
APP_NAME = "data_collector_exporter"


# Number of distinct tickers currently tracked in the database.
monitored_tickers = Gauge(
    'monitored_tickers',
    'numero di tutti i tickers (distinti) nel database',
    ['uservice', 'hostname']
)

# Distribution of Kafka production latency for the alert topic.
production_latency = Histogram(
    'production_latency',
    'Distribuzione della latenza di produzione del messaggio nel topic "to-alert-system"',
    ['uservice', 'hostname'],
    buckets=[0.1, 0.2, 0.5, 1.0, 2.0, 5.0]
)

# Volume of calls issued to the external Yahoo Finance API.
request_to_yf = Counter(
    'request_to_yf',
    'numero totale di richieste verso yahoo finance',
    ['uservice', 'hostname']
)