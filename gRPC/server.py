"""gRPC user-management server.

Exposes the ``UserService`` defined in ``usermanagement.proto`` over an
insecure gRPC channel. User records are persisted in MySQL through the CQRS
command and query services, while processed responses are cached in Redis to
provide at-most-once semantics across server replicas.

Prometheus metrics are exposed on port ``9999``.
"""

import grpc
from concurrent import futures
import usermanagement_pb2
import usermanagement_pb2_grpc
from threading import Lock
import pymysql
import logging
import time
import bcrypt
import command_service
import query_service
import db_config
import metrics
import redis
from google.protobuf.json_format import MessageToJson
from google.protobuf.json_format import Parse
import inspect



# Logger configuration.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Legacy in-process cache structures. Response caching is currently handled by
# Redis; these objects are retained for backward compatibility.
request_cache = {}
cache_lock = Lock()

# Redis connection used as the shared response cache.
rdb = redis.StrictRedis(host='redis', port=6379, db=0, decode_responses=True)


def handle_request_cache(request_id, user_id, response_class):
    """Retrieves a previously processed response from the Redis cache.

    Args:
        request_id: Unique identifier of the client request.
        user_id: Identifier of the requesting user.
        response_class: Protobuf message class used to deserialize the cached
            JSON payload.

    Returns:
        The deserialized protobuf response when a cache entry exists,
        otherwise ``None``. Deserialization failures are logged and treated as
        cache misses.
    """
    try:
        cached_response = rdb.hget(request_id, user_id)
        if cached_response:
            logger.info(f"Richiesta trovata in cache per UserID: {user_id}")

            # Deserialize the cached JSON back into a protobuf message.
            response = Parse(cached_response, response_class())
            return response
    except Exception as e:
        logger.error(f"Errore durante il recupero o la deserializzazione della risposta: {e}")

    return None

def save_into_cache(request_id, user_id, response):
    """Serializes a protobuf response and stores it in Redis.

    Entries are stored as a hash keyed by request identifier, with the user
    identifier as the field. When the total number of Redis keys exceeds
    ``max_cache_size``, the lexicographically smallest key is evicted and the
    resulting cache size is exported to the ``cache_size`` gauge.

    Args:
        request_id: Unique identifier of the client request.
        user_id: Identifier of the requesting user.
        response: Protobuf response message to cache.
    """
    max_cache_size = 300

    try:
        # Serialize the protobuf response to JSON.
        serialized_response = MessageToJson(response)

        # Store the JSON payload in Redis.
        rdb.hset(request_id, user_id, serialized_response)
        logger.info(f"Cache Redis aggiornata per RequestID: {request_id}, UserID: {user_id}")

        # Log the current content associated with this request identifier.
        cache_content = rdb.hgetall(request_id)
        logger.info(f"Contenuto attuale della cache per RequestID: {request_id}: {cache_content}")

        total_keys = len(rdb.keys())

        if total_keys > max_cache_size:
            # Eviction policy: remove the first key in lexicographic order.
            oldest_key = sorted(rdb.keys())[0]
            rdb.delete(oldest_key)
            logger.info(f"Rimossa la chiave più vecchia: {oldest_key}")

        metrics.cache_size.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).set(len(rdb.keys()))

        logger.info(f"Cache Redis totale: {total_keys} chiavi memorizzate.")

    except Exception as e:
        logger.error(f"Errore durante la serializzazione o memorizzazione della risposta in Redis: {e}")

def extract_metadata(context):
    """Extracts the client-supplied gRPC metadata from the call context.

    Args:
        context: gRPC server context for the current call.

    Returns:
        A tuple ``(user_id, request_id)``. Missing metadata entries default to
        ``"unknown"``.
    """
    metadata = dict(context.invocation_metadata())

    user_id = metadata.get('user_id', "unknown")
    request_id = metadata.get('request_id', "unknown")

    logger.info(f"Metadati ricevuti: UserId -> {user_id}, RequestID -> {request_id}")
    
    return user_id, request_id
    
