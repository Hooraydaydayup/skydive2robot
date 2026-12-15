"""Procedural RGB views for the mock workcell. Geometry is in millimetres.

Pillow draws the projected geometry directly into memory. No scene geometry,
camera metadata or object positions are sent to the browser.
"""

from __future__ import annotations

import base64
import io

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

X, Y, Z = np.eye(3)
WHITE = (221, 230, 236)
STEEL = (121, 143, 162)
DARK = (48, 64, 80)
RUBBER = (32, 43, 53)
TEAL = (24, 153, 164)


def _unit(v):
    return v / np.linalg.norm(v)


def _basis(axis):
    z = _unit(axis)
    x = _unit(np.cross(Y if abs(z[1]) < 0.9 else X, z))
    return np.array([x, np.cross(z, x), z])


def _rotation(quat):
    """Local basis vectors as rows, for world-frame wxyz orientation."""
    w, x, y, z = _unit(np.asarray(quat, dtype=float))
    return np.array(
        [
            [1 - 2 * y * y - 2 * z * z, 2 * x * y + 2 * w * z, 2 * x * z - 2 * w * y],
            [2 * x * y - 2 * w * z, 1 - 2 * x * x - 2 * z * z, 2 * y * z + 2 * w * x],
            [2 * x * z + 2 * w * y, 2 * y * z - 2 * w * x, 1 - 2 * x * x - 2 * y * y],
        ]
    )


