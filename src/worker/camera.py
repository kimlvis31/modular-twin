"""Off-screen Isaac Sim capture for the warehouse replay. Imported only on request."""
from base64 import b64encode
from io import BytesIO

from common.protocol import check


class ReplayCamera:
    def __init__(self, stage):
        import omni.replicator.core as rep
        from pxr import Gf, UsdGeom, UsdLux
        self.gf = Gf
        path = "/World/ReplayCamera"
        camera = UsdGeom.Camera.Define(stage, path)
        camera.CreateFocalLengthAttr(16.)
        camera.CreateHorizontalApertureAttr(24.)
        camera.CreateVerticalApertureAttr(13.5)
        camera.CreateClippingRangeAttr((.1, 250.))
        self.transform = camera.AddTransformOp()
        sun = UsdLux.DistantLight.Define(stage, "/World/ReplaySun")
        sun.CreateIntensityAttr(1800.)
        sun.CreateAngleAttr(4.)
        sun.AddRotateXYZOp().Set((25., -32., 18.))
        self.product = rep.create.render_product(path, (1280, 720))
        self.rgb = rep.AnnotatorRegistry.get_annotator("rgb")
        self.rgb.attach([self.product])
        self.warm = False

    def capture(self, world, position):
        from PIL import Image
        gf = self.gf
        target = gf.Vec3d(*position)
        eye = target + gf.Vec3d(4., -6., 6.5)
        self.transform.Set(gf.Matrix4d().SetLookAt(eye, target, gf.Vec3d(0, 0, 1)).GetInverse())
        # Flush USD changes and the render pipeline at a fixed simulation time.
        before = world.current_time_step_index
        for _ in range(3 if self.warm else 8):
            world.render()
        pixels = self.rgb.get_data()
        check(world.current_time_step_index == before, "Camera advanced physics")
        check(pixels is not None and pixels.shape[:2] == (720, 1280), "Missing camera image")
        self.warm = True
        buf = BytesIO()
        Image.fromarray(pixels).convert("RGB").save(buf, format="JPEG", quality=85)
        return b64encode(buf.getvalue()).decode("ascii")

    def close(self):
        self.rgb.detach([self.product])
        self.product.destroy()
