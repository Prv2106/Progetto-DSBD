"""Stock data collection service.

The collector periodically reads the distinct tickers followed by registered
users from MySQL, retrieves the latest price from Yahoo Finance through a
circuit breaker, stores the value in EUR and publishes an invalidation message
to the ``to-alert-system`` Kafka topic.

Each cycle also removes samples for tickers that are no longer followed and
keeps at most ``maximum_occurrences`` rows per ticker. Prometheus metrics are
exposed on port ``9999``.
"""

import pymysql
from datetime import datetime
import time
import yfinance as yf
import pytz
from circuit_breaker import CircuitBreakerOpenException, CircuitBreaker
import logging
import query_service
import command_service
import db_config
import json
from confluent_kafka import Producer
from create_topic import bootstrap_servers
import metrics


tz = pytz.timezone('Europe/Rome')

# Logger configuration.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Circuit breaker protecting calls to the external market-data API.
circuit_breaker = CircuitBreaker(f_threshold = 3, r_timeout= 20)
maximum_occurrences = 200  # Maximum number of Data rows retained per ticker.
last_tickers = []  # Tickers observed during the previous iteration.


# Kafka producer configuration.
producer_config = {
    'bootstrap.servers': ','.join(bootstrap_servers),
    'acks': 'all',
    'linger.ms': 0,  # Buffer messages for at most 0 ms before sending.
    'compression.type': 'gzip',
    'max.in.flight.requests.per.connection': 1,
    'retries': 3 ,
}

out_topic = 'to-alert-system'


def fetch_yfinance_data(ticker):
    """Fetches the latest closing price for a ticker from Yahoo Finance.

    An empty response, typically caused by an invalid ticker symbol, is treated
    as a soft error and returns ``0`` so that it does not trip the circuit
    breaker. Prices are converted from USD to EUR using a fixed exchange rate.

    Args:
        ticker: Stock ticker symbol.

    Returns:
        The closing price in EUR, or ``0`` when no data is available.

    Raises:
        Exception: When the external API call fails for a reason other than an
            empty result.
    """
    try:
        stock = yf.Ticker(ticker)

        # Retrieve the last day of historical data.
        data = stock.history(period="1d")

        # Invalid tickers produce an empty data frame; treat this as a soft
        # error rather than a circuit-breaker failure.
        if data.empty:
            return 0

        # The first row contains the closing price for the requested day.
        closing_price_usd = data['Close'].iloc[0]

        # USD to EUR conversion.
        usd_to_eur_rate = 0.9
        closing_price_eur = closing_price_usd * usd_to_eur_rate

        metrics.request_to_yf.labels(uservice="data-collector", hostname=metrics.HOSTNAME).inc()

        return closing_price_eur

    except Exception as e:
        # Network failures or an unreachable API are treated as hard errors.
        logger.error(f"Errore critico durante l'elaborazione del ticker {ticker}: {e}")
        raise Exception(f"Errore, codice di errore: {e}")


def fetch_ticker_from_db(conn):
    """Returns the distinct tickers followed by registered users.

    Args:
        conn: Open MySQL connection.

    Returns:
        A list of ticker symbols; an empty list is returned when the query
        fails or no users are registered.
    """
    try:
        service = query_service.QueryService()
        result = service.handle_get_distinct_users_ticker(query_service.GetDistinctUsersTickerQuery(conn))
        if not result:
            return []
        return result

    except Exception as e:
        logger.error(f"data_collector: Errore durante il recupero dei ticker dal db, codice di errore: {e}")
        return []


def delivery_report(err, msg, start_time):
    """Kafka delivery callback that records end-to-end production latency.

    Args:
        err: Delivery error reported by the producer, or ``None`` on success.
        msg: Delivered Kafka message.
        start_time: ``time.perf_counter()`` value captured before producing the
            message.
    """
    end_time = time.perf_counter()
    if err is not None:
        logger.error(f"delivery_report: Errore nella consegna del messaggio: {err}")
    else:
        latency = end_time - start_time
        metrics.production_latency.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).observe(latency)
        logger.info(f"delivery_report: Messaggio consegnato con successo al topic {msg.topic()} "
                    f"nella partizione {msg.partition()} con latenza {latency:.3f}s")


