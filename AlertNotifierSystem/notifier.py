"""Email notification service for threshold-crossing alerts.

The notifier is an independent Kafka consumer. Messages read from the
``to-notifier`` topic contain the recipient address, ticker symbol, alert
condition and observed value. For each message the service sends an email with:

* ``to``: user email address;
* ``subject``: ticker symbol;
* ``body``: description of the crossed threshold.

Messages are processed in batches of ten and offsets are committed manually
after each batch. Duplicate notifications for the same ticker, condition and
integer value are suppressed through an in-memory cache.
"""

from confluent_kafka import Consumer
import json
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import email_config
import time
from create_topic import bootstrap_servers
from circuit_breaker import CircuitBreakerOpenException, CircuitBreaker


# Logger configuration.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Circuit breaker protecting SMTP calls.
circuit_breaker = CircuitBreaker(f_threshold=3, r_timeout=20)

# Kafka consumer configuration with manual offset commits.
consumer_config = {
    'bootstrap.servers': ','.join(bootstrap_servers),
    'group.id': 'group1',
    'auto.offset.reset': 'earliest',
    'enable.auto.commit': False,
}

in_topic = 'to-notifier'

received_messages = []  # Buffer used while assembling a batch.


# Nested dictionary used to suppress redundant notifications.
# Key: user email. Value: dictionary with the last value, condition and ticker.
mail_cache = {}
# Example entry:
# {
#     'user@example.com': {
#         'value': 10,
#         'condition': 'higher',
#         'ticker': 'AMZN'
#     }
# }

def is_cache_outdated(email, value, condition_placeholder, ticker):
    """Checks whether a notification would duplicate the last sent one.

    The value is compared as an integer so that decimal fluctuations do not
    produce repeated notifications.

    Args:
        email: Recipient email address.
        value: Observed ticker value.
        condition_placeholder: Alert direction, either ``"higher"`` or
            ``"lower"``.
        ticker: Ticker symbol.

    Returns:
        ``False`` when an equivalent notification was already sent, ``True``
        when a new notification should be delivered.
    """
    if mail_cache is not None and email in mail_cache:
        old_value = int(mail_cache[email]['value'])  
        old_condition = mail_cache[email]['condition']
        old_ticker = mail_cache[email]['ticker']

        logger.info(f"Confronto cache: email={email},"
                    f"old_ticker={old_ticker}, new_ticker={ticker}, ," 
                    f"old_value={old_value}, new_value={int(value)},"
                    f"old_condition={old_condition}, new_condition={condition_placeholder}")

        if int(value) == old_value and condition_placeholder == old_condition and old_ticker == ticker:
            return False
    return True


def save_into_cache(email, value, condition_placeholder, ticker):
    """Records the last notification sent to a user.

    Args:
        email: Recipient email address.
        value: Observed ticker value.
        condition_placeholder: Alert direction, either ``"higher"`` or
            ``"lower"``.
        ticker: Ticker symbol.
    """
    if email not in mail_cache:
        mail_cache[email] = {}
    mail_cache[email]['value'] = int(value)
    mail_cache[email]['condition'] = condition_placeholder
    mail_cache[email]['ticker'] = ticker


def poll_loop():
    """Consumes messages from Kafka until interrupted.

    Each successfully processed batch is followed by a synchronous manual
    offset commit. The consumer is always closed on exit.
    """

    logger.info("In attesa di messaggi dal topic 'to-notifier'...")
    try:
        while True:
            # Poll for messages with a one-second timeout.
            msg = consumer.poll(1.0)

            if msg is None:
                continue

            if msg.error():
                logger.error(f"Errore del consumer: {msg.error()}")
                continue

            handle_msg(msg)

    except KeyboardInterrupt:
        logger.info("Consumatore interrotto dall'utente.")
    finally:
        consumer.close()


def handle_msg(msg):
    """Adds a message to the current batch and dispatches the batch when full.

    A batch is processed once it contains ten messages. Each message is
    validated, checked against the deduplication cache and, when required, sent
    through the SMTP circuit breaker. After processing, the batch is cleared
    and the consumer offset is committed synchronously.

    Args:
        msg: Kafka message containing a JSON alert payload.
    """
    try:
        data = json.loads(msg.value().decode('utf-8'))
        received_messages.append(data) 
        logger.info(f"lunghezza del batch: {len(received_messages)}")


        if len(received_messages) == 10:
            for message in received_messages:
                email = message['email']
                ticker = message['ticker']
                condition = message['condition']
                condition_placeholder = message['condition_placeholder'] 
                value = message['value']

                logger.info(f"Notifier: messaggio ricevuto: email={email}, ticker={ticker}, condition={condition}")
                logger.info(f"Dettagli messaggio: topic:{msg.topic()}, partizione:{msg.partition()}, offset:{msg.offset()}") 

                # Skip the notification when it duplicates the last one sent.
                ok = is_cache_outdated(email, value, condition_placeholder, ticker)
                attempts_count = 0
                if ok:
                    subject = f"Ticker: {ticker}"
                    body = f"{condition}!"

                    max_num_attempts = 5
                    while attempts_count < max_num_attempts:
                        try:
                            circuit_breaker.call(send_email, email, subject, body)
                            logger.info(f"Notifier: email inviata con successo a {email}")
                            break

                        except CircuitBreakerOpenException as e:
                            logger.error(f"{e}")
                            attempts_count +=1

                        except Exception as e:
                            logger.error(f"{e}")
                            attempts_count +=1

                    save_into_cache(email, value, condition_placeholder, ticker)
                else:
                    logger.info(f"Notifier: l'email non è stata mandata perchè ridondante! email={email}, ticker={ticker}")


                if attempts_count == 5:
                    logger.info(f"richiesta NON andata a buon fine (server SMTP non raggiungibile)")
                else:
                    logger.info(f"richiesta eseguita con successo")

            received_messages.clear()

            # Synchronous manual commit: wait for Kafka to acknowledge the
            # offset before processing the next batch.
            consumer.commit(asynchronous=False)
            logger.info(f"Offset committato manualmente dopo elaborazione del batch")


    except json.JSONDecodeError as e:
        logger.error(f"Errore nel parsing del messaggio: {e}")
    except KeyError as e:
        logger.error(f"Messaggio malformato, manca il campo: {e}")
    except Exception as e:
        logger.error(f"Errore durante l'elaborazione del messaggio: {e}")


def send_email(to_email, subject, body):
    """Sends a plain-text email through the configured SMTP server.

    The connection uses STARTTLS on port ``587`` and authenticates with the
    credentials from :mod:`email_config`.

    Args:
        to_email: Recipient email address.
        subject: Email subject.
        body: Plain-text email body.

    Raises:
        Exception: When the SMTP connection, authentication or delivery fails.
    """
    try:
        msg = MIMEMultipart()
        msg['From'] = email_config.email
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))

        logger.info("Connessione al server SMTP in corso...")
        with smtplib.SMTP(email_config.smtp_host, 587) as server:
            server.starttls()
            server.login(email_config.email, email_config.password)
            server.sendmail(email_config.email, to_email, msg.as_string())
    except Exception as e:
        logger.error(f"Errore durante l'invio dell'email: {e}")
        raise Exception(f"Errore, codice di errore: {e}")


if __name__ == "__main__":
    logger.info("Preparazione del notifier...")
    time.sleep(30)
    consumer = Consumer(consumer_config)
    consumer.subscribe([in_topic])
    poll_loop()