class _Camera:
    def __init__(self, width, eye, forward, right, focal):
        self.size = (width, width * 9 // 16)
        self.eye = eye
        self.axes = np.array([right, np.cross(forward, right), forward]).T
        self.focal = focal
        self.center = np.asarray(self.size) / 2
        self.im = Image.new("RGB", self.size, "#acbcc8")
        self.pen = ImageDraw.Draw(self.im)
        self.faces = []

    def _project(self, vertices):
        return self.center + vertices[..., :2] * (self.focal / vertices[..., 2:])

    def _flat(self, points, color, width=0, pen=None):
        # Clip ground geometry when a wrist rotates toward the horizon.
        vs = (np.asarray(points) - self.eye) @ self.axes
        if np.min(vs[:, 2]) < 3:
            clipped = []
            prev = vs[-1]
            for v in vs:
                if (v[2] >= 3) != (prev[2] >= 3):
                    clipped.append(prev + (v - prev) * ((3 - prev[2]) / (v[2] - prev[2])))
                if v[2] >= 3:
                    clipped.append(v)
                prev = v
            if len(clipped) < (2 if width else 3):
                return
            vs = np.asarray(clipped)
        coords = self._project(vs).reshape(-1).tolist()
        if width:
            self.pen.line(coords, color, width=width)
        else:
            (pen or self.pen).polygon(coords, color)

    def table(self, shadows):
        self._flat([(-480, -295, 0), (480, -295, 0), (480, 410, 0), (-480, 410, 0)], "#d6dfe5")
        for n in range(-9, 10):
            color = "#c8d3db" if n % 2 else "#c1ced7"
            self._flat([(n * 50, -295, 0), (n * 50, 410, 0)], color, 1)
            if -5 <= n <= 8:
                self._flat([(-480, n * 50, 0), (480, n * 50, 0)], color, 1)
        for y in (-288, 400):
            self._flat([(-480, y, 0), (480, y, 0)], "#889dae", 5)
        # Two penumbra sizes keep contacts clear under floating grippers.
        t = np.arange(24) * (2 * np.pi / 24)
        ring = np.stack([np.cos(t), np.sin(t), np.zeros_like(t)], axis=1)
        for soft in (True, False):
            mask = Image.new("L", self.size)
            brush = ImageDraw.Draw(mask)
            for pos, radius in shadows:
                h = max(0, pos[2])
                if not soft and h > 25:
                    continue
                center = pos * [1, 1, 0] + [h * 0.18, -h * 0.12, 0]
                self._flat(
                    center + ring * (radius * (1.35 if soft else 1)), 38 if soft else 87, pen=brush
                )
            self.im.paste((30, 49, 69), mask=mask.filter(ImageFilter.GaussianBlur(20 if soft else 6)))

    def solid(self, center, outline, height, rgb, axes, bevel):
        """Convex prism with a small chamfer on both caps and flat-lit facets."""
        ring = np.asarray(outline)
        span = np.maximum(1, np.max(np.abs(ring), axis=0))
        end = ring * (1 - bevel / span)
        levels = [
            (end, -height / 2),
            (ring, -height / 2 + bevel),
            (ring, height / 2 - bevel),
            (end, height / 2),
        ]
        local = np.array([np.column_stack((points, np.full(len(points), z))) for points, z in levels])
        world = local @ axes + center
        v = (world - self.eye) @ self.axes
        if v[..., 2].min() < 2:
            return
        xy = self._project(v)
        # Consistent CCW outline viewed along the local positive Z axis.
        edges = np.roll(world, -1, axis=1) - world
        normals = np.cross(edges[:-1], world[1:] - world[:-1])
        normals /= np.maximum(np.linalg.norm(normals, axis=-1, keepdims=True), 1.0e-9)
        visible = np.sum((self.eye - world[:-1]) * normals, axis=-1) > 0
        light = np.array([-0.40, -0.32, 0.84])

        def shade(n):
            return np.clip((0.75 + 0.34 * (n @ light))[..., None] * rgb, 0, 255).astype(int)

        i, j = np.where(visible)
        k = (j + 1) % len(ring)
        points = np.stack([xy[i, j], xy[i, k], xy[i + 1, k], xy[i + 1, j]], axis=1)
        depths = (v[i, j, 2] + v[i, k, 2] + v[i + 1, k, 2] + v[i + 1, j, 2]) / 4
        self.faces.extend(
            zip(depths.tolist(), points.reshape(-1, 8).tolist(), shade(normals[i, j]).tolist())
        )
        for index, direction in ((0, -1), (-1, 1)):
            normal = direction * axes[2]
            if np.dot(normal, self.eye - world[index, 0]) > 0:
                self.faces.append(
                    (v[index, :, 2].mean(), xy[index].reshape(-1).tolist(), shade(normal).tolist())
                )

    def box(self, center, size, color, axes=np.eye(3), bevel=1):
        a, b, h = np.array(size) * [0.5, 0.5, 1]
        d = min(a * 0.8, b * 0.8, 2 * bevel)
        outline = [
            (-a + d, -b),
            (a - d, -b),
            (a, -b + d),
            (a, b - d),
            (a - d, b),
            (-a + d, b),
            (-a, b - d),
            (-a, -b + d),
        ]
        self.solid(center, outline, h, color, axes, min(bevel, h * 0.3))

    def cylinder(self, a, b, r, color):
        t = np.arange(32) * (2 * np.pi / 32)
        ring = r * np.stack([np.cos(t), np.sin(t)], axis=1)
        h = np.linalg.norm(b - a)
        if h > 0.01:
            self.solid((a + b) / 2, ring, h, color, _basis(b - a), min(2, h * 0.25))

    def jpeg(self):
        for _, pts, color in sorted(self.faces, key=lambda item: item[0], reverse=True):
            self.pen.polygon(pts, tuple(color))
        stream = io.BytesIO()
        self.im.resize(
            tuple(n // 2 for n in self.size), getattr(Image, "Resampling", Image).BILINEAR
        ).save(stream, format="JPEG", quality=90)
        return base64.b64encode(stream.getvalue()).decode("ascii")


def _arm(cam, sign, base, wrist):
    """Mock pedestal and links. The wrist position follows the supplied TCP."""
    shoulder = base + 103 * Z
    elbow = np.array([sign * 314, 40, max(267, wrist[2] + 40)])
    cam.box(base + 7 * Z, (112, 106, 14), DARK, bevel=4)
    for dx in (-44, 44):
        for dy in (-41, 41):
            bolt = base + dx * X + dy * Y + 13 * Z
            cam.cylinder(bolt, bolt + 4 * Z, 5, STEEL)
    for lower, upper, radius, color in [(14, 34, 45, STEEL), (34, 41, 44, TEAL), (41, 100, 40, WHITE)]:
        cam.cylinder(base + lower * Z, base + upper * Z, radius, color)
    for start, finish, radius in ((shoulder, elbow, 32), (elbow, wrist, 26)):
        axis = _unit(finish - start)
        if np.linalg.norm(finish - start) < 90:
            cam.cylinder(start, finish, radius - 4, DARK)
            continue
        cam.cylinder(start + 12 * axis, start + 38 * axis, radius - 4, DARK)
        cam.cylinder(start + 36 * axis, start + 44 * axis, radius, STEEL)
        cam.cylinder(start + 44 * axis, finish - 44 * axis, radius, WHITE)
        cam.cylinder(finish - 44 * axis, finish - 36 * axis, radius, TEAL)
        cam.cylinder(finish - 38 * axis, finish - 14 * axis, radius - 5, DARK)
    for p, r in ((shoulder, 44), (elbow, 40), (wrist, 30)):
        for start, end, rad, color in (
            (-0.85, 0.77, 1, WHITE),
            (0.77, 0.92, 0.84, DARK),
            (0.92, 0.96, 0.62, STEEL),
            (0.96, 1, 0.46, DARK),
            (1, 1.06, 0.23, TEAL),
        ):
            cam.cylinder(p - Y * r * start, p - Y * r * end, r * rad, color)


def _hand(cam, tcp, axes, opening, head):
    x, y, z = axes
    if head:
        cam.cylinder(tcp + 68 * z, tcp + 105 * z, 23, DARK)
        cam.cylinder(tcp + 81 * z, tcp + 93 * z, 25, WHITE)
        cam.box(tcp + 60 * z, (111, 43, 32), DARK, axes, 4)
        cam.box(tcp + 63 * z, (100, 45, 19), STEEL, axes, 2)
        cam.box(tcp + 63 * z - 24 * y, (31, 3, 5), TEAL, axes)
        cam.box(tcp + 43 * z, (116, 31, 10), RUBBER, axes)
    for sign in (-1, 1):
        tip = tcp + sign * (opening * 50 + 7) * x
        if not head:
            # The boom fills the top of each close-up.
            cam.box(tip + 64 * z, (18, 26, 45), DARK, axes, 1)
            cam.box(tip + 49 * z, (19, 27, 5), RUBBER, axes, 1)
        cam.box(tip + 35 * z, (24, 32, 16), STEEL, axes, 2)
        if not head:
            pin = tip + 35 * z - 16 * y
            cam.cylinder(pin, pin - 2 * y, 4.5, DARK)
            cam.cylinder(pin - 2 * y, pin - 3 * y, 2.5, WHITE)
        cam.box(tip + 8 * z, (13, 24, 47), DARK, axes, 1.5)
        cam.box(tip - 6 * sign * x, (3, 23, 30), RUBBER, axes)
        cam.box(tip + 15 * z, (14, 25, 5), TEAL, axes)


def render_views(arms: dict, cube: list[float]) -> dict[str, str]:
    """Return standard JPEG frames for the front and two wrist cameras."""
    target = np.array(cube, dtype=float)
    cameras = {
        "head": _Camera(1920, np.array([0, -963, 948]), _unit(np.array([0, 963, -858])), X, 2670)
    }
    poses, bases = {}, {}
    shadows = [(target, 30), (np.array([-125, 55, 21]), 26), (np.array([10, -78, 19]), 27)]
    for name, sign in (("left", -1), ("right", 1)):
        arm = arms[name]
        tcp, axes = np.array(arm["xyz"], dtype=float), _rotation(arm["quat"])
        poses[name] = tcp, axes, arm["opening"]
        x, y, z = axes
        eye = tcp - 80 * y + 120 * z
        cameras[name] = _Camera(960, eye, _unit(72 * y - 120 * z), x, 730)
        bases[name] = np.array([sign * 352, 94, 0])
        shadows.extend([(tcp + 45 * Z, 50), (bases[name], 75), ((bases[name] + tcp) / 2 + 80 * Z, 68)])
    result = {}
    for name, cam in cameras.items():
        head = name == "head"
        cam.table(shadows)
        cam.box(target, (40, 40, 40), (255, 151, 29), bevel=1.8)
        cam.cylinder(np.array([-125, 55, 0]), np.array([-125, 55, 42]), 23, (37, 153, 161))
        cam.box(np.array([10, -78, 19]), (38, 38, 38), (90, 118, 160), bevel=2)
        for side, pose in poses.items():
            if head:
                _arm(cam, -1 if side == "left" else 1, bases[side], pose[0] + 100 * pose[1][2])
            if head or side == name:
                _hand(cam, *pose, head)
        result[name] = cam.jpeg()
    return result
