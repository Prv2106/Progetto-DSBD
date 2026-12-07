"""Thread-safe circuit breaker implementation.

The breaker implements the classic three-state machine:

* ``CLOSED``: calls are forwarded to the wrapped function. Consecutive
  failures are counted and, once ``f_threshold`` is reached, the breaker moves
  to ``OPEN``.
* ``OPEN``: calls are rejected with :class:`CircuitBreakerOpenException` until
  ``r_timeout`` seconds have elapsed since the last failure.
* ``HALF_OPEN``: a limited set of calls is allowed through. ``s_threshold``
  consecutive successes close the breaker; a single failure reopens it.

A test mode (``test_mode``) injects failures through
:func:`unreliable_service` and is intended for state-transition testing only.
"""

from datetime import datetime
import time
import threading
import pytz
import logging
import random

tz = pytz.timezone('Europe/Rome')

# Logger configuration.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def unreliable_service():
    """Raises an exception with probability 0.7.

    Used exclusively by the circuit breaker test mode to simulate failures.
    """
    if random.random() > 0.3:
        logger.info("circuit_breaker: esecuzione metodo unreliable_service()")
        raise Exception("circuit_breaker: Test di errore")


class CircuitBreaker:
    """Circuit breaker guarding calls to an unreliable external service.

    Args:
        f_threshold: Number of consecutive failures that opens the circuit.
        r_timeout: Recovery timeout in seconds before entering ``HALF_OPEN``.
        e_exception: Exception type considered a failure.
    """

    def __init__(self, f_threshold = 3, r_timeout = 20, e_exception = Exception):
        self.state = "CLOSED"           # Initial state: all calls are allowed.
        self.f_threshold = f_threshold  # Failure count that opens the circuit.
        self.r_timeout = r_timeout      # Delay before attempting recovery.
        self.last_failure_time = None   # Timestamp of the last observed failure.
        self.f_count = 0                # Consecutive failure counter.
        self.lock = threading.Lock()    # Guards state transitions.
        self.e_exception = e_exception
        self.s_count = 0                # Consecutive success counter.
        self.s_threshold = 3            # Successes required to close the circuit.

        self.test_mode = False          # Forces state transitions for testing.
        self.t_threshold = 8            # Number of injected failures in test mode.
        self.t_count = 0                # Test counter.

    def call(self,func,*args):
        """Executes ``func(*args)`` according to the current breaker state.

        Args:
            func: Callable to invoke.
            *args: Positional arguments forwarded to ``func``.

        Returns:
            The value returned by ``func``.

        Raises:
            CircuitBreakerOpenException: If the circuit is open and the
                recovery timeout has not elapsed.
            Exception: Any exception raised by ``func`` that matches
                ``e_exception``; the circuit state is updated before re-raising.
        """
        logger.info(f"circuit_breaker: stato corrente del circuito -> {self.state}")

        with self.lock:
            if self.state == "OPEN":
                time_since_failure = time.time() - self.last_failure_time
                if time_since_failure >= self.r_timeout:
                    # Recovery timeout elapsed: allow a probe call.
                    self.state = "HALF_OPEN"
                    self.f_count = 0
                    logger.info("circuit_breaker: Recovery Timeout superato, nuovo stato -> HALF_OPEN")
                else:
                    raise CircuitBreakerOpenException("circuit_breaker: Il circuito è aperto... Chiamata rifiutata.")

            # The circuit is CLOSED or HALF_OPEN.
            try:
                # Test mode: inject failures to exercise state transitions.
                ################# TEST #########################
                if  (self.state == "CLOSED" or self.state == "HALF_OPEN") and self.test_mode and self.t_count <= self.t_threshold:
                    self.t_count += 1
                    logger.info(f"circuit_breaker: t_count aggiornato -> {self.t_count}")
                    unreliable_service()
                    result = func(*args)
                ################################################

                else:
                    result = func(*args)


            except self.e_exception as e:
                if self.state == "CLOSED":
                    self.last_failure_time = time.time()
                    self.f_count = self.f_count + 1
                    logger.error(f"circuit_breaker: Errore nella richiesta al servizio, failure_count -> {self.f_count}")
                    if self.f_count >= self.f_threshold:
                        logger.info("circuit_breaker: Soglia di failure superata, nuovo stato -> OPEN")
                        self.state = "OPEN"

                elif self.state == "HALF_OPEN":
                    logger.info(f"circuit_breaker: Richiesta fallita nello stato {self.state}, nuovo stato -> OPEN")
                    self.s_count = 0
                    self.last_failure_time = time.time()
                    self.state = "OPEN"
                raise e

            # The call succeeded.
            else:
                if self.state == "HALF_OPEN":
                    self.s_count += 1
                    if self.s_count >= self.s_threshold:
                        logger.info(f"circuit_breaker: Richieste eseguite con successo pari a {self.s_count}, nuovo stato -> CLOSED")
                        self.state = "CLOSED"
                        self.s_count = 0

                logger.info(f"circuit_breaker: richiesta eseguita con successo ({datetime.now(tz)})")
                return result


class CircuitBreakerOpenException(Exception):
    """Raised when a call is rejected because the circuit is open."""
    pass
