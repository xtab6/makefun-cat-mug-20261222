#!/usr/bin/env python3
"""One square picture: a house cat sitting calmly beside a freshly
knocked-over coffee mug, wearing its most convincing innocent face.

Pure standard library. Draws the scene with a small scanline rasterizer
at 2x supersampling, box-downscales to exactly 1024x1024 and writes a
deterministic PNG to /output/entry.png. No network, no randomness.
"""
import math
import os
import struct
import zlib

W = 1024
SS = 2
S = W * SS


def clamp(v):
    return 0 if v < 0 else 255 if v > 255 else int(v)


def mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


class Canvas:
    def __init__(self, size):
        self.n = size
        self.px = bytearray(size * size * 3)
        self._tables = {}

    def blend(self, x, y, color, alpha=1.0):
        if 0 <= x < self.n and 0 <= y < self.n:
            i = (y * self.n + x) * 3
            if alpha >= 1.0:
                self.px[i] = clamp(color[0])
                self.px[i + 1] = clamp(color[1])
                self.px[i + 2] = clamp(color[2])
            else:
                a = alpha
                b = 1.0 - a
                self.px[i] = clamp(color[0] * a + self.px[i] * b)
                self.px[i + 1] = clamp(color[1] * a + self.px[i + 1] * b)
                self.px[i + 2] = clamp(color[2] * a + self.px[i + 2] * b)

    def hline(self, x0, x1, y, color, alpha=1.0):
        if y < 0 or y >= self.n:
            return
        x0 = max(0, int(x0))
        x1 = min(self.n - 1, int(x1))
        if x1 < x0:
            return
        r, g, b = clamp(color[0]), clamp(color[1]), clamp(color[2])
        base = y * self.n * 3
        start = base + x0 * 3
        end = base + (x1 + 1) * 3
        if alpha >= 1.0:
            self.px[start:end] = bytes((r, g, b)) * (x1 - x0 + 1)
        else:
            # constant-colour alpha blend at C speed via cached tables
            key = (r, g, b, round(alpha, 4))
            tables = self._tables.get(key)
            if tables is None:
                keep = 1.0 - alpha
                tables = tuple(
                    bytes(clamp(val * alpha + i * keep) for i in range(256))
                    for val in (r, g, b))
                self._tables[key] = tables
            seg = self.px[start:end]
            for ch in range(3):
                seg[ch::3] = seg[ch::3].translate(tables[ch])
            self.px[start:end] = seg

    def vgrad(self, y0, y1, top, bottom):
        for y in range(int(y0), int(y1)):
            t = (y - y0) / max(1.0, (y1 - y0))
            self.hline(0, self.n - 1, y, mix(top, bottom, t))

    def ellipse(self, cx, cy, rx, ry, color, alpha=1.0, rot=0.0):
        cx, cy, rx, ry = cx * SS, cy * SS, rx * SS, ry * SS
        if rot == 0.0:
            y_lo = max(0, int(cy - ry))
            y_hi = min(self.n - 1, int(cy + ry))
            for y in range(y_lo, y_hi + 1):
                dy = (y - cy) / ry
                dx = rx * math.sqrt(max(0.0, 1.0 - dy * dy))
                self.hline(cx - dx, cx + dx, y, color, alpha)
            return
        cr, sr = math.cos(rot), math.sin(rot)
        ext = math.hypot(rx, ry)
        y_lo = max(0, int(cy - ext))
        y_hi = min(self.n - 1, int(cy + ext))
        for y in range(y_lo, y_hi + 1):
            dy = y - cy
            # solve for x span of rotated ellipse on this scanline
            # ((x cr + dy sr)/rx)^2 + ((-x sr + dy cr)/ry)^2 = 1
            A = (cr / rx) ** 2 + (sr / ry) ** 2
            B = 2.0 * dy * (cr * sr / rx ** 2 - sr * cr / ry ** 2)
            C = (dy * sr / rx) ** 2 + (dy * cr / ry) ** 2 - 1.0
            disc = B * B - 4 * A * C
            if disc < 0:
                continue
            sq = math.sqrt(disc)
            x0 = cx + (-B - sq) / (2 * A)
            x1 = cx + (-B + sq) / (2 * A)
            self.hline(x0, x1, y, color, alpha)

    def circle(self, cx, cy, r, color, alpha=1.0):
        cx, cy, r = cx * SS, cy * SS, r * SS
        y_lo = max(0, int(cy - r))
        y_hi = min(self.n - 1, int(cy + r))
        r2 = r * r
        for y in range(y_lo, y_hi + 1):
            dy = y - cy
            dx = math.sqrt(max(0.0, r2 - dy * dy))
            self.hline(cx - dx, cx + dx, y, color, alpha)

    def poly(self, pts, color, alpha=1.0):
        pts = [(x * SS, y * SS) for x, y in pts]
        ys = [p[1] for p in pts]
        y_lo = max(0, int(min(ys)))
        y_hi = min(self.n - 1, int(max(ys)))
        m = len(pts)
        for y in range(y_lo, y_hi + 1):
            nodes = []
            for i in range(m):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % m]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    nodes.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            nodes.sort()
            for i in range(0, len(nodes) - 1, 2):
                self.hline(nodes[i], nodes[i + 1], y, color, alpha)

    def rect(self, x0, y0, x1, y1, color, alpha=1.0):
        self.poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], color, alpha)

    def stamp(self, cx, cy, r, color, alpha=1.0):
        self.circle(cx, cy, r, color, alpha)

    def line(self, x0, y0, x1, y1, width, color, alpha=1.0):
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(2, int(dist / max(1.0, width * 0.35)))
        for i in range(steps + 1):
            t = i / steps
            self.stamp(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t,
                       width / 2.0, color, alpha)

    def bezier(self, p0, p1, p2, p3, width, color, alpha=1.0, taper=0.0):
        approx = (math.hypot(p1[0] - p0[0], p1[1] - p0[1]) +
                  math.hypot(p2[0] - p1[0], p2[1] - p1[1]) +
                  math.hypot(p3[0] - p2[0], p3[1] - p2[1]))
        steps = max(8, int(approx / max(1.0, width * 0.3)))
        for i in range(steps + 1):
            t = i / steps
            u = 1 - t
            x = (u ** 3 * p0[0] + 3 * u * u * t * p1[0] +
                 3 * u * t * t * p2[0] + t ** 3 * p3[0])
            y = (u ** 3 * p0[1] + 3 * u * u * t * p1[1] +
                 3 * u * t * t * p2[1] + t ** 3 * p3[1])
            w = width * (1.0 - taper * t)
            self.stamp(x, y, max(0.6, w / 2.0), color, alpha)

    def arc(self, cx, cy, rx, ry, a0, a1, width, color, alpha=1.0):
        steps = max(10, int(abs(a1 - a0) * max(rx, ry) / max(1.0, width * 0.3)))
        prev = None
        for i in range(steps + 1):
            a = a0 + (a1 - a0) * i / steps
            p = (cx + rx * math.cos(a), cy + ry * math.sin(a))
            if prev is not None:
                self.line(prev[0], prev[1], p[0], p[1], width, color, alpha)
            prev = p