def populate_db():
    """Seeds the ``Users`` table with demo accounts.

    The function retries until the inserts complete or MySQL reports a
    duplicate-entry error (error code ``1062``), which indicates that the
    database has already been initialized by a previous server start.
    Non-duplicate database errors are retried indefinitely; exceptions of other
    types propagate to the caller.
    """
    pwd = "1234"
    success = False
    while not success:
        try:
            # Open the database connection.
            conn = pymysql.connect(**db_config.db_config)
            service = command_service.CommandService()
            service.handle_register_user(command_service.RegisterUserCommand("provi.al2106@gmail.com", bcrypt.hashpw(pwd.encode('utf-8'), bcrypt.gensalt()).decode('utf-8'), "AAPL",150,200,conn))
            service.handle_register_user(command_service.RegisterUserCommand("peppeleocata@gmail.com", bcrypt.hashpw(pwd.encode('utf-8'), bcrypt.gensalt()).decode('utf-8'), "AMZN",300,-1,conn))
            service.handle_register_user(command_service.RegisterUserCommand("utente1@example.com", bcrypt.hashpw(pwd.encode('utf-8'), bcrypt.gensalt()).decode('utf-8'), "GOOG",-1,-1,conn))
            service.handle_register_user(command_service.RegisterUserCommand("utente2@example.com", bcrypt.hashpw(pwd.encode('utf-8'), bcrypt.gensalt()).decode('utf-8'), "TSLA",-1,-1,conn))
            service.handle_register_user(command_service.RegisterUserCommand("utente3@example.com", bcrypt.hashpw(pwd.encode('utf-8'), bcrypt.gensalt()).decode('utf-8'), "AMZN",-1,-1,conn))
            service.handle_register_user(command_service.RegisterUserCommand("utente4@example.com", bcrypt.hashpw(pwd.encode('utf-8'), bcrypt.gensalt()).decode('utf-8'), "AAPL",-1,-1,conn))
            success = True
        except pymysql.MySQLError as err:
            if err.args[0] == 1062:
                # The demo users already exist, so the database is initialized.
                success = True

        finally:
            # Close the connection, ignoring cleanup errors.
            try:
                conn.close()
            except:
                pass