def data_collector():
    """Runs the collection loop indefinitely.

    The loop period is 2 minutes for the first 300 cycles and 1 hour
    afterwards. Each iteration opens a fresh database connection, prunes stale
    tickers, collects fresh prices and publishes a Kafka invalidation message.
    Recoverable errors are logged and the loop continues with the next cycle.
    """
    global last_tickers
    global start_time
    request_count = 0  # Controls the polling interval.

    while True:

        if request_count > 300:
            time.sleep(3600)  # Poll every hour.
        elif request_count <1:
            # Execute the first cycle immediately.
            pass
        else:
            time.sleep(120)  # Poll every 2 minutes.
        logger.info(f">>>>>>>>>>>>>>>>>>>>>>>>> Ciclo {request_count + 1}:")

        request_count += 1

        try:
            logger.info("data_collector: Tentativo di connessione al database...")
            # A new connection is opened for every cycle.
            with pymysql.connect(**db_config.db_config) as conn:
                logger.info("data_collector: Connessione al database riuscita")

                tickers = fetch_ticker_from_db(conn)
                logger.info(f"data_collector: Lista dei Ticker recuperati: {tickers}")

                if not tickers:
                    logger.info("data_collector: Nessun ticker trovato nella tabella Users")
                    last_tickers.clear()
                    continue

                # Remove data belonging to tickers that are no longer followed.
                for ticker in last_tickers:
                    if ticker not in tickers:
                        try:
                            service = command_service.CommandService()
                            service.handle_delete_tickers(command_service.DeleteTickerCommand(ticker,conn))
                            logger.info(f"data_collector: Ticker '{ticker}' rimosso dal database.")
                        except pymysql.MySQLError as e:
                            logger.error(f"data_collector: Errore durante l'eliminazione del ticker '{ticker}': {e}")
                            continue

                last_tickers = tickers[:]

                metrics.monitored_tickers.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).set(len(last_tickers))

                # Insert the latest value for every ticker.
                for ticker in tickers:
                    try:
                        price_in_eur = circuit_breaker.call(fetch_yfinance_data, ticker)

                    except CircuitBreakerOpenException as e:
                        logger.error(f"{e}")
                        continue
                    except Exception as e:
                        logger.error(f"{e}")
                        continue

                    timestamp = datetime.now(tz)

                    try:
                        service = command_service.CommandService()
                        service.handle_insert_tickers(command_service.InsertTickerCommand(timestamp,ticker,price_in_eur,conn))

                        service = query_service.QueryService()
                        count = service.handle_get_entry_count_by_ticker(query_service.GetEntryCountByTickerQuery(ticker,conn))

                        # Enforce the per-ticker retention limit.
                        if count > maximum_occurrences:
                            service = command_service.QueryService()
                            service.handle_delete_old_entries_by_ticker(command_service.DeleteOldEntryByTickerCommand(ticker,conn))

                        logger.info(f"data_collector: Ticker '{ticker}' aggiornato con successo, prezzo in uscita -> {price_in_eur:.2f} ({datetime.now(tz)})")

                    except pymysql.MySQLError as e:
                        logger.info(f"data_collector: Errore nelle query al database... Codice di errore: {e}")
                        continue

                # Publish an invalidation message for the alert pipeline.
                start_time = time.perf_counter()
                time.sleep(4)  # Artificial delay used to exercise the alerting path.
                producer.produce(out_topic, json.dumps(f"database aggiornato: {datetime.now(tz)}"), callback=lambda err, msg: delivery_report(err, msg, start_time))
                producer.flush()
                logger.info(f"data_collector: Messaggio prodotto {datetime.now(tz)}")

        except pymysql.MySQLError as e:
            logger.error(f"data_collector: Tentativo di connessione al database fallito, codice di errore: {e}")
            continue

        except Exception as e:
            logger.error(f"data_collector: Errore generico: {e}")
            continue


if __name__ == "__main__":
    # Expose Prometheus metrics for scraping.
    metrics.prometheus_client.start_http_server(9999)
    logger.info(f"Le metriche relative al Data Collector sono disponibili sull'interfaccia web di Prometheus")

    logger.info("data_collector: start...")
    time.sleep(30)
    producer = Producer(producer_config)
    data_collector()