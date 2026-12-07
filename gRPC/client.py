"""Interactive command-line client for the gRPC ``UserService``.

The client exposes an unauthenticated menu for registration and login, and an
authenticated menu for account management, ticker updates and stock data
retrieval. Every remote call sends ``user_id`` and ``request_id`` metadata so
that the server can de-duplicate requests through the Redis cache.

The server endpoint is selected through the required ``port`` command-line
argument.
"""

import grpc
import usermanagement_pb2
import usermanagement_pb2_grpc
import uuid
import argparse
import time

max_attempts = 20  # Maximum number of retransmission attempts per request.
max_retries = 20  # Maximum number of reconnection attempts.
retry_interval = 5  # Delay in seconds between reconnection attempts.

# Global authentication state. An empty string means that no user is logged in;
# any other value is the email address of the authenticated user.
email = ''


def register_user(stub, channel):
    """Prompts for registration data and invokes the ``RegisterUser`` RPC.

    Optional low and high thresholds are collected interactively. Negative
    thresholds other than ``-1`` are discarded before the call.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    global email

    # Collect the data required for registration.
    email = input("Inserisci la tua email: ")
    password = input("Inserisci la tua password: ") 
    ticker = input("Inserisci il ticker del tuo investimento: ")
    low_value = -1
    high_value = -1

    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4()))
    ]

    print("****PARAMETRI OPZIONALI****")

    while True:
        condition = input("Vuoi inserire una soglia minima? [s/n]: ")
        if condition == "s" or condition == "S":
            low_value = float(input("inserisci valore soglia minima: "))
            break
        elif condition == "n" or condition == "N": 
            break
        print("digitare s o n")

    while True:
        condition = input("Vuoi inserire una soglia massima? [s/n]: ")
        if condition == "s" or condition == "S":
            high_value = float(input("inserisci valore soglia massima: "))
            break
        elif condition == "n" or condition == "N": 
            break
        print("digitare s o n")

    if low_value < -1:
        print("Hai inserito una soglia low_value negativa, di conseguenza la soglia non verrà considerata")
        low_value = -1
        
    if high_value < -1:
        print("Hai inserito una soglia high_lavue negativa, di conseguenza la soglia non verrà considerata")
        high_value = -1


    print(f"Metadati che verranno passati al server: {metadata}")

    # Build the protobuf request message.
    request = usermanagement_pb2.UserRegisterRequest(email=email, password=password, ticker=ticker, low_value = low_value, high_value = high_value)

    # Timeout and retry handling.
    for attempt in range(max_attempts):
        try:
            response = stub.RegisterUser(request, timeout = 2, metadata = metadata)
            print(f"\nEsito: {response.success}, Messaggio: {response.message}")
            if response.success is False:
                # Registration did not succeed, so no user is authenticated.
                email = ''
            return

        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue

            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                # Attempt to restore the connection before retrying.
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                # Non-recoverable gRPC error.
                print(f"Errore: {err}")
                break

        except ValueError as e:
            # Invalid input such as an empty password or malformed email.
            print(f"Errore: {e}")
            break

    # Reached only after a non-recoverable error or exhausted retries.
    email = ''
    print("Non è stato possibile completare la richiesta")


def login_user(stub, channel):
    """Prompts for credentials and invokes the ``LoginUser`` RPC.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    global email
    email = input("Inserisci la tua email: ")
    password = input("Inserisci la tua password: ") 

    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]

    print(f"Metadati che verranno passati al server: {metadata}")

    request = usermanagement_pb2.UserLoginRequest(email=email, password = password)

    for attempt in range(max_attempts):
        try:
            response = stub.LoginUser(request, timeout = 2 ,metadata = metadata)
            print(f"\nEsito: {response.success}, Messaggio: {response.message}")
            if response.success is False:
                email = ''
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    email = ''
    print("Non è stato possibile completare la richiesta")