# palette
WALL_T = (250, 231, 199)
WALL_B = (238, 205, 164)
TABLE_T = (176, 116, 72)
TABLE_B = (128, 76, 44)
WOOD_LINE = (105, 60, 34)
FUR = (244, 150, 62)
FUR_D = (214, 108, 38)
FUR_DD = (178, 82, 28)
CREAM = (255, 238, 214)
PINK = (244, 150, 150)
INK = (58, 36, 28)
COFFEE = (74, 42, 24)
COFFEE_L = (122, 76, 42)
MUG = (38, 132, 140)
MUG_D = (24, 96, 104)
MUG_L = (86, 178, 182)
SHADOW = (90, 52, 30)


def draw():
    c = Canvas(S)

    # ---- room: warm wall, soft window light, framed picture, baseboard
    c.vgrad(0, 712 * SS, WALL_T, WALL_B)
    for i in range(9):  # diagonal light shaft from upper left
        t = i / 9.0
        c.poly([(-60 + i * 46, 0), (330 + i * 46, 0),
                (700 + i * 36, 712), (180 + i * 36, 712)],
               (255, 248, 220), alpha=0.030 + 0.045 * (1 - t))
    # picture frame (a very serious portrait of a fish)
    c.rect(742, 92, 952, 300, (122, 78, 46))
    c.rect(758, 108, 936, 284, (214, 230, 222))
    c.ellipse(838, 198, 62, 30, (240, 166, 84))
    c.poly([(892, 198), (928, 168), (928, 228)], (226, 138, 62))
    c.circle(812, 190, 7, INK)
    c.arc(796, 206, 16, 10, 0.3, 2.6, 4, INK)
    # hanging plant, top left
    c.line(120, 0, 120, 66, 5, (120, 84, 52))
    c.poly([(78, 66), (162, 66), (146, 128), (94, 128)], (186, 92, 64))
    for dx, dy, r in [(-34, -6, 30), (0, -22, 36), (36, -4, 30),
                      (-18, 14, 26), (20, 16, 26)]:
        c.circle(120 + dx, 66 + dy, r, (92, 146, 88))
        c.circle(112 + dx, 58 + dy, r * 0.55, (118, 172, 104))
    c.rect(0, 684, 1024, 712, (214, 176, 132))
    c.rect(0, 684, 1024, 692, (196, 154, 108))

    # ---- tabletop
    for y in range(712, 1024):
        t = (y - 712) / 312.0
        c.hline(0, S - 1, y * SS, mix(TABLE_T, TABLE_B, t))
        c.hline(0, S - 1, y * SS + 1, mix(TABLE_T, TABLE_B, t))
    for i, y in enumerate((770, 842, 922)):  # plank seams + grain
        c.line(0, y, 1024, y - 6, 4, WOOD_LINE, alpha=0.55)
    for x0, y0, x1, y1 in [(60, 742, 420, 736), (560, 748, 980, 740),
                           (40, 806, 360, 800), (640, 812, 1010, 804),
                           (90, 884, 480, 876), (700, 892, 1000, 884),
                           (30, 962, 520, 952), (620, 968, 1010, 958)]:
        c.line(x0, y0, x1, y1, 3, WOOD_LINE, alpha=0.28)

    # soft contact shadows
    c.ellipse(392, 902, 272, 52, SHADOW, alpha=0.34)
    c.ellipse(760, 866, 210, 44, SHADOW, alpha=0.30)

    # ---- coffee puddle (under mug, spreading toward viewer)
    puddle = []
    for i in range(56):
        a = i / 56.0 * 2 * math.pi
        wob = 1.0 + 0.13 * math.sin(a * 3 + 0.7) + 0.07 * math.sin(a * 5)
        puddle.append((788 + 172 * wob * math.cos(a),
                       874 + 82 * wob * math.sin(a)))
    c.poly(puddle, COFFEE)
    c.ellipse(788, 872, 150, 66, mix(COFFEE, COFFEE_L, 0.35))
    c.ellipse(742, 848, 70, 20, COFFEE_L, alpha=0.38, rot=-0.08)
    c.ellipse(716, 842, 32, 8, (190, 138, 88), alpha=0.55, rot=-0.08)
    c.ellipse(848, 902, 54, 14, COFFEE_L, alpha=0.4, rot=0.06)
    for x, y, r in [(596, 884, 15), (572, 918, 10), (958, 806, 12),
                    (978, 852, 8), (660, 972, 11), (884, 964, 9),
                    (612, 812, 8), (946, 918, 13)]:
        c.ellipse(x, y, r, r * 0.62, COFFEE)
    # wet paw-print trail from the puddle straight to the cat (oops)
    for x, y, s, rot in [(662, 926, 1.18, -0.5), (608, 958, 1.05, -0.4)]:
        c.ellipse(x, y, 17 * s, 13 * s, COFFEE, alpha=0.88, rot=rot)
        for dx, dy in [(-17, -14), (-6, -20), (7, -20), (18, -13)]:
            c.ellipse(x + dx * s, y + dy * s, 6.5 * s, 8.5 * s,
                      COFFEE, alpha=0.88, rot=rot)

    # ---- cat tail, curled around the front, tip still near the mug
    c.bezier((196, 856), (150, 950), (330, 986), (512, 948),
             62, FUR_D)
    c.bezier((196, 850), (156, 936), (330, 968), (506, 934),
             46, FUR)
    for t in (0.18, 0.38, 0.58, 0.78):
        x = 210 + 300 * t
        y = 930 - 44 * math.sin(t * math.pi) + 26 * t
        c.line(x, y - 24, x + 12, y + 22, 13, FUR_DD, alpha=0.75)
    c.ellipse(508, 946, 36, 23, FUR, rot=-0.3)
    c.line(492, 928, 504, 962, 11, FUR_DD, alpha=0.8)

    # ---- cat body: seated, haunches wide, chest up, very composed
    c.ellipse(392, 726, 208, 196, FUR)                    # torso mass
    c.ellipse(252, 812, 104, 118, FUR, rot=0.35)          # left haunch
    c.ellipse(532, 812, 104, 118, FUR, rot=-0.35)         # right haunch
    c.ellipse(392, 748, 150, 168, mix(FUR, CREAM, 0.28))  # lit chest
    c.ellipse(392, 800, 104, 122, CREAM)                  # belly bib
    # side shading
    c.ellipse(238, 730, 58, 150, FUR_D, alpha=0.55, rot=0.18)
    c.ellipse(546, 730, 58, 150, FUR_D, alpha=0.55, rot=-0.18)
    # tabby stripes on flanks
    for side in (-1, 1):
        for i in range(4):
            y = 660 + i * 56
            x = 392 + side * (168 - i * 10)
            c.bezier((x, y), (x - side * 34, y + 16),
                     (x - side * 40, y + 40), (x - side * 22, y + 62),
                     15, FUR_DD, alpha=0.8, taper=0.5)
    # front legs, planted neatly together (never touched anything)
    for dx in (-52, 52):
        c.poly([(392 + dx - 34, 736), (392 + dx + 34, 736),
                (392 + dx + 40, 896), (392 + dx - 40, 896)], FUR)
        c.ellipse(392 + dx, 760, 34, 40, FUR)
        c.ellipse(392 + dx, 902, 48, 26, FUR)             # paw
        c.ellipse(392 + dx, 894, 42, 18, mix(FUR, CREAM, 0.35))
        for tx in (-18, 0, 18):                           # toe lines
            c.line(392 + dx + tx, 890, 392 + dx + tx, 908, 4,
                   FUR_DD, alpha=0.8)
        for i in range(3):                                # leg stripes
            y = 776 + i * 40
            c.line(392 + dx - 26, y, 392 + dx + 26, y + 8, 9,
                   FUR_DD, alpha=0.5)
    # one paw is, tragically, coffee-stained
    c.ellipse(462, 906, 26, 14, COFFEE, alpha=0.85, rot=0.3)
    c.ellipse(446, 896, 12, 8, COFFEE_L, alpha=0.9)

    # ---- head: big, round, devastatingly innocent
    # ears first
    for side in (-1, 1):
        bx = 392 + side * 128
        c.poly([(bx - side * 6, 392), (bx + side * 66, 238),
                (bx + side * 118, 372)], FUR)
        c.poly([(bx + side * 16, 378), (bx + side * 62, 282),
                (bx + side * 92, 366)], PINK)
        c.poly([(bx + side * 30, 366), (bx + side * 60, 308),
                (bx + side * 78, 360)], (250, 190, 190))
    c.ellipse(392, 470, 196, 168, FUR)                    # skull
    c.ellipse(392, 438, 176, 140, mix(FUR, CREAM, 0.16))  # forehead light
    c.ellipse(262, 540, 76, 66, FUR)                      # cheeks
    c.ellipse(522, 540, 76, 66, FUR)
    # forehead tabby 'M' stripes
    for dx, tilt in [(-78, -0.5), (-40, -0.25), (0, 0.0), (40, 0.25),
                     (78, 0.5)]:
        c.bezier((392 + dx, 330), (392 + dx + tilt * 30, 372),
                 (392 + dx + tilt * 36, 404), (392 + dx + tilt * 30, 436),
                 16, FUR_DD, alpha=0.85, taper=0.55)
    for side in (-1, 1):                                  # cheek stripes
        for i in range(3):
            y = 500 + i * 38
            c.bezier((392 + side * 186, y), (392 + side * 148, y + 8),
                     (392 + side * 128, y + 16), (392 + side * 108, y + 26),
                     12, FUR_DD, alpha=0.7, taper=0.5)
    # muzzle
    c.ellipse(348, 574, 62, 46, CREAM)
    c.ellipse(436, 574, 62, 46, CREAM)
    c.ellipse(392, 612, 44, 30, CREAM)
    # nose + tiny flat mouth (the picture of innocence)
    c.poly([(374, 552), (410, 552), (392, 574)], (226, 110, 118))
    c.line(392, 574, 392, 588, 5, INK)
    c.arc(376, 588, 17, 12, 0.15 * math.pi, 0.95 * math.pi, 5, INK)
    c.arc(408, 588, 17, 12, 0.05 * math.pi, 0.85 * math.pi, 5, INK)
    # whiskers
    for side in (-1, 1):
        for i, dy in enumerate((-16, 2, 20)):
            c.bezier((392 + side * 66, 566 + dy),
                     (392 + side * 150, 556 + dy * 1.7),
                     (392 + side * 218, 552 + dy * 2.2),
                     (392 + side * 268, 546 + dy * 2.6),
                     4.5, (255, 252, 244), alpha=0.95, taper=0.6)
    # wide innocent eyes, gazing up and AWAY from the mug (left)
    for side in (-1, 1):
        ex = 392 + side * 84
        c.ellipse(ex, 472, 47, 54, (255, 255, 252))       # sclera
        c.ellipse(ex - 13, 452, 30, 36, (84, 158, 92))   # iris up-left
        c.ellipse(ex - 15, 450, 15, 24, (24, 34, 26))     # pupil
        c.circle(ex - 24, 438, 10, (255, 255, 255))       # catchlight
        c.circle(ex - 4, 466, 5, (255, 255, 255), alpha=0.9)
        c.arc(ex, 468, 49, 56, math.pi * 1.04, math.pi * 1.96, 7, INK)
    # blush of pure virtue
    c.ellipse(268, 566, 34, 18, PINK, alpha=0.45, rot=0.25)
    c.ellipse(516, 566, 34, 18, PINK, alpha=0.45, rot=-0.25)

    # ---- the mug, on its side, still rocking (motion arcs)
    for r in (112, 140):
        c.arc(786, 762, r, r * 0.82, math.pi * 1.22, math.pi * 1.56,
              6, (170, 128, 88), alpha=0.5)
    # handle, up in the air
    c.arc(716, 688, 52, 62, math.pi * 0.72, math.pi * 2.02, 30, MUG_D)
    c.arc(716, 688, 52, 62, math.pi * 0.78, math.pi * 1.96, 17, MUG)
    # body: tapered cylinder lying down, mouth to the lower right
    c.poly([(688, 660), (846, 720), (872, 846), (700, 820)], MUG)
    c.poly([(688, 660), (760, 688), (778, 836), (700, 820)], MUG_L,
           alpha=0.75)
    c.poly([(812, 706), (846, 720), (872, 846), (830, 840)], MUG_D,
           alpha=0.8)
    c.ellipse(694, 740, 30, 82, MUG_D, rot=0.16)          # base
    c.ellipse(690, 740, 20, 66, MUG, rot=0.16)
    # mouth rim + dark coffee inside, pouring out
    c.ellipse(858, 784, 42, 72, (240, 248, 246), rot=0.22)
    c.ellipse(860, 784, 33, 60, COFFEE, rot=0.22)
    c.ellipse(852, 762, 18, 34, COFFEE_L, alpha=0.9, rot=0.22)
    # stream from mouth into the puddle, with a little splash crown
    c.bezier((866, 832), (888, 862), (884, 884), (864, 902),
             20, COFFEE, taper=0.2)
    c.bezier((858, 830), (876, 858), (872, 880), (856, 898),
             8, COFFEE_L, taper=0.2)
    for x, y, r in [(900, 852, 8), (912, 884, 6), (838, 910, 7),
                    (846, 884, 5), (884, 916, 5)]:
        c.circle(x, y, r, COFFEE)
    # paw-print logo on the mug (the irony is not lost on anyone)
    c.ellipse(772, 764, 24, 19, (255, 246, 226), rot=0.25)
    for dx, dy in [(-26, -22), (-9, -30), (10, -30), (27, -20)]:
        c.ellipse(772 + dx, 764 + dy, 9, 12, (255, 246, 226), rot=0.25)
    # one soft steam curl rising off the fresh spill, clear of the mug
    pts = []
    for i in range(25):
        t = i / 24.0
        pts.append((654 + 13 * math.sin(t * 5.2), 838 - t * 128))
    for i in range(len(pts) - 1):
        c.line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1],
               13 - 7 * (i / len(pts)), (255, 252, 246), alpha=0.30)

    return c


