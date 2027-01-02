"""Start one on-demand A03 renderer and exchange frames outside the Qt thread."""
from collections import deque
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import socket
import ssl
import subprocess
from threading import Event, Thread

from viewer.hour_isaac import WIDTH, HEIGHT, line, reply, scene_paths

ROOT = Path(__file__).resolve().parents[2]
REMOTE = r'''set -eu
umask 077
base="$HOME/modular-twin"
runtime="$base/replay/runtime"
mkdir -p "$runtime/home" "$runtime/tmp"
cd "$runtime"
ulimit -c 0
export HOME="$runtime/home" TMPDIR="$runtime/tmp" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="$HOME/.cache" XDG_DATA_HOME="$HOME/.local/share" XDG_CONFIG_HOME="$HOME/.config"
export CUDA_CACHE_PATH="$HOME/cuda" __GL_SHADER_DISK_CACHE_PATH="$HOME/gl"
unset PYTHONEXE PYTHONHOME PYTHONPATH
exec "$base/.tools/isaacsim/python.sh" -B -u "$base/replay/hour_isaac.py" --remote'''


@dataclass(frozen=True)
class Location:
    remote: bool = False
    host: str = ''
    installation: str = os.environ.get('ISAAC_ROOT', r'C:\isaacsim')

    def command(self):
        if self.remote:
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,252}', self.host):
                raise ValueError('Enter an SSH host alias')
            return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                    '-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no',
                    '-o', 'ServerAliveInterval=15', self.host, REMOTE]
        launcher = Path(self.installation) / ('python.bat' if os.name == 'nt' else 'python.sh')
        if not launcher.is_file():
            raise ValueError('Select an Isaac Sim standalone installation')
        return [str(launcher.resolve()), '-B', '-u', str(Path(__file__).with_name('hour_isaac.py')), '--local']


def registered_targets(authority=None, certs=None):
    authority = authority or Path(os.getenv('MT_CA_DIR', ROOT / '.mt-ca'))
    certs = certs or Path(os.getenv('MT_CERT_DIR', ROOT / 'certs'))
    # Local selection never scans the network or starts an engine.
    yield 'Local', Location()
    names = {p.stem for folder in (authority / 'issued', certs / 'workers')
             for p in folder.glob('*.pem') if p.is_file()}
    for name in sorted(names):
        if name.lower() != 'local' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,252}', name):
            yield name, Location(True, name)


def recording(folder, assets=None):
    info = json.loads((folder / 'provenance.json').read_text(encoding='utf8'))
    site=info.get('site','A03')
    if site not in ('A02','A03','A05'):
        raise ValueError('Unknown site')
    clip = folder / (site+'_hour.usda')
    digest = hashlib.sha256(clip.read_bytes()).hexdigest()
    if digest != info['outputs_sha256'][clip.name]:
        raise ValueError('The USD clip does not match the saved recording')
    policy = site if site!='A03' else info.get('storage', 'hour')
    # The A03 base clip is two directories below the project, like the original hour layer.
    if info.get('base') and site=='A03':
        policy='hour'
    hashes = dict(info['assets_sha256'], clip=digest)
    # The schedule can predate the experiment's USD library. Keep the clip
    # pinned to its provenance, but verify models against the actual run.
    if assets:
        for key in hashes.keys() - {"clip"}:
            if key+".usda" in assets:
                hashes[key] = assets[key+".usda"]
    elif hashes.get("library/Worker") == "44b736978d8c8d42bfd972de8d7f605022c8571497053b6a8280372129f20d4f":
        # Motion-only clips from 5f61403 predate the RF flags in 3e5432e.
        # The two USD revisions have identical geometry and materials. Never
        # apply this exception to a simulation with pinned experimental assets.
        worker = scene_paths(ROOT, policy)["library/Worker"]
        revised = "c4219dc03ac08a26ee46ced549d360a39b24b947d5d4ae59876e8054ca503c75"
        if hashlib.sha256(worker.read_bytes()).hexdigest() == revised:
            hashes["library/Worker"] = revised
    # The base facility references an inactive inspector even in truck-only exports.
    if policy == 'hour' and 'library/Worker' not in hashes:
        inspector = scene_paths(ROOT, policy)['library/Worker']
        hashes['library/Worker'] = hashlib.sha256(inspector.read_bytes()).hexdigest()
    result = dict(policy=policy, hashes=hashes)
    if info.get('base'):
        result['base'] = info['base']
    return result


def scene_files(folder, hello, clip=None):
    paths = scene_paths(ROOT, hello['policy'])
    paths['clip'] = folder / paths['clip'].name
    data = {key: clip if key=="clip" and clip is not None else path.read_bytes()
            for key,path in paths.items()}
    if {k:hashlib.sha256(v).hexdigest() for k,v in data.items()} != hello['hashes']:
        raise ValueError('Local scene assets do not match this recording')
    return data


def packet(stream):
    header = line(stream)
    if 'error' in header:
        raise ValueError(header['error'])
    return header


