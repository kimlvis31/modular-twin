"""Render a recorded warehouse USD timeline for one authenticated viewer."""
import hashlib
import io
import json
import math
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import struct
import subprocess
import threading
import time

WIDTH, HEIGHT = 1536, 960
JPEG_SIZE = (1024, 640)
RTC_SIZES = (JPEG_SIZE, (1280, 800), (WIDTH, HEIGHT), (1920, 1200))


def rtc_size(value):
    if (not isinstance(value, (list, tuple)) or any(type(n) is not int for n in value)
            or tuple(value) not in RTC_SIZES):
        raise ValueError('Unsupported WebRTC resolution')
    return tuple(value)

LAYERS = ('A03', 'library/Forklift', 'library/Freight', 'library/Pallet',
          'library/Inbound', 'library/Outbound', 'library/Worker')


def scene_paths(root, policy):
    if policy in ('A02','A05'):
        models=('Worker','Forklift','Inbound','Outbound','Stack1','Stack2','Stack3','Pallet','Paper') if policy=='A02' else (
                'Worker','Cart','Rack','Bridge','Forklift')
        layers={key:root/'assets/warehouse'/(key+'.usda') for key in [policy,*('library/'+v for v in models)]}
        return dict(layers,clip=root/'outputs'/(policy.lower()+'_hour')/(policy+'_hour.usda'))
    if policy not in ('COL', 'CTD', 'hour'):
        raise ValueError('Unknown scene')
    people = policy != 'hour'
    folder = root / 'outputs' / ('a03_people/' + policy if people else 'a03_hour')
    layers = {key: root / 'assets/warehouse' / (key + '.usda')
              for key in LAYERS}
    return dict(layers, clip=folder / 'A03_hour.usda')


def check_recording(root, hello):
    paths = scene_paths(root, hello['policy'])
    if 'base' in hello:
        key = {'A02':'a2_base','hour':'a3_base','A05':'a5_base'}.get(hello['policy'])
        if not key or hello['base'] != key:
            raise ValueError('Unknown base scene')
        paths['clip'] = root / 'outputs' / key / paths['clip'].name
    if {k: hashlib.sha256(p.read_bytes()).hexdigest() for k,p in paths.items()} != hello['hashes']:
        raise ValueError('Recording or asset checksum mismatch')
    return paths['clip']


def receive_recording(root, hello, stream):
    # The peer supplies bytes, never file names or filesystem destinations.
    paths = scene_paths(root, hello['policy'])
    sizes = hello['sizes']
    if (set(sizes) != set(paths) or set(hello['hashes']) != set(paths)
            or any(type(n) is not int or not 0 < n <= 16*1024*1024 for n in sizes.values())
            or sum(sizes.values()) > 32*1024*1024):
        raise ValueError('Invalid warehouse scene manifest')
    allowed = {p.resolve() for p in paths.values()}
    for key, path in paths.items():
        data = stream.read(sizes[key])
        if len(data) != sizes[key] or hashlib.sha256(data).hexdigest() != hello['hashes'][key]:
            raise ValueError('Incomplete or mismatched scene transfer')
        if not data.startswith(b'#usda 1.0'):
            raise ValueError('Expected a warehouse USDA layer')
        parts = data.decode('utf8').split('@')
        if len(parts) % 2 == 0 or any((path.parent / ref).resolve() not in allowed
                                     for ref in parts[1::2]):
            raise ValueError('Scene references an unexpected layer')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as output:
            output.write(data)
    return paths['clip']


def line(stream):
    data = stream.readline(4096)
    if not data:
        raise EOFError
    if not data.endswith(b'\n'):
        raise ValueError('Invalid message length')
    return json.loads(data)


def reply(conn, **fields):
    conn.sendall(json.dumps(fields).encode() + b'\n')


def open_scene(ctx, app, clip, report):
    report('Opening USD scene')
    done = []
    if not ctx.open_stage_with_callback(clip.as_posix(), lambda ok, err: done.append((ok, err))):
        raise ValueError('Cannot start USD loading')
    deadline = time.monotonic() + 420
    previous = None
    while not done:
        if time.monotonic() > deadline:
            raise TimeoutError('USD stage open timed out')
        app.update()
        _, loaded, total = ctx.get_stage_loading_status()
        if total > 0 and 0 <= loaded <= total and previous != (loaded, total):
            report('Loading USD files', loaded, total)
            previous = loaded, total
    if not done[0][0]:
        raise ValueError('USD open failed')


def stop_video(proc):
    if proc:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(5)
        proc.stdout.close()


