"""Linux: does this local connection come from inside the guest fence?

On macOS the fence itself refuses the connection. bubblewrap can't close one
port, but it gives a guest its own process namespace, and the relay can see
which process holds the other end of a connection.
"""

import glob
import os
import platform


def _inode(port: int) -> str:
    want = f":{port:04X}"
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as f:
                for line in f.readlines()[1:]:
                    p = line.split()
                    if p[1].endswith(want) and p[9] != "0":
                        return p[9]
        except OSError:
            pass
    return ""


def is_guest(client_port: int) -> bool:
    """True for a guest, and for a caller that can't be identified: this is
    only asked once this relay has run a guest."""
    if platform.system() != "Linux":
        return False
    inode = _inode(client_port)
    if inode:
        mine = os.readlink("/proc/self/ns/pid")
        for fd in glob.iglob("/proc/[0-9]*/fd/*"):
            try:
                if os.readlink(fd) == f"socket:[{inode}]":
                    return os.readlink(f"/proc/{fd.split('/')[2]}/ns/pid") != mine
            except OSError:
                continue
    return True