def downscale(c):
    # box downscale 2x, with a gentle vignette folded in
    out = bytearray(W * W * 3)
    src = c.px
    n = c.n
    edge = []
    for i in range(W):
        d = abs(i - W / 2) / (W / 2)
        edge.append(d * d)
    for y in range(W):
        r0 = (2 * y) * n * 3
        r1 = (2 * y + 1) * n * 3
        base = y * W * 3
        ey = edge[y]
        for x in range(W):
            i0 = r0 + 6 * x
            i1 = r1 + 6 * x
            o = base + 3 * x
            f = 1.0 - 0.16 * max(0.0, (edge[x] + ey) / 2 - 0.35)
            out[o] = int(((src[i0] + src[i0 + 3] + src[i1] +
                           src[i1 + 3] + 2) >> 2) * f)
            out[o + 1] = int(((src[i0 + 1] + src[i0 + 4] + src[i1 + 1] +
                               src[i1 + 4] + 2) >> 2) * f)
            out[o + 2] = int(((src[i0 + 2] + src[i0 + 5] + src[i1 + 2] +
                               src[i1 + 5] + 2) >> 2) * f)
    return bytes(out)


def png_bytes(rgb):
    raw = bytearray()
    stride = W * 3
    for y in range(W):
        raw.append(0)
        raw += rgb[y * stride:(y + 1) * stride]

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data +
                struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", W, W, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 9)) +
            chunk(b"IEND", b""))


def main():
    out_dir = "/output" if os.path.isdir("/output") else "output"
    os.makedirs(out_dir, exist_ok=True)
    for name in os.listdir(out_dir):  # clean contents, never the folder
        path = os.path.join(out_dir, name)
        if os.path.isfile(path):
            os.remove(path)
    data = png_bytes(downscale(draw()))
    with open(os.path.join(out_dir, "entry.png"), "wb") as fh:
        fh.write(data)


if __name__ == "__main__":
    main()
