"""Render the original brand icon: a switch port with a selection mark."""

from pathlib import Path

from PIL import Image, ImageDraw

TARGET = Path("custom_components/unifi_port_profile/brand")
SCALE = 4


def render(size: int) -> Image.Image:
    """Draw oversized and scale down for smooth edges."""
    unit = size * SCALE / 256
    image = Image.new("RGBA", (size * SCALE, size * SCALE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def box(x1: int, y1: int, x2: int, y2: int, *, radius: int, color: str) -> None:
        draw.rounded_rectangle(
            [x1 * unit, y1 * unit, x2 * unit, y2 * unit], radius * unit, fill=color
        )

    box(8, 8, 248, 248, radius=44, color="#14532d")
    box(48, 56, 208, 184, radius=14, color="#f0fdf4")
    box(92, 160, 164, 208, radius=10, color="#f0fdf4")
    for x in range(72, 185, 28):
        box(x, 72, x + 10, 108, radius=3, color="#14532d")
    draw.line(
        [(94 * unit, 146 * unit), (118 * unit, 168 * unit), (164 * unit, 124 * unit)],
        fill="#16a34a",
        width=round(16 * unit),
        joint="curve",
    )
    return image.resize((size, size), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    render(256).save(TARGET / "icon.png", optimize=True)
    render(512).save(TARGET / "icon@2x.png", optimize=True)
