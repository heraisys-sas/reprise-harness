import json
import socket
import sys

from runtime_paths import METAAI_TRIGGER_SOCKET  # #323 : ~/.reprise/run/

payload = json.loads(sys.argv[1])
sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
sock.connect(str(METAAI_TRIGGER_SOCKET))
sock.sendall((json.dumps(payload) + "\n").encode())
buf = b""
while b"\n" not in buf:
    chunk = sock.recv(4096)
    if not chunk:
        break
    buf += chunk
print(buf.decode(errors="replace").strip())
