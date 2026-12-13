import psycopg2

from billing.settings import DB_HOST, DB_PASSWORD


def connect():
    return psycopg2.connect(host=DB_HOST, user="billing", password=DB_PASSWORD)
