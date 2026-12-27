"""Une clé USB qui ment, branchée dans la machine de `kernel_vm.sh` : fake_key.py PRISE ORDRE (protocole NBD, pour QEMU).

Elle annonce 2 Go. Le fichier ORDRE dit ce qu'elle vaut, et peut changer en route : « GENRE Mo ».
  saine    tout est gardé
  vide     au-delà de tant de Mo, « écrit », et rien n'est gardé : fausse clé
  boucle   au-delà, elle réécrit par-dessus le début : fausse clé aussi, plus sournoise
  usée     dit « écrit » à tout, et ne garde plus rien : en fin de vie
  abîmée   rend, une fois sur vingt mille blocs, un octet faux"""

import contextlib
import mmap
import os
import random
import socket
import struct
import sys
import threading

SIZE = 2 << 30


class Key:
    def __init__(self, order: str):
        self.order, self.seen = order, None
        self.kind, self.real = "saine", SIZE
        self.store, self.lock, self.dice = mmap.mmap(-1, SIZE), threading.Lock(), random.Random(1)

    def obey(self):
        with contextlib.suppress(OSError, ValueError):
            if (now := os.stat(self.order).st_mtime_ns) != self.seen:
                with open(self.order, encoding="utf-8") as f:
                    kind, size = f.read().split()
                self.seen, self.kind, self.real = now, kind, min(int(size) << 20, SIZE)

    def where(self, at: int, size: int):
        """[(place où c'est vraiment rangé, ou None ; longueur)]"""
        while size:
            if at < self.real or self.kind == "boucle":
                n = min(size, self.real - at % self.real)
                yield at % self.real, n
            else:
                n = size
                yield None, n
            at, size = at + n, size - n

    def read(self, at: int, size: int) -> bytes:
        return b"".join(self.store[p:p + n] if p is not None else bytes(n) for p, n in self.where(at, size))

    def write(self, at: int, data: bytes):
        if self.kind == "usée":
            return
        if self.kind == "abîmée" and len(data) >= 65536 and self.dice.random() < len(data) / (20000 * 4096):
            data = bytearray(data)
            data[self.dice.randrange(len(data))] ^= 0x10
        done = 0
        for p, n in self.where(at, len(data)):
            if p is not None:
                self.store[p:p + n] = bytes(data[done:done + n])
            done += n


def exactly(link: socket.socket, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        if not (got := link.recv(n - len(out))):
            raise EOFError
        out += got
    return bytes(out)


def serve(key: Key, link: socket.socket):
    """NBD, le strict nécessaire : https://github.com/NetworkBlockDevice/nbd/blob/master/doc/proto.md"""
    link.sendall(b"NBDMAGICIHAVEOPT" + struct.pack(">H", 3))
    terse = struct.unpack(">I", exactly(link, 4))[0] & 2
    export = struct.pack(">QH", SIZE, 1 | 4 | 32)            # elle sait vider sa mémoire, et effacer
    while True:
        _magic, option, n = struct.unpack(">8sII", exactly(link, 16))
        exactly(link, n)

        def reply(what: int, body: bytes = b"", option=option):
            link.sendall(struct.pack(">QIII", 0x3e889045565a9, option, what, len(body)) + body)
        if option == 1:                                      # EXPORT_NAME
            link.sendall(export + (b"" if terse else bytes(124)))
            break
        if option in (6, 7):                                 # INFO, GO
            reply(3, struct.pack(">H", 0) + export)
            reply(1)
            if option == 7:
                break
        else:
            reply(0x80000001)
    while True:
        _magic, _flags, what, handle, at, n = struct.unpack(">IHHQQI", exactly(link, 28))
        data = exactly(link, n) if what == 1 else b""
        with key.lock:
            key.obey()
            if what == 1:
                key.write(at, data)
            out = key.read(at, n) if what == 0 else b""
        if what == 2:                                        # débranchée
            return
        link.sendall(struct.pack(">IIQ", 0x67446698, 0, handle) + out)


def one(key: Key, link: socket.socket):
    with link, contextlib.suppress(EOFError, ConnectionError):
        serve(key, link)


if __name__ == "__main__":
    plug, held = socket.socket(socket.AF_UNIX), Key(sys.argv[2])
    plug.bind(sys.argv[1])
    plug.listen(8)
    while True:
        threading.Thread(target=one, args=(held, plug.accept()[0]), daemon=True).start()
