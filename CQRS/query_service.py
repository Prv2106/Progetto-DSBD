

"""CQRS query objects and their read-side service.

Each query encapsulates a read-only SQL statement and its parameters. The
:class:`QueryService` executes queries and returns tuples or scalars directly
from the MySQL cursor.
"""

# Retrieves the stored password hash for a user.
class GetUserPasswordQuery:
        """Query that selects the password hash of a user.

        Args:
            email: Email address identifying the user.
            conn: Open MySQL connection used by the query service.
        """

        def __init__(self,email,conn):
            self.get_password_query = """
                SELECT pwd
                FROM Users
                WHERE email = %s;
            """
            self.email = email
            self.conn = conn



class GetDistinctUsersTickerQuery:
    """Query that selects the distinct tickers followed by all users.

    Args:
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,conn):
        self.distinct_ticker_query = """
            SELECT DISTINCT ticker 
            FROM Users;      
        """
        self.conn = conn
        
        

class GetLastTickerValueQuery:
    """Query that selects the most recent sample for a user's ticker.

    Args:
        email: Email address identifying the user.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,email,conn ):
        self.last_value_query= """
            SELECT * 
            FROM Data 
            WHERE ticker = (SELECT ticker FROM Users WHERE email = %s)
            ORDER BY timestamp DESC
            LIMIT 1;
        """
        self.email =email
        self.conn = conn
        
class GetAverageTickerValueQuery:
    """Query that averages the most recent ``num_values`` samples of a ticker.

    Args:
        email: Email address identifying the user.
        num_values: Number of most recent samples to aggregate.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,email, num_values, conn):
        self.average_values_query = """
            SELECT ticker, AVG(valore_euro) AS media_valore
            FROM (
                SELECT *
                FROM Data
                WHERE ticker = (SELECT ticker FROM Users WHERE email = %s) 
                ORDER BY timestamp DESC
                LIMIT %s
            ) AS ultimi_valori
            GROUP BY ticker;
        """
        self.email = email
        self.num_values = num_values
        self.conn = conn
        
class GetTickerCountByUserQuery:
    """Query that counts the samples stored for a user's ticker.

    Args:
        email: Email address identifying the user.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,email,conn):
        self.count_ticker_query = """
            SELECT COUNT(*) FROM Data WHERE ticker = (SELECT ticker FROM Users WHERE email = %s) 
        """
        self.email = email
        self.conn = conn      




class GetEntryCountByTickerQuery:
    """Query that counts the samples stored for a ticker.

    Args:
        ticker: Ticker symbol to count.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,ticker,conn):
        self.count_entry_by_ticker_query = """
           SELECT COUNT(*) 
           FROM Data 
           WHERE ticker = %s
        """
        self.ticker = ticker
        self.conn = conn      

class GetHighValueByUserQuery:
    """Query that selects the upper threshold of a user.

    Args:
        email: Email address identifying the user.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,email,conn):
        self.get_high_value_query = """
            SELECT high_value
            FROM Users
            WHERE email = %s
        """
        self.email = email
        self.conn = conn
        
class GetLowValueByUserQuery:
    """Query that selects the lower threshold of a user.

    Args:
        email: Email address identifying the user.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,email,conn):
        self.get_low_value_query = """
            SELECT low_value
            FROM Users
            WHERE email = %s
        """
        self.email = email
        self.conn = conn

class GetUserDetailsQuery:
    """Query that selects the ticker and thresholds of a user.

    Args:
        email: Email address identifying the user.
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,email,conn):
        self.get_details_query = """
            SELECT ticker, low_value, high_value
            FROM Users
            WHERE email = %s
        """
        self.email = email
        self.conn = conn

