"""Eclipse. Edit this file to change the animation, then run python demo.py take.mp4."""
from math import cos, isqrt, sin, tau

WIDTH, HEIGHT, FPS = 640, 360, 24
DURATION = 4
SKY = (12, 22, 46)
SUN = (255, 181, 96)
MOON = (22, 37, 69)
MINT = (106, 229, 205)


def disc(image, x, y, radius, color):
    """Draw a clipped circle with one RGB span per scanline."""
    for row in range(max(0, y - radius), min(HEIGHT, y + radius + 1)):
        half = isqrt(radius ** 2 - (row - y) ** 2)
        left, right = max(0, x - half), min(WIDTH, x + half + 1)
        if left < right:
            start = (row * WIDTH + left) * 3
            image[start:start + (right - left) * 3] = bytes(color) * (right - left)


def frames():
    """Yield packed RGB24 frames. The first frame also follows the last one."""
    cx, cy = WIDTH // 2, HEIGHT // 2
    sky = bytearray(bytes(SKY) * (WIDTH * HEIGHT))
    for i in range(108):
        disc(sky, i * 173 % WIDTH, i * i * 31 % HEIGHT, i % 2, (88, 116, 152))
    for radius in range(131, 79, -1):
        glow = ((131 - radius) / 51) ** 3
        color = tuple(round(a + (b - a) * glow) for a, b in zip(SKY, (158, 72, 58)))
        disc(sky, cx, cy, radius, color)
    disc(sky, cx, cy, 78, SUN)

    length = FPS * DURATION
    for index in range(length):
        image = sky.copy()
        phase = tau * index / length
        # Ease the moon across the sun and back over one loop.
        disc(image, cx + round(226 * cos(phase)), cy - 12, 71, MOON)
        for i in range(24, -1, -1):
            angle = 2 * phase - i * 0.024
            x = cx + round(255 * cos(angle))
            y = cy + round(142 * sin(angle))
            disc(image, x, y, 7 if i == 0 else 4 - i // 7, MINT)
        yield image
