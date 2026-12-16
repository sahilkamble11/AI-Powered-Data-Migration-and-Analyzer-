import os

import pytest

MYSQL_ENV = ("DM_TEST_MYSQL_HOST", "DM_TEST_MYSQL_USER", "DM_TEST_MYSQL_PASSWORD")
DBX_ENV = ("DM_TEST_DATABRICKS_URL", "DM_TEST_DATABRICKS_HTTP_PATH", "DM_TEST_DATABRICKS_TOKEN",
           "DM_TEST_DATABRICKS_CATALOG", "DM_TEST_DATABRICKS_SCHEMA")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "mysql_live" in item.keywords and not all(os.getenv(k) for k in MYSQL_ENV):
            item.add_marker(pytest.mark.skip(reason=f"set {', '.join(MYSQL_ENV)} (and seed with seed_mysql.sql)"))
        if "databricks_live" in item.keywords and not all(os.getenv(k) for k in DBX_ENV + MYSQL_ENV):
            item.add_marker(pytest.mark.skip(reason=f"set {', '.join(DBX_ENV)} plus the MySQL variables"))


@pytest.fixture()
def mysql():
    from app.connectors.sources.mysql import MySQLConnector
    c = MySQLConnector({"host": os.environ["DM_TEST_MYSQL_HOST"], "port": int(os.getenv("DM_TEST_MYSQL_PORT", "3306")),
                        "username": os.environ["DM_TEST_MYSQL_USER"], "ssl_mode": os.getenv("DM_TEST_MYSQL_SSL", "disabled")},
                       {"password": os.environ["DM_TEST_MYSQL_PASSWORD"]})
    yield c
    c.close()