class UserService(usermanagement_pb2_grpc.UserServiceServicer):
    """Implementation of the ``UserService`` gRPC contract.

    Every remote procedure first checks the Redis response cache using the
    ``request_id`` and ``user_id`` metadata. Cache hits return the previously
    stored response unchanged; cache misses execute the operation, record the
    relevant Prometheus metrics and store the response for subsequent retries.
    """

    def RegisterUser(self, request, context):
        """Registers a new user account.

        The password is hashed with bcrypt before persistence. Duplicate email
        addresses are reported through a ``success=False`` response rather than
        a gRPC error.

        Args:
            request: ``UserRegisterRequest`` containing email, password, ticker
                and optional low/high thresholds.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``UserResponse`` describing the outcome of the registration.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: RegisterUser")
        user_id, request_id = extract_metadata(context)
        
        # Return the cached response, if this request was already processed.
        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            # Deliberate delay used to exercise client-side timeout handling.
            time.sleep(1)
            return result

        # The following logic runs only for requests that are not cached.
        conn = None
        try:
            logger.info(f"Registrazione utente: {request.email}, Ticker: {request.ticker}")

            # Hash the password before storing it.
            hashed_password = bcrypt.hashpw(request.password.encode('utf-8'), bcrypt.gensalt())
            hashed_password_str = hashed_password.decode('utf-8')

            # Open the database connection.
            conn = pymysql.connect(**db_config.db_config)
           
            service = command_service.CommandService()
            service.handle_register_user(command_service.RegisterUserCommand(request.email, hashed_password_str, request.ticker,request.low_value,request.high_value,conn))

            response = usermanagement_pb2.UserResponse(success=True, message="Utente registrato con successo!")
            metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        except pymysql.MySQLError as err:
            if err.args[0] == 1062:
                # MySQL error 1062: duplicate entry for the unique email column.
                logger.error(f"Errore di duplicazione, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message="Errore: l'utente con questa email esiste già.")
            else:
                logger.error(f"Errore durante l'inserimento nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database: {err}")

        except ValueError as e:
            # Input validation failure raised by the command object.
            response = usermanagement_pb2.UserResponse(success=False, message= str(e))

        finally:
            if conn:
                conn.close()

            save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


    def LoginUser(self, request, context):
        """Authenticates a user against the stored bcrypt password hash.

        Args:
            request: ``UserLoginRequest`` containing email and password.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``UserResponse`` indicating whether the credentials are valid.
            Failed attempts increment the ``login_failures_total`` counter.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: LoginUser")
        user_id, request_id = extract_metadata(context)

        
        # Return the cached response, if this request was already processed.
        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Login utente: {request.email}")

                conn = pymysql.connect(**db_config.db_config)

                # The stored password hash is compared with the supplied password
                # only when the email address exists.

                service = query_service.QueryService()
                hashed_password_db = service.handle_get_user_password(query_service.GetUserPasswordQuery(request.email,conn))

                if hashed_password_db is None:
                    response = usermanagement_pb2.UserResponse(success=False, message="Email o password non corrette")
                    metrics.login_failures_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()
                else:
                    if isinstance(hashed_password_db, str):
                            hashed_password_db = hashed_password_db.encode('utf-8')

                    # Verify the supplied password against the stored hash.
                    if bcrypt.checkpw(request.password.encode('utf-8'), hashed_password_db):
                        response = usermanagement_pb2.UserResponse(success=True, message="Login effettuato con successo")
                        metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()
                    else:
                        response = usermanagement_pb2.UserResponse(success=False, message="Email o password non corrette")
                        metrics.login_failures_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except ValueError as e:
                logger.error(f"Errore bcrypt, codice di errore: {e}")
                response = usermanagement_pb2.UserResponse(success=False, message="Errore durante il controllo della password")
                metrics.login_failures_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database, codice di errore: {err}")
                metrics.login_failures_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


    def UpdateUser(self, request, context):
        """Changes the stock ticker followed by an existing user.

        Args:
            request: ``UserUpdateRequest`` containing the user email and the new
                ticker symbol.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``UserResponse`` describing the outcome of the update.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: UpdateUser")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Aggiornamento ticker utente: {request.email}, Ticker: {request.new_ticker}")

                conn = pymysql.connect(**db_config.db_config)
                service = command_service.CommandService()
                service.handle_update_user_ticker(command_service.UpdateUserTickerCommand(request.new_ticker, request.email,conn))

                response = usermanagement_pb2.UserResponse(success=True, message="Ticker aggiornato con successo!")
                metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database, codice di errore: {err}")

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response



    def DeleteUser(self, request, context):
        """Deletes the account identified by the supplied email address.

        Args:
            request: ``UserIdentifier`` containing the user email.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``UserResponse`` describing the outcome of the deletion.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: DeleteUser")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Eliminazione dell'utente: {request.email}")

                conn = pymysql.connect(**db_config.db_config)

                service = command_service.CommandService()
                service.handle_delete_user(command_service.DeleteUserCommand(request.email,conn))

                response = usermanagement_pb2.UserResponse(success=True, message="Eliminazione avvenuta con successo")
                metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database, codice di errore: {err}")

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


    def GetLatestValue(self, request, context):
        """Returns the most recent stored value for the user's ticker.

        Args:
            request: ``UserIdentifier`` containing the user email.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``StockValueResponse`` with timestamp, ticker and value when data
            is available; otherwise a ``success=False`` response.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione GetLatestValue")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Recupero ultimo valore del ticker seguito dall'utente: {request.email}")

                conn = pymysql.connect(**db_config.db_config)

                service = query_service.QueryService()
                result = service.handle_get_last_ticker_value(query_service.GetLastTickerValueQuery(request.email,conn))
                if result is None:
                    response = usermanagement_pb2.StockValueResponse(success = False, message = "Nessun valore disponibile per il ticker registrato")
                else:
                    timestamp, ticker, value = result
                    logger.info(f"timestamp: {timestamp}, ticker: {ticker}, value: {value}")
                    response = usermanagement_pb2.StockValueResponse(success = True, message = "Valore recuperato", timestamp = str(timestamp), ticker = ticker, value = float(value))
                    metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.StockValueResponse(success=False, message=f"Errore database, codice di errore: {err}")

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


    def GetAverageValue(self, request, context):
        """Computes the average of the most recent values for the user's ticker.

        When fewer rows than requested are available, the average is computed
        over the available rows and the response message reports the actual
        number of values used.

        Args:
            request: ``AverageRequest`` containing the user email and the number
                of most recent values to aggregate.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``AverageResponse`` containing the ticker and the computed average,
            or a ``success=False`` response when no data is available.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: GetAverageValue")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Recupero media degli ultimi {request.num_values} valori del ticker seguito dall'utente: {request.email}")

                conn = pymysql.connect(**db_config.db_config)

                service = query_service.QueryService()
                result = service.handle_get_average_ticker_value(query_service.GetAverageTickerValueQuery(request.email, request.num_values,conn))
                if result is None:
                    response = usermanagement_pb2.AverageResponse(success = False, message = "Nessun valore disponibile per il ticker registrato")
                else:
                    ticker, average = result
                    logger.info(f"ticker: {ticker}, average: {average}")

                    # Count the stored rows to detect a request larger than the
                    # available history.
                    service = query_service.QueryService()
                    count = service.handle_get_ticker_count_by_user(query_service.GetTickerCountByUserQuery(request.email,conn))

                    note_text = ''
                    if count < request.num_values:
                        note_text = f" N.B: il valore inserito ({request.num_values}) è maggiore al massimo numero di valori presenti nel database ({count}), la media verrà calcolata per {count} valori"

                    response = usermanagement_pb2.AverageResponse(success=True, message=f"Media recuperata con successo {note_text}", ticker = ticker, average = float(average))
                    metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.AverageResponse(success=False, message=f"Errore database, codice di errore: {err}")

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response



    def UpdateLowValue(self, request, context):
        """Updates the lower alert threshold for a user.

        The command validates the new threshold against the currently stored
        upper threshold. A value of ``-1`` clears the threshold.

        Args:
            request: ``LowThresholdRequest`` containing the user email and the
                new lower threshold.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``UserResponse`` describing the outcome of the update.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: UpdateLowValue")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Aggiornamento low_value utente: {request.email}, low_value: {request.low_value}")

                conn = pymysql.connect(**db_config.db_config)

                # Read the current upper threshold to validate the new lower one.
                service = query_service.QueryService()
                high_value = service.handle_get_high_value_by_user(query_service.GetHighValueByUserQuery(request.email,conn))

                service = command_service.CommandService()
                service.handle_update_low_value_by_user(command_service.UpdateLowValueByUserCommand(request.email, request.low_value, high_value,conn))

                response = usermanagement_pb2.UserResponse(success=True, message="low_value aggiornato con successo!")
                metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database, codice di errore: {err}")
            except ValueError as e:
                response = usermanagement_pb2.UserResponse(success=False, message= str(e))

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


    def UpdateHighValue(self, request, context):
        """Updates the upper alert threshold for a user.

        The command validates the new threshold against the currently stored
        lower threshold. A value of ``-1`` clears the threshold.

        Args:
            request: ``HighThresholdRequest`` containing the user email and the
                new upper threshold.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``UserResponse`` describing the outcome of the update.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: UpdateHighValue")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                logger.info(f"Aggiornamento high_value utente: {request.email}, low_value: {request.high_value}")

                conn = pymysql.connect(**db_config.db_config)

                # Read the current lower threshold to validate the new upper one.
                service = query_service.QueryService()
                low_value = service.handle_get_low_value_by_user(query_service.GetLowValueByUserQuery(request.email,conn))

                service = command_service.CommandService()
                service.handle_update_high_value_by_user(command_service.UpdateHighValueByUserCommand(request.email, request.high_value, low_value,conn))

                response = usermanagement_pb2.UserResponse(success=True, message="high_value aggiornato con successo!")
                metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database, codice di errore: {err}")

            except ValueError as e:
                response = usermanagement_pb2.UserResponse(success=False, message= str(e))

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


    def ShowDetails(self, request, context):
        """Returns the ticker and alert thresholds configured for a user.

        Args:
            request: ``UserIdentifier`` containing the user email.
            context: gRPC context carrying ``user_id`` and ``request_id``
                metadata.

        Returns:
            ``DetailsResponse`` with ticker, lower threshold and upper
            threshold. A value of ``-1`` indicates an unset threshold.
        """
        start_time = time.time()
        metrics.request_total.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

        logger.info("Funzione richiesta: ShowDetails")
        user_id, request_id = extract_metadata(context)

        result = handle_request_cache(request_id, user_id, usermanagement_pb2.UserResponse)
        if result:
            return result
        else:
            try:
                conn = pymysql.connect(**db_config.db_config)

                service = query_service.QueryService()
                ticker,low_value,high_value = service.handle_get_user_details(query_service.GetUserDetailsQuery(request.email,conn))

                response = usermanagement_pb2.DetailsResponse(success=True, ticker = ticker, low_value = low_value, high_value = high_value)
                metrics.success_request.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME).inc()

            except pymysql.MySQLError as err:
                logger.error(f"Errore nel database, codice di errore: {err}")
                response = usermanagement_pb2.UserResponse(success=False, message=f"Errore database, codice di errore: {err}")

            except ValueError as e:
                response = usermanagement_pb2.UserResponse(success=False, message= str(e))

            finally:
                conn.close()

                save_into_cache(request_id, user_id, response)

        function_name = inspect.currentframe().f_code.co_name
        metrics.response_time_seconds.labels(uservice=metrics.APP_NAME, hostname=metrics.HOSTNAME, function = function_name).observe(time.time() - start_time)
        return response


def initialize():
    """Prepares the database before the gRPC server starts accepting calls.

    Raises:
        Exception: Propagated from :func:`populate_db` to abort startup when the
            database cannot be initialized.
    """
    try:
        populate_db()
        logger.info("Database inizializzato correttamente.")
    except Exception as e:
        logger.error(f"Errore durante l'inizializzazione del database: {e}")
        raise


def serve():
    """Starts the gRPC server and blocks until it terminates.

    A thread pool of ten workers serves incoming calls on port ``50051`` over
    an insecure channel.
    """
    try:
        initialize()
        server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
        usermanagement_pb2_grpc.add_UserServiceServicer_to_server(UserService(), server)

        server.add_insecure_port('[::]:50051')
        logger.info("Server in ascolto sulla porta 50051...")
        server.start()
        server.wait_for_termination()

    except Exception as e:
        logger.error(f"Errore durante l'avvio del server: {e}")


if __name__ == '__main__':
    # Expose Prometheus metrics for scraping.
    metrics.prometheus_client.start_http_server(9999)
    logger.info(f"Le metriche relative al Server gRPC sono disponibili sull'interfaccia web di Prometheus")
    serve()