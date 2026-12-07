import unittest

from backend.database import _mysql_config


class MySQLUtf8mb4Tests(unittest.TestCase):
    def test_connection_charset_is_upgraded_from_utf8mb3_alias(self):
        config = _mysql_config(
            "mysql://user:pass@localhost/dcjt?charset=utf8"
        )

        self.assertEqual(config["charset"], "utf8mb4")

    def test_connection_charset_is_always_utf8mb4_for_unicode_orders(self):
        config = _mysql_config(
            "mysql://user:pass@localhost/dcjt?charset=latin1"
        )

        self.assertEqual(config["charset"], "utf8mb4")


if __name__ == "__main__":
    unittest.main()
