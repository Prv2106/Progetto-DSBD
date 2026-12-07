"""Prometheus metric definitions for the gRPC server.

All metrics carry the ``uservice`` and ``hostname`` labels so that multiple
service instances can be distinguished in PromQL queries. Metric names and
help strings are part of the monitoring contract and must remain stable.
"""

from prometheus_client import Counter
from prometheus_client import Gauge
from prometheus_client import Histogram
import prometheus_client
import socket

# Hostname of the node running the server process.
HOSTNAME = socket.gethostname()
APP_NAME = "server_exporter"


# System performance metrics.
response_time_seconds = Histogram(
    'response_time_seconds',
    'Distribuzione della latenza di risposta del server per ogni richiesta',
    ['uservice', 'hostname', 'function'],
    buckets=[0.1, 0.2, 0.5, 1.0, 2.0, 5.0]
)

# Cache effectiveness and saturation monitoring.
cache_size = Gauge(
    'cache_size',
    'numero di entry nella cache',
    ['uservice', 'hostname']
)

# Overall server load.
request_total = Counter(
    'request_total',
    'numero di richiesta totali ricevute dal server',
    ['uservice', 'hostname']
)

# Successful request ratio.
success_request = Counter(
    'success_request',
    'numero di richieste riuscite da parte del server',
    ['uservice', 'hostname']
)

# Security-oriented counter: a high value may indicate brute-force attempts.
login_failures_total = Counter(
    'login_failures_total',
    'numero di entry nella cache',
    ['uservice', 'hostname']
)
