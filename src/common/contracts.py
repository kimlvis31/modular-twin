"""Shared world coordinates, radio mounts and reference scene."""
from common.protocol import digest

# Metric coordinates, full box sizes and velocities in m/s.
SCENE = {
    "forklift": ([-3., 0., .75], [1.6, .8, 1.5], [3., 0., 0.]),
    "worker": ([0., 2., .9], [.45, .45, 1.8], [0., -.5, 0.]),
}
MOUNTS = {"front": [.45, 0., .35], "tag": [0., 0., .2]}
FRAME = dict(id="map", up="+Z", handedness="right", length="m", angle="rad", quaternion="wxyz")
SCENE_HASH = digest([SCENE, MOUNTS, FRAME])

def antenna(pose, offset):
    # Rotate the body-frame lever arm by q, then translate to the map.
    w, *u = pose["q_wxyz"]
    def cross(a, b):
        return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
    v = cross(u, offset)
    return [p + d + 2*(w*s + c) for p, d, s, c in zip(pose["p_m"], offset, v, cross(u, v))]