class Renderer(Thread):
    """Use direct video when available, or a single outstanding JPEG request."""
    def __init__(self, folder, location):
        super().__init__(daemon=True)
        self.folder = folder
        self.assets = None
        self.executed = self.clip = None
        self.location = location
        self.transport = 'JPEG'
        self.size = (WIDTH, HEIGHT)
        self.resizable = False
        self.video = deque(maxlen=1)
        self.requests = Queue()
        self.results = Queue()
        self.closed = Event()
        self.conn = None

    def close(self):
        self.closed.set()
        self.requests.put(None)
        if self.conn is not None:
            try:
                self.conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self):
        try:
            self.launch()
        except Exception as exc:
            if not self.closed.is_set():
                self.results.put(('error', str(exc) or 'Renderer disconnected'))

    def launch(self):
        hello = recording(self.folder, self.assets)
        if self.executed is not None:
            from environments.warehouse.hour_export import make_usd
            # Build from committed positions. Do not touch the reference USD.
            self.clip = make_usd(self.executed,self.folder).encode()
            hello["hashes"]["clip"] = hashlib.sha256(self.clip).hexdigest()
            if not self.location.remote:
                from tempfile import TemporaryDirectory
                with TemporaryDirectory(dir=os.getenv("MT_TEST_DIR"),prefix="mt-live-") as name:
                    root = Path(name)
                    paths = scene_paths(root,hello["policy"])
                    for key,body in scene_files(self.folder,hello,self.clip).items():
                        path = paths[key]
                        path.parent.mkdir(parents=True,exist_ok=True)
                        path.write_bytes(body)
                    hello.pop("base",None)
                    return self.connect_worker(hello,root)
        return self.connect_worker(hello)

    def connect_worker(self,hello,session=None):
        cmd = self.location.command()
        if session:
            cmd += [str(session)]
        work = ROOT
        if not self.location.remote:
            work = (Path(os.environ['MT_TEST_DIR']) if os.getenv('MT_TEST_DIR') else
                    Path(os.getenv('LOCALAPPDATA', Path.home() / '.cache')) / 'modular-twin/isaac-replay')
            work.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, cwd=work,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            for message in proc.stdout:
                if message.startswith(b'A03 '):
                    _, host, port, token = message.decode('ascii').split()
                    break
            else:
                raise ValueError('Cannot start renderer. Check location and installation.')
            if self.closed.is_set():
                return
            self.results.put(('progress', 1))
            with socket.create_connection((host, int(port)), timeout=15) as raw:
                raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if self.location.remote:
                    certs = Path(os.getenv('MT_CERT_DIR', ROOT / 'certs'))
                    ctx = ssl.create_default_context(cafile=certs / 'ca.pem')
                    ctx.load_cert_chain(certs / 'controller.pem', certs / 'controller.key')
                    conn = ctx.wrap_socket(raw, server_hostname=host)
                else:
                    if host != '127.0.0.1':
                        raise ValueError('Expected a local renderer')
                    conn = raw
                with conn:
                    self.conn = conn
                    if not self.closed.is_set():
                        self.exchange(conn, token, hello)
        finally:
            proc.stdout.close()
            try:
                proc.wait(45)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(10)

    def next_packet(self, stream):
        while True:
            data = packet(stream)
            if 'loading' not in data:
                return data
            self.results.put(('loading', (data['loading'], data['loaded'], data['total'])))

    def exchange(self, conn, token, hello):
        conn.settimeout(480)
        self.results.put(('progress', 2))
        payload = scene_files(self.folder, hello, self.clip) if self.location.remote else {}
        hello['progress'] = True
        if self.location.remote and os.getenv('MT_REPLAY_VIDEO', 'auto').lower() != 'jpeg':
            try:
                from viewer.hour_rtc import receive_video
                hello['rtc_size'] = list(self.size)
            except (ImportError, OSError):
                pass
        reply(conn, token=token, sizes={k:len(v) for k,v in payload.items()}, **hello)
        with conn.makefile('rb') as stream:
            if payload:
                if packet(stream).get('upload') is not True:
                    raise ValueError('Remote renderer does not support temporary uploads')
                total = sum(map(len, payload.values()))
                sent = last_report = 0
                for data in payload.values():
                    for offset in range(0, len(data), 262144):
                        chunk = data[offset:offset+262144]
                        conn.sendall(chunk)
                        sent += len(chunk)
                        if sent == total or sent - last_report >= 262144:
                            self.results.put(('loading', ('Sending scene', sent, total)))
                            last_report = sent
                payload.clear()
            if packet(stream).get('verified') is not True:
                raise ValueError('Recording verification failed')
            self.results.put(('progress', 3))
            ready = self.next_packet(stream)
            if ready.get('ready') is not True:
                raise ValueError('Invalid renderer handshake')
            # The first frame can compile RTX shaders on a cold system.
            if ready.get('webrtc') and hello.get('rtc_size'):
                self.resizable = ready.get('resize') is True
                import asyncio
                self.results.put(('loading', ('Connecting WebRTC', None, None)))
                if asyncio.run(receive_video(self, conn, stream, packet, reply)):
                    return
            self.results.put(('ready', None))
            while not self.closed.is_set():
                try:
                    request = self.requests.get(timeout=5)
                except Empty:
                    conn.settimeout(10)
                    reply(conn, idle=True)
                    if packet(stream).get('idle') is not True:
                        raise ValueError('Renderer heartbeat failed')
                    conn.settimeout(60)
                    continue
                if request is None:
                    return
                t, target = request
                reply(conn, t=t, target=target)
                header = self.next_packet(stream)
                size = header['size']
                if not 0 < size <= 4_000_000 or not abs(header['t'] - t) <= 1/60:
                    raise ValueError('Invalid frame size or time')
                image = stream.read(size)
                if len(image) != size:
                    raise EOFError('Incomplete frame')
                conn.settimeout(60)
                self.results.put(('frame', image))
