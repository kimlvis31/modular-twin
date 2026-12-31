"""Direct WebRTC video. Signaling and camera control stay on the authenticated socket."""
import asyncio
from fractions import Fraction
import json
from queue import Empty
import struct
import sys
from time import monotonic
from zlib import crc32

from aiortc import (RTCConfiguration, RTCPeerConnection, RTCRtpSender,
                    RTCSessionDescription, VideoStreamTrack)
from av import VideoFrame

if __name__ == '__main__':
    from hour_isaac import WIDTH, HEIGHT, RTC_SIZES, rtc_size
else:
    from viewer.hour_isaac import WIDTH, HEIGHT, RTC_SIZES, rtc_size

BAND = 16


def description(sdp, address):
    """Advertise only the direct host candidate on the control connection's interface."""
    lines = []
    found = False
    for line in sdp.splitlines():
        if line.startswith('a=candidate:'):
            parts = line.split()
            if len(parts) < 8 or parts[4] != address or parts[7] != 'host' or parts[2].lower() != 'udp':
                continue
            found = True
        elif line.startswith('c=IN '):
            line = 'c=IN IP{} {}'.format(6 if ':' in address else 4, address)
        lines.append(line)
    if not found:
        raise ValueError('No matching WebRTC interface')
    return '\r\n'.join(lines) + '\r\n'


def peer():
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    connected = asyncio.Event()

    @pc.on('connectionstatechange')
    def changed():
        if pc.connectionState in ('connected', 'failed', 'closed'):
            connected.set()
    return pc, connected


# RTP frames can be lost or reordered, and their timestamps are rebased by the decoder.
# Encode a request number and checksum in one extra macroblock row, cropped before
# display. Never advance a replay from arrival order or an unverified frame.
def marker(number, width=WIDTH):
    raw = number.to_bytes(4, 'big')
    bits = int.from_bytes(raw, 'big') << 32 | crc32(raw)
    row = b''.join(bytes([255 if bit == '1' else 0]) * (3 * BAND) for bit in f'{bits:064b}')
    return row.ljust(width * 3, bytes(1)) * BAND


