"""Read HTTP response bytes while observing cancellation on Windows."""

from io import BufferedReader, RawIOBase
from select import select


class CancellableResponseStream(RawIOBase):
    def __init__(self, wire, check):
        super().__init__()
        self.wire = wire.dup()
        self.check = check

    def makefile(self, _mode):
        return BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, data):
        while True:
            self.check()
            ready, _, _ = select((self.wire,), (), (), 0.05)
            if ready:
                self.check()
                return self.wire.recv_into(data)

    def close(self):
        if not self.closed:
            self.wire.close()
        super().close()
