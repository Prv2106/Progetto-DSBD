"""CQRS command objects and their write-side service.

Each command encapsulates the SQL statement and parameters required for a
single write operation. Validation is performed when the command is
constructed, so invalid input is rejected before any database access occurs.
The :class:`CommandService` executes the prepared commands inside a cursor and
commits the transaction.

Threshold conventions:

* ``-1`` disables a threshold.
* ``0`` and values in the range ``(0, 1)`` are rejected.
* When both thresholds are positive, the upper threshold must be greater than
  the lower threshold.
"""

import logging
import re


# Logger configuration.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class RegisterUserCommand:
    """Command that inserts a new user into the ``Users`` table.

    Args:
        email: Email address of the new user.
        hashed_pwd: bcrypt password hash.
        ticker: Stock ticker symbol to follow.
        low_value: Optional lower alert threshold; ``-1`` disables it.
        high_value: Optional upper alert threshold; ``-1`` disables it.
        conn: Open MySQL connection used by the command service.

    Raises:
        ValueError: If the password, ticker or email is missing or invalid, or
            if the thresholds are inconsistent.
    """

    def __init__(self, email, hashed_pwd, ticker, low_value, high_value, conn):
        if not hashed_pwd:
            logger.error("password non inserita")
            raise ValueError("password non inserita")

        if not ticker:
                logger.error("ticker non inserito")
                raise ValueError("ticker non inserito")

        if not self.validate_email(email):
            logger.error("Email non valida")
            raise ValueError("Email non valida")

        if(low_value >= 0 and low_value <1) or (high_value >= 0 and high_value <1):
            logger.error("Non è possibile inserire 0 come soglia")
            raise ValueError("Non è possibile inserire 0 come soglia")

        if (low_value > 0 and high_value > 0) and low_value >= high_value:
            logger.error("Soglie inserite non valide (high_value deve essere > di low_value)")
            raise ValueError("Soglie inserite non valide (high_value deve essere > di low_value)")

        self.register_user_command = """
        INSERT INTO Users (email, pwd, ticker, low_value, high_value)
        VALUES (%s, %s, %s, %s, %s);
        """
        self.email = email
        self.hashed_pwd = hashed_pwd
        self.ticker = ticker
        self.low_value = low_value
        self.high_value = high_value
        self.conn = conn


    @staticmethod
    def validate_email(email):
        """Checks that ``email`` matches a minimal ``local@domain.tld`` pattern.

        Args:
            email: Email address to validate.

        Returns:
            ``True`` when the address matches the pattern, ``False`` otherwise.
        """
        email_regex = r"^[\w\.-]+@[\w\.-]+\.\w+$"
        return re.match(email_regex, email) is not None


class UpdateUserTickerCommand:
    """Command that updates the ticker followed by an existing user.

    Args:
        new_ticker: Replacement ticker symbol.
        email: Email address identifying the user.
        conn: Open MySQL connection used by the command service.
    """

    def __init__(self,new_ticker,email,conn):

        self.update_user_ticker_command = """
            UPDATE Users
            SET ticker = %s
            WHERE email = %s;
        """
        self.new_ticker = new_ticker
        self.email = email
        self.conn = conn


class DeleteUserCommand:
    """Command that removes a user from the ``Users`` table.

    Args:
        email: Email address identifying the user.
        conn: Open MySQL connection used by the command service.
    """

    def __init__(self,email,conn):

        self.delete_user_command = """
            DELETE FROM Users
            WHERE email = %s;
        """
        self.email = email
        self.conn = conn


class DeleteTickerCommand:
    """Command that removes all stored samples for a ticker no longer followed.

    Args:
        ticker: Ticker symbol whose ``Data`` rows must be deleted.
        conn: Open MySQL connection used by the command service.
    """

    def __init__(self,ticker,conn):
        self.delete_unused_tickers_command = """
            DELETE FROM Data
            WHERE ticker = %s
        """
        self.ticker = ticker
        self.conn = conn


class InsertTickerCommand:
    """Command that inserts a stock sample into the ``Data`` table.

    Args:
        timestamp: Sample timestamp.
        ticker: Ticker symbol.
        price_in_eur: Price expressed in EUR.
        conn: Open MySQL connection used by the command service.
    """

    def __init__(self, timestamp,ticker,price_in_eur,conn):
        self.insert_ticker_command = """
            INSERT INTO Data (timestamp, ticker, valore_euro)
            VALUES (%s, %s, %s);
        """
        self.timestamp = timestamp
        self.ticker = ticker
        self.price_in_eur = price_in_eur
        self.conn = conn


class DeleteOldEntryByTickerCommand:
    """Command that deletes the oldest sample for a ticker.

    Args:
        ticker: Ticker symbol whose oldest row must be removed.
        conn: Open MySQL connection used by the command service.
    """

    def _init__(self,ticker,conn):
        """Initializes the SQL statement and parameters for the deletion.

        Args:
            ticker: Ticker symbol whose oldest row must be removed.
            conn: Open MySQL connection used by the command service.
        """
        self.delete_old_entry_by_ticker_command = """
            DELETE FROM Data
            WHERE (ticker, timestamp) IN (
            SELECT * FROM (
                SELECT ticker, MIN(timestamp) AS oldest_timestamp
                FROM Data
                WHERE ticker = %s
                GROUP BY ticker
            ) AS subquery
        );

        """
        
        self.ticker = ticker
        self.conn = conn


