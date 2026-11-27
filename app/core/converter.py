import tempfile
from pathlib import Path

import vtracer
from PIL import Image

from .settings import ConversionSettings
from ..image.processor import load_image, enhance_image

# vtracer's own colour precision is not a colour count: it is how far apart two
# *neighbouring* pixels may be and still join the same region.  In a smooth
# gradient every pixel is close to the next, so anything below 8 chains the
# whole gradient (a sky, a sunset) into one flat patch.  We therefore always
# trace at full precision and apply the user's precision ourselves, by reducing
# each channel to 2**bits evenly spaced levels: gradients become bands, and
# quality falls off gradually instead of collapsing below 8.
VTRACER_COLOR_PRECISION = 8


def quantize_channels(img: Image.Image, bits: int) -> Image.Image:
    """Round each colour channel to the nearest of 2**bits levels (alpha kept)."""
    if bits >= 8:
        return img
    top = (1 << max(1, bits)) - 1
    lut = [round(round(v * top / 255) * 255 / top) for v in range(256)]
    identity = list(range(256))
    return img.point(lut * 3 + (identity if img.mode == 'RGBA' else []))


def convert(src: Path, settings: ConversionSettings) -> str:
    """
    Convert a raster image to an SVG string.

    Pipeline:
      1. Load with ICC profile correction (preserves color accuracy).
      2. Apply user-requested contrast / saturation / sharpness.
      3. Colour mode: reduce each channel to color_precision bits
         (see VTRACER_COLOR_PRECISION).
      4. Save the image to a temp PNG so vtracer can read it.
      5. Run vtracer's color-aware multi-layer tracer.
      6. Return the SVG string.

    Note: vtracer's in-memory API (convert_pixels_to_svg) segfaults on
    Python 3.14 due to ABI mismatch in the Rust binding (compiled cp310).
    Using convert_image_to_svg_py with temp files is the stable path.
    """
    img = load_image(src)
    img = enhance_image(img, settings.contrast, settings.saturation, settings.sharpness)

    # Ensure RGB for saving as PNG (vtracer handles transparency internally)
    if img.mode == 'RGBA':
        pass  # vtracer accepts RGBA PNGs fine
    elif img.mode != 'RGB':
        img = img.convert('RGB')

    color_precision = settings.color_precision
    if settings.colormode == 'color':
        img = quantize_channels(img, settings.color_precision)
        color_precision = VTRACER_COLOR_PRECISION

    with tempfile.TemporaryDirectory() as tmp:
        tmp_in = Path(tmp) / "input.png"
        tmp_out = Path(tmp) / "output.svg"

        img.save(str(tmp_in), format='PNG')

        # Positional-only call: vtracer's PyO3 binding (cp310 ABI) crashes on
        # Python 3.14 when kwargs are used due to an incompatible C-API change.
        try:
            vtracer.convert_image_to_svg_py(
                str(tmp_in),
                str(tmp_out),
                settings.colormode,
                settings.hierarchical,
                settings.mode,
                settings.filter_speckle,
                color_precision,
                # 0 switches vtracer to diagonal clustering, which panics
                # (division by zero) on some images, e.g. once sharpened.  At
                # full colour precision 1 gives the same result.
                max(1, settings.layer_difference),
                settings.corner_threshold,
                settings.length_threshold,
                settings.max_iterations,
                settings.splice_threshold,
                settings.path_precision,
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            # A Rust panic arrives as pyo3's PanicException, a BaseException:
            # callers catching Exception would miss it (the GUI thread would
            # die silently and the app would wait forever).
            raise RuntimeError(f'vtracer: {exc}') from exc

        return tmp_out.read_text(encoding='utf-8')


def convert_to_file(src: Path, dst: Path, settings: ConversionSettings) -> Path:
    """Convert image to SVG and write it to dst. Returns dst."""
    svg = convert(src, settings)
    dst.write_text(svg, encoding='utf-8')
    return dst