def identify(frame):
    if (frame.width, frame.height - BAND) not in RTC_SIZES:
        return None
    plane = frame.planes[0]
    row = memoryview(plane)[(frame.height - BAND//2) * plane.line_size:]
    code = 0
    for i in range(BAND//2, 64 * BAND, BAND):
        code = code * 2 + (row[i] > 128)
    n = code >> 32
    return n if crc32(n.to_bytes(4, 'big')) == code & 0xffffffff else None


class Camera(VideoStreamTrack):
    def __init__(self):
        super().__init__()
        self.available = asyncio.Event()
        self.latest = None
        self.origin = monotonic()
        self.last_sent = 0.
        self.flush = False

    async def recv(self):
        # Deliver a changed pose promptly. Follow with one frame to flush the RTP
        # jitter buffer. Idle refreshes allow recovery without another GPU render.
        if self.latest is None:
            await self.available.wait()
        elif not self.available.is_set():
            try:
                await asyncio.wait_for(self.available.wait(), .016 if self.flush else .5)
            except asyncio.TimeoutError:
                pass
        await asyncio.sleep(max(0, self.last_sent + 1/60 - monotonic()))
        self.flush = self.available.is_set()
        self.available.clear()
        self.last_sent = monotonic()
        width, height, pixels = self.latest
        frame = VideoFrame(width, height+BAND, 'rgb24')
        frame.planes[0].update(pixels)
        frame.pts = round((self.last_sent - self.origin) * 90000)
        frame.time_base = Fraction(1, 90000)
        return frame


async def send_video():
    # This process runs outside Kit, with only the replay package directory on sys.path.
    # The pinned aiortc VP8 encoder applies module-wide limits. This process
    # has one sender only. Keep adaptive receiver feedback within the new cap.
    from aiortc.codecs import vpx
    vpx.DEFAULT_BITRATE = 6_000_000
    vpx.MAX_BITRATE = 10_000_000
    pc, connected = peer()
    source = Camera()
    pc.addTrack(source)
    pipe = sys.stdin.buffer
    try:
        offer, local, remote = json.loads(pipe.readline())
        await pc.setRemoteDescription(RTCSessionDescription(description(offer, remote), 'offer'))
        await pc.setLocalDescription(await pc.createAnswer())
        print(json.dumps(description(pc.localDescription.sdp, local)), flush=True)
        await asyncio.wait_for(connected.wait(), 12)
        if pc.connectionState != 'connected':
            return
        def read_image():
            header = pipe.read(8)
            if not header:
                return None
            seq, width, height = struct.unpack('!IHH', header)
            rtc_size((width, height))
            size = width * height * 3
            data = pipe.read(size)
            if len(data) != size:
                return None
            return width, height, data + marker(seq, width)

        while image := await asyncio.to_thread(read_image):
            if pc.connectionState != 'connected':
                return
            source.latest = image
            source.available.set()
    finally:
        await pc.close()


async def receive_video(renderer, conn, stream, packet, reply):
    """Negotiate before the first request. Fall back on this same socket if ICE fails."""
    pc, connected = peer()
    track = pc.addTransceiver('video', direction='recvonly')
    track.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs
                               if c.mimeType.lower() in ('video/vp8', 'video/rtx')])
    task = None
    try:
        try:
            await pc.setLocalDescription(await pc.createOffer())
            offer = description(pc.localDescription.sdp, conn.getsockname()[0])
        except (ValueError, OSError):
            offer = None
        reply(conn, offer=offer)
        answer = (await asyncio.to_thread(packet, stream)).get('answer')
        if answer:
            try:
                sdp = description(answer, conn.getpeername()[0])
                await pc.setRemoteDescription(RTCSessionDescription(sdp, 'answer'))
                await asyncio.wait_for(connected.wait(), 7)
            except (ValueError, OSError, asyncio.TimeoutError):
                pass
        ok = pc.connectionState == 'connected'
        reply(conn, video=ok)
        if not ok:
            return False
        renderer.transport = 'WebRTC'
        renderer.results.put(('ready', 'WebRTC'))
        pending = {}
        last = 0
        active_since = monotonic()
        heartbeat = active_since
        received = None

        async def consume():
            nonlocal last, active_since, received
            while True:
                frame = await track.receiver.track.recv()
                received = monotonic()
                seq = identify(frame)
                if not seq or seq <= last or seq not in pending:
                    continue
                t, target, size = pending[seq]
                if (frame.width, frame.height - BAND) != size:
                    continue
                rgb = frame.reformat(format='rgb24').planes[0]
                renderer.video.append((seq, t, target, bytes(rgb), rgb.line_size))
                last = seq
                active_since = monotonic()
                while pending and next(iter(pending)) <= last:
                    pending.pop(next(iter(pending)))

        task = asyncio.create_task(consume())
        while not renderer.closed.is_set():
            if task.done() or pc.connectionState in ('failed', 'closed'):
                raise ConnectionError('WebRTC disconnected')
            newest = None
            try:
                while True:
                    newest = renderer.requests.get_nowait()
            except Empty:
                pass
            now = monotonic()
            if newest:
                seq, t, target = newest
                if not pending:
                    active_since = now
                size = renderer.size
                pending[seq] = t, target, size
                if len(pending) > 512:
                    pending.pop(next(iter(pending)))
                reply(conn, seq=seq, t=t, target=target, size=size)
                heartbeat = now
            elif now - heartbeat > 3:
                reply(conn, idle=True)
                heartbeat = now
            if received is not None and now - received > 10:
                raise ConnectionError('Video stream stopped')
            if pending and now - active_since > (15 if last else 480):
                raise TimeoutError('No matching WebRTC image')
            await asyncio.sleep(.004)
        return True
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await pc.close()


if __name__ == '__main__':
    asyncio.run(send_video())
