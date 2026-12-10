"""Loopback llama RPC streams over the measured MPI fabric. No network-facing RPC socket."""
import socket
import threading
import time
from mpi4py import MPI

BLOCK = 256 * 1024
OPEN, READY, BYTES = 101, 102, 103
BASE = 47140

def listen():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen(8)
    sock.settimeout(.25)
    return sock

def bridge(comm, peer, sock, totals):
    # One live RPC session per endpoint (as in the upstream single-client server).
    # A zero-sized message is a half-close. Synchronous sends provide backpressure.
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    def upstream():
        try:
            while True:
                data = sock.recv(BLOCK)
                comm.Ssend([data, MPI.BYTE], dest=peer, tag=BYTES)
                if not data:
                    break
                totals['tx'] += len(data)
        except Exception:
            comm.Abort(31)
    t = threading.Thread(target=upstream,daemon=True); t.start()
    buf = bytearray(BLOCK); status=MPI.Status()
    while True:
        comm.Recv([buf,MPI.BYTE], source=peer, tag=BYTES, status=status)
        n=status.Get_count(MPI.BYTE)
        if n == 0:
            try: sock.shutdown(socket.SHUT_WR)
            except OSError: pass
            break
        sock.sendall(memoryview(buf)[:n]); totals['rx'] += n
    t.join()

def guarded(comm, fn):
    def work():
        try: fn()
        except BaseException as exc:
            print('Inference relay failed: '+str(exc), flush=True)
            comm.Abort(32)
    t=threading.Thread(target=work,daemon=True); t.start()
    return t

class Relays:
    def __init__(self, comm, server_port=None):
        self.comm=comm; self.rank=comm.Get_rank(); self.stop=threading.Event()
        self.threads=[]; self.endpoints=[]; self.traffic={}
        if MPI.Query_thread() < MPI.THREAD_MULTIPLE:
            raise RuntimeError('This MPI build must support MPI_THREAD_MULTIPLE.')
        if self.rank:
            totals = self.traffic['0'] = {'tx':0,'rx':0}
            def peer():
                signal=bytearray(1)
                while True:
                    comm.Recv([signal,MPI.BYTE],source=0,tag=OPEN)
                    if signal[0] == 0: return
                    with socket.create_connection(('127.0.0.1',server_port),timeout=10) as sock:
                        sock.settimeout(None)
                        comm.Send([b'R',MPI.BYTE],dest=0,tag=READY)
                        bridge(comm,0,sock,totals)
            self.threads.append(guarded(comm,peer))
        else:
            for i in range(1,comm.Get_size()):
                listener=listen()
                self.endpoints.append('127.0.0.1:'+str(listener.getsockname()[1]))
                totals=self.traffic[str(i)]={'tx':0,'rx':0}
                def front(i=i, listener=listener, totals=totals):
                    with listener:
                        while not self.stop.is_set():
                            try: sock,_=listener.accept()
                            except socket.timeout: continue
                            with sock:
                                comm.Send([b'O',MPI.BYTE],dest=i,tag=OPEN)
                                comm.Recv([bytearray(1),MPI.BYTE],source=i,tag=READY)
                                bridge(comm,i,sock,totals)
                        comm.Send([b'\x00',MPI.BYTE],dest=i,tag=OPEN)
                self.threads.append(guarded(comm,front))
    def close(self):
        self.stop.set()
        for t in self.threads:
            t.join(30)
            if t.is_alive(): raise RuntimeError('RPC stream did not close after inference stopped.')
