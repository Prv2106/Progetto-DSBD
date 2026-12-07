"""MySQL connection settings shared by every service.

``mysql-container`` is the Kubernetes Service name associated with the MySQL
Pod. The credentials match the environment variables defined in
``DB/dockerfile-mysql``.
"""

db_config = {
    "host": "mysql-container",
    "user": "alberto_giuseppe",
    "password": "progetto",
    "database": "DSBD_progetto"
}