class UpdateLowValueByUserCommand:
    """Command that updates the lower alert threshold of a user.

    Args:
        email: Email address identifying the user.
        low_value: New lower threshold; ``-1`` clears it.
        high_value: Current upper threshold, used for consistency checks.
        conn: Open MySQL connection used by the command service.

    Raises:
        ValueError: If the new threshold is zero, in the range ``(0, 1)``, or
            negative but different from ``-1``. A positive lower threshold must
            also be lower than the current upper threshold.
    """

    def __init__(self,email, low_value, high_value ,conn):

        if(low_value >= 0 and low_value <1):
            logger.error("Non è possibile inserire 0 come soglia")
            raise ValueError("Non è possibile inserire 0 come soglia")

        if (high_value <= low_value) and high_value > 0:
            logger.error("Soglia inserita non valida (high_value deve essere > di low_value)")
            raise ValueError("Soglia inserita non valida (high_value deve essere > di low_value)")
        if low_value == -1:
            logger.info("Soglia resettata")
        elif low_value < 0:
            logger.error("Hai inserito una soglia negativa, pertanto non sarà considerata")
            raise ValueError("Hai inserito una soglia negativa, pertanto non sarà considerata")
        
               
        self.update_low_value_command= """
            UPDATE Users
            SET low_value = %s
            WHERE email = %s;
        """
        self.email = email
        self.low_value = low_value
        self.conn = conn
      
      
class UpdateHighValueByUserCommand:
    """Command that updates the upper alert threshold of a user.

    Args:
        email: Email address identifying the user.
        high_value: New upper threshold; ``-1`` clears it.
        low_value: Current lower threshold, used for consistency checks.
        conn: Open MySQL connection used by the command service.

    Raises:
        ValueError: If the new threshold is zero, in the range ``(0, 1)``, or
            negative but different from ``-1``. A positive upper threshold must
            also be greater than the current lower threshold.
    """

    def __init__(self,email, high_value, low_value,conn):

        if(high_value >= 0 and high_value <1):
            logger.error("Non è possibile inserire 0 come soglia")
            raise ValueError("Non è possibile inserire 0 come soglia")

        
        if (high_value <= low_value) and low_value > 0:
            logger.error("Soglia inserita non valida (high_value deve essere > di low_value)")
            raise ValueError("Soglia inserita non valida (high_value deve essere > di low_value)")
        if high_value == -1:
            logger.info("Soglia resettata")
        elif high_value < 0:
            logger.error("Hai inserito una soglia negativa, pertanto non sarà considerata")
            raise ValueError("Hai inserito una soglia negativa, pertanto non sarà considerata")
        
        
        self.update_high_value_command= """
            UPDATE Users
            SET high_value = %s
            WHERE email = %s;
        """
        self.email = email
        self.high_value = high_value
        self.conn = conn
    
 

class CommandService:
    """Executes CQRS write commands against MySQL.

    Each handler opens a cursor on the connection carried by the command,
    executes the command's SQL statement and commits the transaction.
    """

    def handle_register_user(self, command: RegisterUserCommand):
        """Inserts a new user.

        Args:
            command: Validated registration command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.register_user_command, (command.email, command.hashed_pwd, command.ticker,command.low_value,command.high_value,))
            command.conn.commit()


    def handle_update_user_ticker(self, command: UpdateUserTickerCommand):
        """Updates the ticker followed by a user.

        Args:
            command: Ticker update command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.update_user_ticker_command, (command.new_ticker, command.email,))
            command.conn.commit()


    def handle_delete_user(self, command: DeleteUserCommand):
        """Deletes a user account.

        Args:
            command: User deletion command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.delete_user_command, (command.email,))
            command.conn.commit()


    def handle_delete_tickers(self, command: DeleteTickerCommand):
        """Deletes every stored sample for a ticker.

        Args:
            command: Ticker deletion command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.delete_unused_tickers_command, (command.ticker,))
            command.conn.commit()


    def handle_insert_tickers(self, command: InsertTickerCommand):
        """Inserts a stock sample.

        Args:
            command: Sample insertion command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.insert_ticker_command, (command.timestamp, command.ticker,command.price_in_eur,))
            command.conn.commit()


    def handle_delete_old_entries_by_ticker(self, command: DeleteOldEntryByTickerCommand):
        """Deletes the oldest stored sample for a ticker.

        Args:
            command: Old-entry deletion command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.delete_old_entry_by_ticker_command, (command.ticker,))
            command.conn.commit()

    def handle_update_low_value_by_user(self, command: UpdateLowValueByUserCommand):
        """Updates a user's lower alert threshold.

        Args:
            command: Lower-threshold update command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.update_low_value_command, (command.low_value, command.email,))
            command.conn.commit()

    def handle_update_high_value_by_user(self, command: UpdateHighValueByUserCommand):
        """Updates a user's upper alert threshold.

        Args:
            command: Upper-threshold update command.
        """
        with command.conn.cursor() as cursor:
            cursor.execute(command.update_high_value_command, (command.high_value, command.email,))
            command.conn.commit()