def update_user(stub, channel):
    """Prompts for a new ticker and invokes the ``UpdateUser`` RPC.

    The function is intended to be called only for authenticated users.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    ticker = input("Inserisci il nuovo ticker: ")

    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]

    request = usermanagement_pb2.UserUpdateRequest(email=email, new_ticker=ticker)

    for attempt in range(max_attempts):
        try:
            response = stub.UpdateUser(request, timeout = 2 , metadata = metadata)
            print(f"\nEsito: {response.success}, Messaggio: {response.message}")
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue  
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")



def delete_user(stub, channel):
    """Invokes the ``DeleteUser`` RPC for the authenticated user.

    On completion, the local authentication state is cleared.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    global email
    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]

    request = usermanagement_pb2.UserIdentifier(email=email)

    for attempt in range(max_attempts):
        try:
            response = stub.DeleteUser(request, timeout = 2 , metadata = metadata)
            print(f"\nEsito: {response.success}, Messaggio: {response.message}")
            email = ''
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")


def get_last_value(stub, channel):
    """Retrieves the latest stock value through ``GetLatestValue``.

    Intended to be called only for authenticated users.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]

    request = usermanagement_pb2.UserIdentifier(email = email)

    for attempt in range(max_attempts):
        try:
            response = stub.GetLatestValue(request, timeout = 2 , metadata = metadata)
            if response.success:
                print(f"\nTicker: {response.ticker}, Valore: {response.value}, Timestamp: {response.timestamp}")
            else: 
                print(f"\n{response.message}")
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue 
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")


def calculate_average(stub, channel):
    """Computes the average of recent values through ``GetAverageValue``.

    The number of values to aggregate is read interactively. Intended to be
    called only for authenticated users.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]

    num_values = input("Inserisci il numero di valori di cui vuoi venga calcolata la media: ")

    request = usermanagement_pb2.AverageRequest(email=email, num_values=int(num_values))

    for attempt in range(max_attempts):
        try:
            response = stub.GetAverageValue(request, timeout = 2 , metadata = metadata)
            if response.success:
                print(f"\n{response.message}")
                print(f"\nTicker: {response.ticker}, Valore: {response.average}")
            else: 
                print(f"\n{response.message}")
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")




def low_value_update(stub, channel):
    """Updates the lower alert threshold through ``UpdateLowValue``.

    Intended to be called only for authenticated users.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]
    print("Inserisci -1 se intendi rimuovere una soglia esistente, inserisci una soglia negativa diversa da -1 se non vuoi più aggiornare la soglia")
    low_value = float(input("Inserisci soglia minima: "))
    request = usermanagement_pb2.LowThresholdRequest(email = email, low_value = low_value)

    for attempt in range(max_attempts):
        try:
            response = stub.UpdateLowValue(request, timeout = 2 , metadata = metadata)
            print(f"\nEsito: {response.success}, Messaggio: {response.message}")
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue 
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")
    
def high_value_update(stub, channel):
    """Updates the upper alert threshold through ``UpdateHighValue``.

    Intended to be called only for authenticated users.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]
    
    print("Inserisci -1 se intendi rimuovere una soglia esistente, inserisci una soglia negativa diversa da -1 se non vuoi più aggiornare la soglia")
    high_value = float(input("Inserisci soglia massima: "))
    request = usermanagement_pb2.HighThresholdRequest(email = email, high_value = high_value)

    for attempt in range(max_attempts):
        try:
            response = stub.UpdateHighValue(request, timeout = 2 , metadata = metadata)
            print(f"\nEsito: {response.success}, Messaggio: {response.message}")
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue 
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")

def show_details(stub,channel):
    """Displays the user's ticker and thresholds through ``ShowDetails``.

    Intended to be called only for authenticated users.

    Args:
        stub: gRPC stub for ``UserService``.
        channel: Underlying gRPC channel, used for reconnection handling.
    """
    metadata = [
        ('user_id', email),
        ('request_id', str(uuid.uuid4())) 
    ]
    
   
    request = usermanagement_pb2.UserIdentifier(email = email)

    for attempt in range(max_attempts):
        try:
            response = stub.ShowDetails(request, timeout = 2 , metadata = metadata)
            print(f"\nDettagli account (-1 se la soglia non è definita):\nTicker = {response.ticker}, low_value = {response.low_value}, high_value = {response.high_value}")
            return
        
        except grpc.RpcError as err:
            if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                print("\n############################################################")
                print(f"Timeout superato, tentativo {attempt + 1} di {max_attempts}")
                print("############################################################")
                continue 
            
            elif err.code() == grpc.StatusCode.UNAVAILABLE:
                print("Errore: server non disponibile")
                wait_for_server(channel)
                continue
            else:
                print(f"Errore: {err}")
                break

    print("Non è stato possibile completare la richiesta")