class GetDistinctUsersValuesQuery:
    """Query that finds users whose latest ticker value crosses a threshold.

    The query joins ``Users`` and ``Data``, keeps only the most recent sample
    per user through ``ROW_NUMBER()`` and returns rows where the value is below
    the lower threshold or above the upper threshold.

    Args:
        conn: Open MySQL connection used by the query service.
    """

    def __init__(self,conn):
        self.get_distinct_profiles_query = """
            WITH RecentData AS (
                SELECT 
                    u.email, 
                    u.ticker, 
                    d.valore_euro, 
                    u.low_value, 
                    u.high_value,
                    ROW_NUMBER() OVER (PARTITION BY u.email, u.ticker ORDER BY d.timestamp DESC) AS rn
                FROM Users u
                JOIN Data d ON u.ticker = d.ticker
                WHERE 
                    (u.low_value IS NOT NULL AND u.low_value > 0)
                    OR 
                    (u.high_value IS NOT NULL AND u.high_value > 0)
            )
            SELECT email, ticker, valore_euro, low_value, high_value
            FROM RecentData
            WHERE rn = 1
            AND 
                ((low_value IS NOT NULL AND valore_euro < low_value) 
                OR 
                (high_value IS NOT NULL AND valore_euro > high_value));
        """


        self.conn = conn


class QueryService:
    """Executes CQRS read queries against MySQL."""

    def handle_get_user_password(self, query: GetUserPasswordQuery):
         """Returns the stored password hash for a user, or ``None``.

         Args:
             query: Password lookup query.
         """
         with query.conn.cursor() as cursor:
            cursor.execute(query.get_password_query,(query.email,))
            result = cursor.fetchone()
            return result[0] if result else None
              
    def handle_get_distinct_users_ticker(self, query: GetDistinctUsersTickerQuery):
        """Returns the distinct tickers followed by users.

        Args:
            query: Distinct-ticker query.

        Returns:
            A list of ticker strings, or ``None`` when no rows are present.
        """
        with query.conn.cursor() as cursor:
              cursor.execute(query.distinct_ticker_query)
              result = cursor.fetchall()
              if not result:
                  return None
              
              # Convert the list of one-element tuples into a list of strings.
              tickers = [row[0] for row in result]
              return tickers

    def handle_get_last_ticker_value(self, query: GetLastTickerValueQuery):
        """Returns the most recent sample for a user's ticker.

        Args:
            query: Latest-value query.

        Returns:
            A ``(timestamp, ticker, valore_euro)`` tuple, or ``None``.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.last_value_query,(query.email,))
            return cursor.fetchone()
             
             
    def handle_get_average_ticker_value(self, query: GetAverageTickerValueQuery):
        """Returns the average value of the most recent samples of a ticker.

        Args:
            query: Average-value query.

        Returns:
            A ``(ticker, average)`` tuple, or ``None`` when no rows are present.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.average_values_query,(query.email, query.num_values,))
            return cursor.fetchone()


    def handle_get_ticker_count_by_user(self, query: GetTickerCountByUserQuery):
        """Returns the number of samples stored for a user's ticker.

        Args:
            query: Ticker count query.

        Returns:
            The row count as an integer.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.count_ticker_query,(query.email,))
            return cursor.fetchone()[0]

    def handle_get_entry_count_by_ticker(self, query: GetEntryCountByTickerQuery):
        """Returns the number of samples stored for a ticker.

        Args:
            query: Entry count query.

        Returns:
            The row count as an integer.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.count_entry_by_ticker_query,(query.ticker,))
            return cursor.fetchone()[0]


    def handle_get_high_value_by_user(self, query: GetHighValueByUserQuery):
        """Returns the upper threshold configured for a user.

        Args:
            query: Upper-threshold query.

        Returns:
            The threshold value.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.get_high_value_query,(query.email,))
            return cursor.fetchone()[0]
        
    def handle_get_low_value_by_user(self, query: GetLowValueByUserQuery):
        """Returns the lower threshold configured for a user.

        Args:
            query: Lower-threshold query.

        Returns:
            The threshold value.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.get_low_value_query,(query.email,))
            return cursor.fetchone()[0]

    def handle_get_user_details(self, query: GetUserDetailsQuery):
        """Returns the ticker and thresholds configured for a user.

        Args:
            query: User-details query.

        Returns:
            A ``(ticker, low_value, high_value)`` tuple.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.get_details_query,(query.email,))
            return cursor.fetchone()
        
    def handle_get_distinct_users_values(self, query: GetDistinctUsersValuesQuery):
        """Returns users whose latest value crosses a configured threshold.

        Args:
            query: Threshold-crossing query.

        Returns:
            A list of ``(email, ticker, valore_euro, low_value, high_value)``
            tuples.
        """
        with query.conn.cursor() as cursor:
            cursor.execute(query.get_distinct_profiles_query)
            return cursor.fetchall()