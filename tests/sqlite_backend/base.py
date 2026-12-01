from django.db.backends.base.operations import BaseDatabaseOperations
from django.db.backends.sqlite3 import base, operations


class DatabaseOperations(operations.DatabaseOperations):
    def integer_field_range(self, internal_type):
        # SQLite gives every integer field a 64-bit range, so serializer bounds and the
        # generated OpenAPI (int64, a bigint in the client) would differ from production's
        # Postgres, whose column ranges are the base class's.
        return BaseDatabaseOperations.integer_field_range(self, internal_type)


class DatabaseWrapper(base.DatabaseWrapper):
    ops_class = DatabaseOperations