def initial_menu():
    """Prints the menu shown to unauthenticated users."""
    print("\nMenu:")
    print("1. Registrazione Utente")
    print("2. Login Utente")
    print("0. Esci")

def logged_menu():
    """Prints the menu shown to authenticated users."""
    print(f"\nAccount: {email}")
    print("Menu:")
    print("1. Aggiorna ticker seguito")
    print("2. Cancella account")
    print("3. Recupero ultimo valore disponibile della mia azione")
    print("4. Calcolo della media degli ultimi valori")
    print("5. Aggiorna soglia minima ")
    print("6. Aggiorna soglia massima")    
    print("7. Mostra i miei dati")    
    print("0. Logout")


def wait_for_server(channel, retry_interval=5, max_retries=20):
    """Blocks until the gRPC channel is ready or the retry budget is exhausted.

    Args:
        channel: gRPC channel to monitor.
        retry_interval: Delay in seconds between reconnection attempts.
        max_retries: Maximum number of reconnection attempts before the client
            terminates with exit code ``1``.
    """
    retry_count = 0
    print("\nConnessione al server...")
    while retry_count < max_retries:
        try:
            grpc.channel_ready_future(channel).result(timeout=10)
            print("Connesso al server!")
            return
        except grpc.FutureTimeoutError:
            retry_count += 1
            print(f"Connessione al server fallita. Tentativo {retry_count}/{max_retries} di riconnessione...")
            time.sleep(retry_interval)

    # Exhausted reconnection attempts.
    print(f"Impossibile connettersi al server dopo {max_retries} tentativi. Si prega di riprovare più tardi.")
    exit(1)


def run(port):
    """Starts the interactive client loop.

    Args:
        port: Local port forwarded to the Kubernetes ``grpc-server-service``.
            The value is typically the gRPC endpoint returned by
            ``minikube service grpc-server-service --url``.
    """
    global email
    server_endpoint = f'127.0.0.1:{port}'
    with grpc.insecure_channel(server_endpoint) as channel:

        wait_for_server(channel)

        stub = usermanagement_pb2_grpc.UserServiceStub(channel)

        while True:
            try:
                # Dispatch the user's selection to the appropriate RPC helper.
                if len(email) == 0:
                    initial_menu()
                    choice = input("Scegli un'opzione: ")
                    if choice == "1":
                        register_user(stub,channel)
                    elif choice == "2":
                        login_user(stub,channel)
                    elif choice == "0":
                        print("Uscita...")
                        break
                    else:
                        print("Opzione non valida, riprova.")
                else:
                    logged_menu()
                    choice = input("Scegli un'opzione: ")
                    if choice == "1":
                        update_user(stub,channel)
                    elif choice == '2':
                        delete_user(stub,channel)
                    elif choice == "3":
                        get_last_value(stub,channel)
                    elif choice == '4':
                        calculate_average(stub,channel)
                    elif choice == '5':
                        low_value_update(stub,channel)
                    elif choice == '6':
                        high_value_update(stub,channel)
                    elif choice == '7':
                        show_details(stub,channel)
                        
                    elif choice == "0":
                        email = ''
                    else:
                        print("Opzione non valida, riprova.")
            except KeyboardInterrupt:
                # Graceful shutdown on Ctrl+C.
                print("\nChiusura client...")
                break


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Client gRPC")
    parser.add_argument('port', type=int, help="Numero della porta del server gRPC")
    args = parser.parse_args()

    run(args.port)
