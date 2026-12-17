"""A photo -> 120,000 dots for the PicPak's 4-color e-paper panel, in 64 shades instead of 4.

The panel has black, white, yellow and red ink. After a normal refresh, short extra pulses move a dot
part of the way toward black or toward white, in 15 steps. That gives 64 shades, in four ladders of 16:

     0-15  grey      white ink pushed toward black
    16-31  red       red ink pushed toward white (orange)
    32-47  yellow    yellow ink pushed toward black (olive, brown)
    48-63  dark red  red ink pushed toward black

frames/A.npz and B.npz describe the two kinds of PicPak, read off with a flatbed scanner: what each
shade looks like (`lab`, CIELAB in hundredths) and how much a dot shifts beside each other shade
(`pair`, in 1/100,000 of the light).

    encode(load("photo.jpg"), "A") -> (300, 400) shade numbers

The steps: `tone` fits the photo to the panel's range, `offered` picks the few shades each dot may
take, `aim` drops tints that would only show as specks, and search.c places the dots."""
import ctypes
import io
import os
import subprocess

import numpy as np
from PIL import Image, ImageCms, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()                                      # iPhone photos

HERE = os.path.dirname(os.path.abspath(__file__))
H, W = 300, 400

GREY, RED, YELLOW, DARK_RED = (np.arange(16) + 16 * i for i in range(4))
REDS = np.concatenate([RED[::-1], DARK_RED[1:]])            # orange to almost black (dark red 0 is plain red)

# Measured on the panel, CIELAB
BLACK_INK, WHITE_INK = (8.60, 3.15, -1.44), (63.94, -1.84, 2.60)
SHADOW_END = 15.896257188386045                             # L*: below this, shadows bend toward the black ink

# The glass over the ink
SURFACE = 0.96                                              # share of the light that gets through it
SCATTER = 0.7069563733690034                                # share of the light thrown back inside
GLASS_BLUR = 4.468169500853004                              # how far that light travels, in dots

# The eye. The pattern is made for about 17 cm, closer than anyone looks.
DOTS_PER_DEGREE = 14
LIGHTNESS_WEIGHT = 131.6 * 11 ** 0.3188 / 100               # lightness errors against color errors

RGB_TO_XYZ = np.array([[.4124, .3576, .1805], [.2126, .7152, .0722], [.0193, .1192, .9505]])
XYZ_TO_RGB = np.array([[3.2404542, -1.5371385, -0.4985314],
                       [-0.9692660, 1.8760108, 0.0415560],
                       [0.0556434, -0.2040259, 1.0572252]])
D65 = np.array([0.95047, 1.0, 1.08883])


# ---- color
# Three forms of the same thing: `lab` is CIELAB, `n` is XYZ divided by the white's (1 = all light
# reflected), `light` is linear sRGB.

def lab_from_n(n):
    f = np.where(n > 216 / 24389, np.cbrt(np.maximum(n, 1e-9)), (24389 / 27 * n + 16) / 116)
    x, y, z = f[..., 0], f[..., 1], f[..., 2]
    return np.stack([116 * y - 16, 500 * (x - y), 200 * (y - z)], -1)


def n_from_lab(lab):
    lab = np.asarray(lab, float)
    y = (lab[..., 0] + 16) / 116
    f = np.stack([y + lab[..., 1] / 500, y, y - lab[..., 2] / 200], -1)
    return np.where(f > 6 / 29, f ** 3, 3 * (6 / 29) ** 2 * (f - 4 / 29))


def light_from_n(n):
    return (n * D65) @ XYZ_TO_RGB.T


def without_glass(n):
    """What the ink itself reflects, from what is seen through the glass."""
    return n / (SURFACE * (1 - SCATTER) + SCATTER * n)


def through_glass(n):
    """The way back: what an even area of this ink shows."""
    return SURFACE * (1 - SCATTER) * n / (1 - SCATTER * n)


# ---- the photo