def negotiate(conn, stream, packages):
    import select
    offer = line(stream)['offer']
    proc = answer = None
    try:
        if offer:
            env = dict(os.environ, PYTHONPATH=str(packages))
            for name in ('PYTHONHOME', 'LD_LIBRARY_PATH', 'LD_PRELOAD'):
                env.pop(name, None)
            script = Path(__file__).with_name('hour_rtc.py')
            proc = subprocess.Popen(['/usr/bin/python3', '-S', '-B', str(script)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
            request = [offer, conn.getsockname()[0], conn.getpeername()[0]]
            proc.stdin.write(json.dumps(request).encode() + b'\n')
            proc.stdin.flush()
            if select.select([proc.stdout], [], [], 6)[0]:
                answer = json.loads(proc.stdout.readline(16384))
    except (OSError, ValueError):
        answer = None
    try:
        reply(conn, answer=answer)
        if line(stream)['video'] and answer:
            result, proc = proc, None
            return result
    finally:
        stop_video(proc)


def latest_requests(stream):
    """Read camera control independently of GPU work, keeping just the newest pose."""
    from collections import deque
    mailbox = deque(maxlen=1)
    changed = threading.Condition()

    def receive():
        try:
            while True:
                request = line(stream)
                if not request.get('idle'):
                    with changed:
                        mailbox.append(request)
                        changed.notify()
        except (EOFError, OSError, ValueError):
            pass
        finally:
            with changed:
                mailbox.append(None)
                changed.notify()

    threading.Thread(target=receive, daemon=True).start()
    while True:
        with changed:
            changed.wait_for(lambda: bool(mailbox))
            request = mailbox.pop()
        if request is None:
            return
        yield request


def render(conn, stream, clip, hello):
    def report(label, loaded=None, total=None):
        if hello.get('progress'):
            reply(conn, loading=label, loaded=loaded, total=total)

    report('Importing Isaac Sim')
    sys.argv = [sys.argv[0], '--portable-root', str(Path.cwd()), '--portable',
                '--/app/enableTelemetry=false', '--/app/file/ignoreUnsavedOnExit=true',
                '--/app/asyncRendering=false', '--/app/extensions/registryEnabled=false',
                '--/app/renderer/skipWhileMinimized=false', '--/rtx/post/dlss/execMode=2',
                '--/log/level=warning']
    from isaacsim import SimulationApp
    packages = Path(__file__).with_name('rtc-packages')
    rtc = bool(hello.get('rtc_size') and isinstance(conn, ssl.SSLSocket)
               and packages.is_dir() and Path(__file__).with_name('hour_rtc.py').is_file())
    width, height = rtc_size(hello['rtc_size']) if rtc else JPEG_SIZE
    report('Starting Isaac Sim')
    video = None
    app = SimulationApp({'headless': True, 'renderer': 'RealTimePathTracing', 'multi_gpu': False, 'sync_loads': True,
                         'width': width, 'height': height, 'create_new_stage': False,
                         'disable_viewport_updates': True})
    try:
        import omni.usd
        import omni.replicator.core as rep
        from omni.timeline import get_timeline_interface
        from pxr import Gf, UsdGeom
        from PIL import Image

        ctx = omni.usd.get_context()
        open_scene(ctx, app, clip, report)
        report('Preparing replay camera')
        stage = ctx.get_stage()
        if not stage or stage.GetCompositionErrors() or not stage.GetPrimAtPath('/Hour/Facility'):
            raise ValueError('Incomplete warehouse stage')
        stage.SetEditTarget(stage.GetSessionLayer())
        fps = stage.GetTimeCodesPerSecond()
        duration = stage.GetEndTimeCode() / fps
        camera = UsdGeom.Camera.Define(stage, '/Hour/Replay')
        camera.CreateHorizontalApertureAttr(36.)
        camera.CreateVerticalApertureAttr(22.5)
        camera.CreateClippingRangeAttr((.05, 500.))
        camera.CreateFocalLengthAttr(32.)
        transform = camera.AddTransformOp()
        timeline = get_timeline_interface()
        timeline.pause()
        timeline.set_end_time(duration)
        rep.orchestrator.set_capture_on_play(False)
        for _ in range(5):
            app.update()
        reply(conn, ready=True, webrtc=rtc, resize=rtc)
        if rtc:
            video = negotiate(conn, stream, packages)
        if not video:
            width, height = JPEG_SIZE
        product = rep.create.render_product('/Hour/Replay', (width, height))
        rgb = rep.annotators.get('rgb')
        rgb.attach(product)
        last_time = None
        requests = latest_requests(stream) if video else iter(lambda: line(stream), None)
        for req in requests:
            if req.get('idle'):
                reply(conn, idle=True)
                continue
            if video and 'size' in req:
                size = rtc_size(req['size'])
                if size != (width, height):
                    # Switch the camera output only. Keep the USD stage, timeline,
                    # Replicator session and WebRTC connection alive.
                    rgb.detach(product)
                    product.destroy()
                    app.update()
                    width, height = size
                    product = rep.create.render_product('/Hour/Replay', size)
                    rgb.attach(product)
                    last_time = None
            t, target = req['t'], req['target']
            if not math.isfinite(t) or not 0 <= t <= duration:
                raise ValueError('Time outside recording')
            if last_time != t:
                timeline.set_current_time(t)
            if not isinstance(target, list) or len(target) != 5:
                raise ValueError('Invalid camera')
            x, y, yaw, pitch, distance = target
            if not (0 <= x <= 175 and 0 <= y <= 104 and 0 <= yaw <= 360
                    and 5 <= pitch <= 89 and 1 <= distance <= 255):
                raise ValueError('Invalid orbit camera')
            a, b = math.radians(yaw), math.radians(pitch)
            center = Gf.Vec3d(x, y, .9)
            eye = center + distance * Gf.Vec3d(math.sin(a)*math.cos(b),
                                                -math.cos(a)*math.cos(b), math.sin(b))
            matrix = Gf.Matrix4d().SetLookAt(eye, center, Gf.Vec3d(0, 0, 1)).GetInverse()
            transform.Set(matrix)
            if last_time is None:
                if not video:
                    report('Preparing first RTX frame')
                for _ in range(5):
                    app.update()
                subframes = 8
            else:
                if last_time != t or not video:
                    app.update()
                subframes = 1 if video else 2
            rep.orchestrator.step(rt_subframes=subframes, delta_time=0.0)
            last_time = t
            pixels = rgb.get_data()
            if pixels is None or pixels.shape[:2] != (height, width):
                raise ValueError('Missing rendered frame')
            actual = timeline.get_current_time()
            if abs(actual - t) > 1 / fps:
                raise ValueError('Timeline did not seek to the requested time')
            if video:
                video.stdin.write(struct.pack('!IHH', req['seq'], width, height))
                video.stdin.write(Image.fromarray(pixels).convert('RGB').tobytes())
                video.stdin.flush()
                continue
            buf = io.BytesIO()
            Image.fromarray(pixels).convert('RGB').save(buf, 'JPEG', quality=85)
            reply(conn, t=actual, size=buf.tell())
            conn.sendall(buf.getbuffer())
    except (EOFError, ConnectionError):
        pass
    except Exception as error:
        reply(conn, error=str(error)[:180])
        raise
    finally:
        if video:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            stop_video(video)
        conn.close()
        app.close()


def main():
    if sys.argv[1:] == ['--remote']:
        # Kit may terminate its interpreter without running Python finalizers.
        # Keep the lifetime of the uploaded files in a separate, non-Kit process.
        import signal
        import tempfile
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        with tempfile.TemporaryDirectory(prefix='a03-session-', dir=Path.cwd()) as folder:
            return subprocess.call([sys.executable, '-B', '-u', __file__, '--session', folder])
    if len(sys.argv) == 3 and sys.argv[1] == '--session':
        root = Path(sys.argv[2])
        certs = Path(__file__).resolve().parent.parent / 'certs'
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_verify_locations(cafile=certs / 'ca.pem')
        tls.load_cert_chain(certs / 'worker.pem', certs / 'worker.key')
        tls.verify_mode = ssl.CERT_REQUIRED
        client, _, host, _ = os.environ['SSH_CONNECTION'].split()
    elif sys.argv[1:2] == ['--local'] and len(sys.argv) in (2,3):
        root = Path(sys.argv[2]) if len(sys.argv)==3 else Path(__file__).resolve().parents[2]
        host = client = '127.0.0.1'
        tls = None
    else:
        raise ValueError('Expected --remote or --local')
    token = secrets.token_hex(32)
    with socket.create_server((host, 0)) as server:
        server.settimeout(20)
        print('A03', host, server.getsockname()[1], token, flush=True)
        os.dup2(2, 1)
        peer, addr = server.accept()
    with peer:
        if addr[0] != client:
            return
        if tls:
            # Detect a silent network loss even when the timeline is paused.
            peer.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for option, value in (('TCP_KEEPIDLE', 10), ('TCP_KEEPINTVL', 3),
                                  ('TCP_KEEPCNT', 3), ('TCP_USER_TIMEOUT', 20000)):
                if hasattr(socket, option):
                    peer.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
        peer.settimeout(15)
        peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with (tls.wrap_socket(peer, server_side=True) if tls else peer) as conn:
            if tls and ('DNS', 'controller') not in conn.getpeercert().get('subjectAltName', ()):
                return
            with conn.makefile('rb') as stream:
                hello = line(stream)
                if not secrets.compare_digest(hello['token'], token):
                    return
                try:
                    if tls:
                        reply(conn, upload=True)
                        conn.settimeout(90)
                        clip = receive_recording(root, hello, stream)
                    else:
                        clip = check_recording(root, hello)
                    reply(conn, verified=True)
                except (OSError, ValueError) as error:
                    reply(conn, error=str(error))
                    return
                # Stop this dedicated process if the viewer disappears during a long RTX warmup.
                if tls:
                    import select
                    def watch_disconnect():
                        poll = select.poll()
                        poll.register(conn, select.POLLRDHUP | select.POLLHUP | select.POLLERR)
                        if poll.poll() and not finished.wait(15):
                            os._exit(0)
                    finished = threading.Event()
                    threading.Thread(target=watch_disconnect, daemon=True).start()
                conn.settimeout(600)
                try:
                    render(conn, stream, clip, hello)
                finally:
                    if tls:
                        finished.set()


if __name__ == '__main__':
    sys.exit(main())
