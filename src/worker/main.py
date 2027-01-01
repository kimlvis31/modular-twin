"""Standalone physics worker. Run locally via main.py or listen with mutual TLS."""

import argparse
import socket
import ssl
import sys

from common.protocol import check, serve
from common.contracts import FRAME, SCENE_HASH
from common.version import VERSIONS, worker_signature
from worker.physics import Isaac, Motion


def factory(engine):
    def create(data):
        check(data["engine"] == engine and data["engine_version"] == VERSIONS[engine], "Engine")
        check(data["frame"] == FRAME, "Frame")
        check(data.get("worker_signature")==worker_signature(),"Worker code mismatch")
        if engine == "isaac":
            from pathlib import Path
            import os
            version = (Path(os.environ["ISAAC_PATH"]) / "VERSION").read_text().strip()
            check(version.split("-")[0] == VERSIONS[engine], "Isaac version")
        if data["config"].get("scene_id") == "a03" or data["config"].get("interactive"):
            from worker.stage import Replay
            return Replay(data)
        check(data["scene_sha256"] == SCENE_HASH and data["config"] == {"scene_id": "crossing"}, "Scene")
        return Isaac(data) if engine == "isaac" else Motion(data)
    return create


def server_context(args):
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=args.ca)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(args.cert, args.key)
    return ctx


def serve_peer(peer, args, ctx=None):
    with peer:
        if ctx is None:
            ctx = server_context(args)
        try:
            peer.settimeout(30)
            peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with ctx.wrap_socket(peer, server_side=True) as sock:
                names = sock.getpeercert().get("subjectAltName", ())
                check(("DNS", args.client_name) in names, "Client identity")
                sock.settimeout(300)
                serve(sock, factory(args.engine))
        except (ConnectionError, TimeoutError, ssl.SSLError) as exc:
            print("Session interrupted:", type(exc).__name__, file=sys.stderr)
        except (ValueError, KeyError, TypeError) as exc:
            # A rejected identity, manifest or frame must not kill the listener.
            print("Session rejected:", type(exc).__name__, file=sys.stderr)


def serve_remote(args):
    check(all([args.ca, args.cert, args.key, args.client_name]), "mTLS settings required")
    check(args.sessions >= 1, "Expected positive session count")
    ctx = server_context(args)
    with socket.create_server((args.listen, args.port)) as listener:
        if args.port==0:
            listener.settimeout(60)
        print("Worker listening", listener.getsockname()[1], flush=True)
        for _ in range(args.sessions):
            peer, _ = listener.accept()
            if args.engine != "isaac" or args.sessions == 1:
                serve_peer(peer, args, ctx)
                continue

            # Kit shutdown can exit its host interpreter. Keep the listening
            # socket in the parent and run each Isaac world in a fresh process.
            from multiprocessing import get_context
            child = get_context("spawn").Process(target=serve_peer, args=(peer, args))
            with peer:
                child.start()
            try:
                child.join()
                if child.exitcode:
                    print("Isaac session exited:", child.exitcode, file=sys.stderr)
            finally:
                if child.is_alive():
                    child.terminate()
                    child.join(10)
                    if child.is_alive():
                        child.kill()
                        child.join()
                child.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--engine", choices=VERSIONS, required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--connect", type=int)
    group.add_argument("--listen")
    p.add_argument("--port", type=int, default=5607)
    p.add_argument("--ca")
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--client-name")
    p.add_argument("--sessions",type=int,default=1)
    args = p.parse_args()
    sys.argv[:] = [sys.argv[0]]
    if args.connect:
        token = sys.stdin.buffer.read(32)
        check(len(token) == 32, "Missing token")
        with socket.create_connection(("127.0.0.1", args.connect), timeout=15) as sock:
            sock.sendall(token)
            sock.settimeout(300)
            try:
                serve(sock, factory(args.engine))
            except ConnectionError as exc:
                print("Local controller disconnected:",type(exc).__name__,file=sys.stderr)
    else:
        serve_remote(args)


if __name__ == "__main__":
    main()
