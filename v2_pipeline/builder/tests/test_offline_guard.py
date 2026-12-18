import os
import socket
import unittest

from v2_pipeline.builder.run_corpus_build import install_offline_guard


class OfflineGuardTest(unittest.TestCase):
    def test_external_connection_is_blocked(self):
        original_connect = socket.socket.connect
        original_create = socket.create_connection
        install_offline_guard()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                with self.assertRaises(OSError):
                    sock.connect(("203.0.113.10", 443))
            finally:
                sock.close()
        finally:
            socket.socket.connect = original_connect
            socket.create_connection = original_create


if __name__ == "__main__":
    unittest.main()