def load(path):
    """Any picture file -> (300, 400, 3) linear sRGB, cropped to 4:3 around its center."""
    image = Image.open(path)
    profile = image.info.get("icc_profile")
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "PA", "P"):             # see-through parts become white
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image).convert("RGB")
    if profile and image.mode == "RGB":
        image = ImageCms.profileToProfile(image, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                                          ImageCms.createProfile("sRGB"))
    c = np.asarray(image.convert("RGB"), np.float32) / 255
    light = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)

    h, w = light.shape[:2]
    crop_w, crop_h = min(w, round(h * W / H)), min(h, round(w * H / W))
    light = light[(h - crop_h) // 2:(h + crop_h) // 2, (w - crop_w) // 2:(w + crop_w) // 2]
    channels = [Image.fromarray(np.ascontiguousarray(light[..., i])) for i in range(3)]
    return np.stack([np.asarray(c.resize((W, H), Image.LANCZOS)) for c in channels], -1)


def tone(light):
    """The photo's black..white fitted onto the panel's, which reflects only 1 to 33 % of the light."""
    black, white = light_from_n(n_from_lab([BLACK_INK, WHITE_INK]))
    luma = np.array([.299, .587, .114])
    lift = (black @ luma) / (white @ luma)
    out = white * (lift + (1 - lift) * light.astype(float))

    def lightness(y):
        return lab_from_n(np.asarray(y)[..., None].repeat(3, -1))[..., 0]

    L = lightness(np.maximum(out @ RGB_TO_XYZ[1], 0))
    darkest = lightness(lift * white @ RGB_TO_XYZ[1])
    fade = np.clip(1 - (L - darkest) / (SHADOW_END - darkest), 0, 1) ** 2      # the deepest shadows end on the black ink
    return (out + (black - lift * white) * fade[..., None]).astype(np.float32)


# ---- blurs: the glass and the eye

def blur(a, sigma):
    """Gaussian blur of an (h, w, channels) picture. It wraps around at the edges, hence `widen`."""
    h, w = a.shape[:2]
    fx, fy = np.fft.rfftfreq(w)[None], np.fft.fftfreq(h)[:, None]
    response = np.exp(-2 * (np.pi * sigma) ** 2 * (fx ** 2 + fy ** 2))
    return np.fft.irfft2(np.fft.rfft2(a, axes=(0, 1)) * response[..., None], (h, w), axes=(0, 1))


def widen(a):
    return np.pad(a, ((24, 26), (24, 24), (0, 0)), mode="edge")


def unwiden(a):
    return a[24:24 + H, 24:24 + W]


def eye(response, most):
    """One eye channel's blur, correlated with itself: a (2R+1, 2R+1) table, and R.

    response: cycles per degree -> 0..1. most: where to cut the blur off at the latest, in dots."""
    cycles = np.hypot(*np.meshgrid(np.fft.fftfreq(256), np.fft.fftfreq(256))) * DOTS_PER_DEGREE
    spot = np.fft.fftshift(np.real(np.fft.ifft2(response(cycles))))
    faint = np.argmax(spot[128, 128:] / spot[128, 128] < 0.001)
    R = int(min(most, max(2, faint)))
    r = np.hypot(*np.mgrid[-128:128, -128:128])
    spot = np.where(r < R, spot * np.cos(0.5 * np.pi * r / R) ** 2, 0)
    spot /= spot.sum()
    table = np.fft.fftshift(np.real(np.fft.ifft2(np.abs(np.fft.fft2(np.fft.ifftshift(spot))) ** 2)))
    R *= 2
    return np.ascontiguousarray(table[128 - R:129 + R, 128 - R:129 + R]), R


# Lightness: Nasanen 1984, at 11 cd/m2. Color: after Mullen 1985 (0.419), but sharper, because at
# 0.419 the colored dots clump into mazes.
EYE_LIGHTNESS = eye(lambda f: np.exp(-f / (0.525 * np.log(11) + 3.91)), 13)
EYE_COLOR = eye(lambda f: np.exp(-0.27 * f), 32)


# ---- which shades, and which color to aim for

def offered(lab, L, ab):
    """The shades each dot may take, as bits: from each ladder the two around the dot's lightness and
    the next darker one. Each dot looks them up at a slightly different lightness (+-1.5), so that the
    list never changes along a visible line."""
    y, x = np.mgrid[0:H, 0:W]
    scatter = (52.9829189 * ((0.06711056 * x + 0.00583715 * y) % 1)) % 1
    L = L + 1.5 * (2 * scatter - 1)
    bits = np.zeros((H, W), np.uint64)
    for shades in (GREY, YELLOW, REDS):
        if lab[shades[0], 0] < lab[shades[-1], 0]:
            shades = shades[::-1]                           # light to dark
        best, pick = np.full((H, W), np.inf), np.zeros((H, W), int)
        for i in range(len(shades) - 1):                    # the step of the ladder nearest to the dot's color
            a, b = lab[shades[i]], lab[shades[i + 1]]
            outside = np.maximum(np.maximum(min(a[0], b[0]) - L, L - max(a[0], b[0])), 0)
            height = b[0] - a[0] if abs(b[0] - a[0]) > 1e-6 else 1e-6
            t = np.clip((L - a[0]) / height, 0, 1)[..., None]
            distance = outside * 1e3 + np.linalg.norm(ab - (a[1:] + t * (b[1:] - a[1:])), axis=-1)
            pick = np.where(distance < best, i, pick)
            best = np.minimum(distance, best)
        for step in range(3):
            shade = shades[np.minimum(pick + step, len(shades) - 1)]
            bits |= np.uint64(1) << shade.astype(np.uint64)
    return bits


def ladder_color(lab, shades, L):
    """The color (a*, b*) that a ladder has at each dot's lightness."""
    t = lab[shades]
    t = t[np.lexsort(t.T[::-1])]
    return np.stack([np.interp(L, t[:, 0], t[:, c]) for c in (1, 2)], -1)


def aim(lab, L, ab):
    """The color to aim for (a*, b*): the photo's, minus what would only show as specks or as the wrong hue."""
    def dot(p, q):
        return (p * q).sum(-1)

    def cross(p, q):
        return p[..., 0] * q[..., 1] - p[..., 1] * q[..., 0]

    # The color as grey + wy x yellow + wr x red, neither below 0
    grey = ladder_color(lab, GREY, L)
    yellow, red = ladder_color(lab, YELLOW, L) - grey, ladder_color(lab, REDS, L) - grey
    tint = ab - grey
    det = cross(yellow, red)
    det = np.where(np.abs(det) < 1e-6, 1e-6, det)
    wy, wr = cross(tint, red) / det, cross(yellow, tint) / det
    no_yellow, no_red = wy < 0, wr < 0
    only_yellow = np.maximum(dot(tint, yellow) / dot(yellow, yellow), 0)
    only_red = np.maximum(dot(tint, red) / dot(red, red), 0)
    wy, wr = (np.where(no_yellow, 0, np.where(no_red, only_yellow, wy)),
              np.where(no_red, 0, np.where(no_yellow, only_red, wr)))

    # A tint that needs under 20 % colored dots fades out (gone at 8 %): so few dots read as specks
    # on grey, not as a tint.
    k = np.exp(-0.5 * (np.arange(-6, 7) / 2.0) ** 2)
    k /= k.sum()
    share = np.pad(wy + wr, 6, mode="edge")
    for axis in (1, 0):
        share = np.apply_along_axis(lambda v: np.convolve(v, k, "valid"), axis, share)
    keep = np.clip((share - 0.08) / 0.12, 0, 1)
    ab = ab - (1 - keep)[..., None] * (wy[..., None] * yellow + wr[..., None] * red)

    # Red dots are there for redness only. In the darks they are also the yellowest shades, and
    # brown skin came out red. So: no yellower than yellow and red give at this redness.
    yellow, red = yellow + grey, red + grey
    w = np.clip((ab[..., 0] - yellow[..., 0]) / np.maximum(red[..., 0] - yellow[..., 0], 1e-3), 0, 1)
    most = (1 - w) * yellow[..., 1] + w * red[..., 1]
    return np.stack([ab[..., 0], np.minimum(ab[..., 1], most)], -1)


# ---- the search

def library():
    """search.c, compiled the first time it is needed."""
    source, built = os.path.join(HERE, "search.c"), os.path.join(HERE, "search.so")
    if not os.path.exists(built) or os.path.getmtime(built) < os.path.getmtime(source):
        try:
            subprocess.run(["cc", "-O3", "-shared", "-fPIC", "-o", built, source], check=True)
        except FileNotFoundError:
            raise SystemExit("This needs a C compiler (cc). On a Mac: xcode-select --install")
    def array(kind):
        return np.ctypeslib.ndpointer(kind, flags="C")
    doubles, integer = array(np.float64), ctypes.c_int
    f = ctypes.CDLL(built).search
    f.argtypes = [doubles, doubles, integer,                # shade, pair, how many shades
                  array(np.uint8), array(np.int32),         # the pattern, the visiting order
                  integer, integer,                         # height, width
                  doubles, integer, doubles, integer,       # the eye: lightness, color
                  integer, array(np.uint64),                # rounds, the shades each dot may take
                  doubles, doubles]                         # what light does to the error, the goal
    return f


def frame(kind):
    z = np.load(os.path.join(HERE, "frames", kind + ".npz"))
    return z["lab"] / 100, z["pair"] / 1e5


def lab_slope(light):
    """For each dot, how a small change of its light changes lightness and color: (dots, 3, 3)."""
    x = light @ RGB_TO_XYZ.T / D65
    d = np.where(x > 0.008856, np.maximum(x, 1e-12) ** (-2 / 3) / 3, 7.787) / D65
    J = np.zeros((len(light), 3, 3))
    J[:, 0, 1] = 116 * LIGHTNESS_WEIGHT * d[:, 1]
    J[:, 1, 0], J[:, 1, 1] = 500 * d[:, 0], -500 * d[:, 1]
    J[:, 2, 1], J[:, 2, 2] = 200 * d[:, 1], -200 * d[:, 2]
    return J @ RGB_TO_XYZ


def glass_gain(reflected):
    """What each dot shows through the glass, per unit of light it reflects: light bounces between
    ink and surface, and spreads."""
    R = widen(reflected)
    bounce = total = R
    for _ in range(3):
        last, bounce = bounce, R * SCATTER * blur(bounce, GLASS_BLUR)
        total = total + bounce
    q = np.clip(bounce / np.maximum(last, 1e-12), 0, 0.95)  # the bounces after the third, summed as a series
    return SURFACE * (1 - SCATTER) * unwiden((total + bounce * q / (1 - q)) / R)


def encode(light, kind):
    """(300, 400, 3) linear sRGB -> (300, 400) shade numbers for a kind "A" or "B" frame."""
    search = library()
    lab, pair = frame(kind)
    shade = without_glass(n_from_lab(lab))
    target = lab_from_n((tone(light) @ np.linalg.inv(XYZ_TO_RGB).T) / D65)
    L, ab = target[..., 0], target[..., 1:]
    bits = offered(lab, L, ab)
    wanted = np.concatenate([L[..., None], aim(lab, L, ab)], -1)
    order = np.random.default_rng(20260809).permutation(H * W).astype(np.int32)
    noise = np.random.default_rng(1).normal(0, 4, (H, W, 1)) * [1, 0, 0]

    def reflected(s):
        """What every dot reflects, the shift from its 4 neighbors included."""
        q = np.pad(s, 1, mode="edge")
        sides = q[:-2, 1:-1], q[2:, 1:-1], q[1:-1, :-2], q[1:-1, 2:]
        return np.clip(shade[s] + sum(pair[s, side] for side in sides), 1e-4, 1)

    def place():
        """The dots for `wanted`: the nearest shade plus noise to start from, then the search."""
        start = wanted + noise
        distance = [np.where(bits >> np.uint64(i) & np.uint64(1), ((start - lab[i]) ** 2).sum(-1), np.inf)
                    for i in range(64)]
        s = np.stack(distance, -1).argmin(-1).astype(np.uint8)
        goal_light = light_from_n(n_from_lab(wanted)).astype(np.float32).astype(float).reshape(-1, 3)
        slope = lab_slope(goal_light)
        goal = np.einsum("nij,nj->ni", slope, goal_light)
        for _ in range(3):                                  # the glass depends on the pattern, so look again each time
            gain = glass_gain(reflected(s)).reshape(-1, 3)
            M = np.ascontiguousarray(np.einsum("nij,jk,nk->nik", slope, XYZ_TO_RGB * D65, gain))
            if search(shade, pair, 64, s, order, H, W, *EYE_LIGHTNESS, *EYE_COLOR, 6, bits.reshape(-1), M, goal) < 0:
                raise MemoryError
        return s

    s = place()
    # The search trades a little redness for less grain. So once more, asking for what is missing.
    shown = lab_from_n(through_glass(unwiden(blur(widen(reflected(s)), 4))))
    asked = lab_from_n(unwiden(blur(widen(n_from_lab(wanted)), 4)))
    wanted[..., 1] += np.clip(asked[..., 1] - shown[..., 1], 0, 12)
    return place()


def preview(s, kind):
    """How the picture will look, 1.6 x brighter, so that the panel's white is not a dark grey on a monitor."""
    v = np.clip(light_from_n(n_from_lab(frame(kind)[0]))[s] * 1.6, 0, 1)
    v = np.where(v > 0.0031308, 1.055 * v ** (1 / 2.4) - 0.055, 12.92 * v)
    return Image.fromarray((v * 255).astype(np.uint8)).resize((800, 600), Image.NEAREST)
