"""Convert uploaded site images to bounded, passive browser resources."""

import re
from io import BytesIO
from xml.etree import ElementTree as ET

from kf_oj.contracts.site import SITE_IMAGE_BYTE_LIMIT, SiteImageKind
from kf_oj.infra.raster import decode_raster

PNG = "image/png"
SVG = "image/svg+xml"
WEBP = "image/webp"
ICO_TYPES = ("image/x-icon", "image/vnd.microsoft.icon")
SITE_IMAGE_TYPES = {"logo": (PNG, SVG, WEBP), "favicon": (PNG, SVG, *ICO_TYPES)}
RASTER_FORMATS = {PNG: "PNG", WEBP: "WEBP", **dict.fromkeys(ICO_TYPES, "ICO")}
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
SVG_PREFIX = f"{{{SVG_NAMESPACE}}}"
SVG_TAGS = frozenset(
    """
    svg g defs title desc path rect circle ellipse line polyline polygon
    linearGradient radialGradient stop clipPath mask text tspan
""".split()
)
SVG_ATTRIBUTES = frozenset(
    """
    id viewBox width height x y x1 y1 x2 y2 cx cy r rx ry fx fy fr dx dy d points
    preserveAspectRatio transform opacity fill fill-opacity fill-rule stroke stroke-width
    stroke-opacity stroke-linecap stroke-linejoin stroke-miterlimit stroke-dasharray
    stroke-dashoffset color offset stop-color stop-opacity gradientUnits gradientTransform
    spreadMethod clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits
    font-family font-size font-weight letter-spacing text-anchor dominant-baseline role aria-label
""".split()
)
SVG_PAINT = {"fill", "stroke", "stop-color", "color", "clip-path", "mask"}
COLOR = re.compile(r"(?:#[0-9a-fA-F]{3,8}|[a-zA-Z]+|(?:rgba?|hsla?)\([0-9., %/+\-]+\))")
LOCAL_REFERENCE = re.compile(r"url\(#[a-zA-Z0-9_.:-]+\)")


def _static_svg(content: bytes) -> bytes:
    try:
        text = content.decode("utf-8-sig")
        if "<!DOCTYPE" in text:
            raise ValueError("SVG document types are disabled")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("invalid SVG") from exc
    if root.tag not in {"svg", f"{SVG_PREFIX}svg"}:
        raise ValueError("invalid SVG root")

    stack = [(root, 1)]
    count = 0
    while stack:
        element, depth = stack.pop()
        count += 1
        if count > 2048 or depth > 32:
            raise ValueError("SVG is too complex")
        element.tag = element.tag.removeprefix(SVG_PREFIX)
        if element.tag not in SVG_TAGS or not SVG_ATTRIBUTES.issuperset(element.attrib):
            raise ValueError("SVG contains unsupported elements or attributes")
        for name in SVG_PAINT.intersection(element.attrib):
            value = element.attrib[name].strip()
            if COLOR.fullmatch(value):
                continue
            if name in {"fill", "stroke", "clip-path", "mask"} and LOCAL_REFERENCE.fullmatch(value):
                continue
            raise ValueError("SVG contains unsupported paint or references")
        stack.extend((child, depth + 1) for child in element)
    root.set("xmlns", SVG_NAMESPACE)
    return ET.tostring(root, encoding="utf-8")


def normalize_site_image(kind: SiteImageKind, media_type: str, content: bytes) -> tuple[str, bytes]:
    if not 0 < len(content) <= SITE_IMAGE_BYTE_LIMIT or media_type not in SITE_IMAGE_TYPES[kind]:
        raise ValueError("invalid site image")
    if media_type == SVG:
        return SVG, _static_svg(content)
    edge = 512 if kind == "logo" else 256
    image = decode_raster(content, RASTER_FORMATS[media_type], (edge, edge))
    output = BytesIO()
    image.save(output, "PNG")
    return PNG, output.getvalue()
