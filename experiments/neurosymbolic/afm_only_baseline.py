"""Baseline AFM seul : oracle coordinateur v2 inchangé, transport TCP loopback.

Le chemin du socket Unix du scratchpad dépasse la limite AF_UNIX de macOS
(104 octets) : on sert donc \`fm serve --host 127.0.0.1 --port N\` (loopback,
arrêté après mesure) et on réutilise SocketBackend.respond avec une connexion TCP.
"""
import http.client
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'eval', 'apple'))
import apple_coordinator_eval as oracle  # noqa: E402


class TCPBackend(oracle.SocketBackend):
    kind = 'tcp-loopback'

    def __init__(self, port, timeout=60):
        self.path, self.model, self.timeout, self.port = '/loopback', 'system', timeout, port

    def respond(self, messages):
        original = oracle.UnixHTTPConnection
        port = self.port
        class Conn(http.client.HTTPConnection):
            def __init__(self, _path, timeout):
                super().__init__('127.0.0.1', port, timeout=timeout)
        oracle.UnixHTTPConnection = Conn
        try:
            return oracle.SocketBackend.respond(self, messages)
        finally:
            oracle.UnixHTTPConnection = original


if __name__ == '__main__':
    print(json.dumps(oracle.evaluate(TCPBackend(int(sys.argv[1]))), ensure_ascii=False, indent=2))
