"""Batched Sionna path solving. No distance-law, forced LOS or synthetic fallback."""
import math
import time
import sionna.rt as rt
import drjit as dr
import mitsuba as mi
import numpy as np
from radio.rt_scene import MATERIALS

CARRIERS = {5:6489600000, 9:7987200000}
BANDWIDTH = 499200000
PEAK_DBI = {5:2.5, 9:2.0}
KINDS = {1:"specular", 2:"diffuse", 4:"transmission", 8:"diffraction"}


def versions():
    if not mi.variant().startswith("cuda"):
        raise RuntimeError("CUDA required for this capture profile")
    return dict(sionna=rt.__version__, mitsuba=mi.__version__, drjit=dr.__version__,
                backend=mi.variant(), numpy=np.__version__)


def array(pattern, channel):
    if pattern == "cdk-proxy":
        # Rev B peak only. This sensitivity case has an assumed dipole elevation cut.
        pattern = f"mt_cdk_proxy_{channel}"
        scale = 10**(PEAK_DBI[channel]/20)

        def factory(**kwargs):
            def vertical(theta, phi):
                return mi.Complex2f(scale*dr.abs(dr.sin(theta)),0)
            return rt.PolarizedAntennaPattern(v_pattern=vertical, **kwargs)
        if pattern not in _registered:
            rt.register_antenna_pattern(pattern, factory)
            _registered.add(pattern)
    return rt.PlanarArray(num_rows=1,num_cols=1,pattern=pattern,polarization="V")


_registered = set()


def make_object(key, material, data, diffuse, materials=MATERIALS):
    mesh = mi.Mesh(key, len(data.vertices), len(data.faces))
    params = mi.traverse(mesh)
    params["vertex_positions"] = data.vertices.ravel()
    params["faces"] = data.faces.ravel()
    params.update()
    kind, thickness = materials[material]
    args = dict(name="rf_"+key,thickness=thickness,scattering_coefficient=.2 if diffuse else 0.)
    if kind == "proxy":
        radio = rt.RadioMaterial(relative_permittivity=35.,conductivity=4.,**args)
    else:
        radio = rt.ITURadioMaterial(itu_type=kind,**args)
    return rt.SceneObject(mi_mesh=mesh,name=key,radio_material=radio)


class PathEngine:
    """A single scene and a single time slice per batch. TX by RX Cartesian product."""
    def __init__(self, static, tx, rx, channel=5, pattern="iso", depth=2, rays=10000,
                 transmission=False, diffraction=False, diffuse=False, seed=31, *,
                 los=True, specular=True, edge_diffraction=False, diffraction_lit_region=True,
                 max_paths=None, deterministic=False, materials=None):
        self.materials = materials or MATERIALS
        versions()
        self.static = static
        self.tx, self.rx = tuple(tx),tuple(rx)
        if not self.tx or not self.rx or set(self.tx)&set(self.rx):
            raise ValueError("Distinct nonempty transmitter and receiver sets required")
        self.channel, self.pattern = channel,pattern
        self.solver = rt.PathSolver(deterministic=deterministic)
        self.scene = None
        self.settings = dict(max_depth=depth, samples_per_src=rays,
                             max_num_paths_per_src=max(10000,rays) if max_paths is None else max_paths,
                             los=los, specular_reflection=specular,
                             edge_diffraction=edge_diffraction, diffraction_lit_region=diffraction_lit_region,
                             synthetic_array=False, seed=seed, refraction=transmission,
                             diffuse_reflection=diffuse, diffraction=diffraction)

    def _build(self, moving):
        scene = rt.Scene()
        scene.frequency = CARRIERS[self.channel]
        scene.tx_array = scene.rx_array = array(self.pattern,self.channel)
        self.devices = {}
        for names, factory in ((self.tx,rt.Transmitter),(self.rx,rt.Receiver)):
            for name in names:
                d = factory(name=name.replace(".","_"),position=[0,0,0])
                scene.add(d)
                self.devices[name] = d
        objects, self.owners, self.dynamic = [], {}, {}
        for prefix, meshes in (("fixed_",self.static),("moving_",moving)):
            for material, data in meshes.items():
                obj = make_object(prefix+material,material,data,self.settings["diffuse_reflection"],self.materials)
                objects.append((obj,data))
                if prefix == "moving_":
                    self.dynamic[material] = obj.mi_mesh.id()+".vertex_positions"
        if objects:
            scene.edit(add=[obj for obj,_ in objects])
        self.owners = {obj.object_id:data.owners for obj,data in objects}
        self.scene = scene
        self.frequency = CARRIERS[self.channel]
        self.poses = {}

    def update(self, moving, positions):
        layout = {name:m.owners for name,m in moving.items()}
        if self.scene is None or self.layout != layout:
            self._build(moving)
            self.layout = layout
            self.uploaded = moving
        elif moving:
            params = self.scene.mi_scene_params
            updated = False
            for material,data in moving.items():
                if not data.immutable or data is not self.uploaded[material]:
                    params[self.dynamic[material]] = data.vertices.ravel()
                    updated = True
            if updated:
                params.update()
                self.scene.scene_geometry_updated()
                self.uploaded = moving
        for name,device in self.devices.items():
            xyz,yaw = positions[name]
            # Compare against this worker's last installed pose, including seeks.
            pose = (tuple(xyz),yaw)
            if self.poses.get(name)!=pose:
                device.position = list(xyz)
                device.orientation = [yaw,0.,0.]
                self.poses[name] = pose

    def solve(self, frequency=None, **options):
        start = time.perf_counter()
        target = frequency or CARRIERS[self.channel]
        if self.frequency!=target:
            self.scene.frequency = target
            self.frequency = target
        solve_start = time.perf_counter_ns()
        paths = self.solver(self.scene, **(self.settings | options))
        gain, delay = paths.cir(normalize_delays=False,out_type="numpy")
        valid = paths.valid.numpy()
        self.solve_interval = (solve_start,time.perf_counter_ns())
        self.solve_s = time.perf_counter()-start
        results = {(t,r):[] for t in self.tx for r in self.rx}
        if not valid.any():
            return results
        kinds = paths.interactions.numpy()
        objects = paths.objects.numpy()
        triangles = paths.primitives.numpy()
        xyz = paths.vertices.numpy()
        angles = [getattr(paths,k).numpy() for k in ("theta_t","phi_t","theta_r","phi_r","doppler")]
        for idx in zip(*np.nonzero(valid)):
            i,j = idx[0],idx[2]
            a, tau = complex(gain[idx+(0,)]),float(delay[idx])
            if not (tau >= 0 and math.isfinite(tau) and math.isfinite(abs(a))):
                raise ArithmeticError("Invalid path coefficient or delay")
            steps = []
            for n in range(kinds.shape[0]):
                k = (n,)+idx
                kind = int(kinds[k])
                if kind:
                    owner = self.owners[int(objects[k])][int(triangles[k])]
                    steps.append([KINDS[kind],owner,xyz[k].tolist()])
            results[self.tx[j],self.rx[i]].append(
                (tau,a.real,a.imag,steps,*(float(v[idx]) for v in angles)))
        for rows in results.values():
            rows.sort(key=lambda row:row[:3])
        return results
