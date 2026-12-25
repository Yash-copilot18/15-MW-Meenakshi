# app/database/connection.py

import pyodbc
import urllib
from pydantic_settings import BaseSettings
from pydantic import Field
from functools import lru_cache


class DatabaseSettings(BaseSettings):
    DB_SERVER: str = Field(..., env="DB_SERVER")
    DB_DATABASE: str = Field(..., env="DB_DATABASE")
    DB_DRIVER: str = Field(
        default="ODBC Driver 17 for SQL Server",
        env="DB_DRIVER"
    )

    # A SQL Server login, for an installation that cannot use the Windows
    # account the backend runs as. Leave both unset on this plant's own server,
    # where the domain account is a login and Windows Authentication is what
    # works; set both at a site that issues a username and password instead.
    #
    # These belong in .env, which is git-ignored at both levels and tracked
    # nowhere - a client's password must not reach the repository.
    DB_USER: str = Field(default="", env="DB_USER")
    DB_PASSWORD: str = Field(default="", env="DB_PASSWORD")

    model_config = {"env_file": ".env", "extra": "allow"}

    @property
    def uses_sql_login(self) -> bool:
        """True when a SQL Server login is configured instead of Windows Auth.

        Both halves are required: a username with no password would otherwise
        fall back to Windows Authentication silently and connect as the wrong
        identity, which is far harder to diagnose than a refusal.
        """
        return bool(self.DB_USER and self.DB_PASSWORD)


@lru_cache()
def get_db_settings() -> DatabaseSettings:
    return DatabaseSettings()


def _odbc_value(value: str) -> str:
    """Quote a connection-string value that may contain punctuation.

    An ODBC connection string separates fields with ';', so a password holding
    one would silently truncate the string and the connection would fail with a
    message pointing nowhere near the cause. Braces protect the value, and a
    literal '}' inside it is escaped by doubling.
    """
    if any(c in value for c in ";{}= "):
        return "{" + value.replace("}", "}}") + "}"
    return value


def build_connection_string() -> str:
    """
    Build a pyodbc connection string.

    Windows Authentication (Trusted_Connection=yes) by default: the backend
    connects as the account it runs as, and no credentials are stored. When
    DB_USER and DB_PASSWORD are both set, a SQL Server login is used instead,
    for a site that issues one rather than granting a domain account.
    """
    settings = get_db_settings()

    head = (
        f"DRIVER={{{settings.DB_DRIVER}}};"
        f"SERVER={settings.DB_SERVER};"
        f"DATABASE={settings.DB_DATABASE};"
    )
    tail = "TrustServerCertificate=yes;"

    if settings.uses_sql_login:
        return (
            head
            + f"UID={_odbc_value(settings.DB_USER)};"
            + f"PWD={_odbc_value(settings.DB_PASSWORD)};"
            + tail
        )

    # Half-configured is a mistake worth refusing: falling back to Windows
    # Authentication here would connect as the service account instead of the
    # login that was intended, and the reports would read a different identity's
    # permissions without anything looking wrong.
    if settings.DB_USER or settings.DB_PASSWORD:
        missing = "DB_PASSWORD" if settings.DB_USER else "DB_USER"
        raise ValueError(
            f"{missing} is empty. Set both DB_USER and DB_PASSWORD to use a SQL "
            f"Server login, or clear both to use Windows Authentication."
        )

    return head + "Trusted_Connection=yes;" + tail


def build_sqlalchemy_url() -> str:
    """
    Build the SQLAlchemy connection URL by URL-encoding the
    pyodbc connection string for use with create_engine().
    """
    connection_string = build_connection_string()
    encoded = urllib.parse.quote_plus(connection_string)
    return f"mssql+pyodbc:///?odbc_connect={encoded}"


def test_raw_connection() -> dict:
    """
    Test a raw pyodbc connection to SQL Server.
    Returns a dict with status and server info.
    Raises an exception if the connection fails.
    """
    conn_str = build_connection_string()
    try:
        conn = pyodbc.connect(conn_str, timeout=10)
        cursor = conn.cursor()
        cursor.execute("SELECT @@VERSION AS version, @@SERVERNAME AS server_name, DB_NAME() AS db_name")
        row = cursor.fetchone()
        result = {
            "status": "connected",
            "server_name": row.server_name,
            "database": row.db_name,
            "sql_server_version": row.version.split("\n")[0].strip(),
        }
        cursor.close()
        conn.close()
        return result
    except pyodbc.Error as e:
        raise ConnectionError(f"SQL Server connection failed: {str(e)}") from e