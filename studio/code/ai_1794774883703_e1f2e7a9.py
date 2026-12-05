from PIL import Image, ImageDraw
import numpy as np
import math
import random

WIDTH = 768
HEIGHT = 768

# Base gradient: deep blue to slightly lighter blue
base_img = Image.new('RGB', (WIDTH, HEIGHT))
draw_base = ImageDraw.Draw(base_img)
color_top = (10, 25, 47)
color_bottom = (13, 59, 102)

for y in range(HEIGHT):
    t = y / (HEIGHT - 1)
    r = int(color_top[0] * (1 - t) + color_bottom[0] * t)
    g = int(color_top[1] * (1 - t) + color_bottom[1] * t)
    b = int(color_top[2] * (1 - t) + color_bottom[2] * t)
    draw_base.line((0, y, WIDTH - 1, y), fill=(r, g, b))

# Color palette
palette_blue = [(10, 25, 47), (13, 59, 102)]
palette_gold = [(196, 168, 92), (212, 175, 55)]

img = base_img.copy()
draw = ImageDraw.Draw(img, 'RGBA')

# Draw overlapping geometric layers
for _ in range(15):
    # Random rectangle parameters
    cx = random.randint(0, WIDTH)
    cy = random.randint(0, HEIGHT)
    w = random.randint(150, 400)
    h = random.randint(150, 400)
    angle = random.uniform(0, math.pi * 2)
    
    # Generate rectangle corners
    points = [
        (cx - w/2, cy - h/2),
        (cx + w/2, cy - h/2),
        (cx + w/2, cy + h/2),
        (cx - w/2, cy + h/2)
    ]
    
    # Rotate points
    rotated = []
    for x, y in points:
        nx = (x - cx) * math.cos(angle) - (y - cy) * math.sin(angle) + cx
        ny = (x - cx) * math.sin(angle) + (y - cy) * math.cos(angle) + cy
        rotated.append((nx, ny))
    
    # Choose color and opacity
    if random.random() < 0.6:
        color = palette_blue[random.randint(0, 1)]
    else:
        color = palette_gold[random.randint(0, 1)]
    alpha = random.randint(30, 80)
    
    draw.polygon(rotated, fill=(*color, alpha))

# Add subtle noise texture
img_array = np.array(img)
noise = np.random.randint(-5, 6, (HEIGHT, WIDTH)).astype(np.int16)
for i in range(3):
    img_array[:,:,i] = np.clip(img_array[:,:,i] + noise, 0, 255).astype(np.uint8)
img = Image.fromarray(img_array)

# Draw tiny drifting particles
draw = ImageDraw.Draw(img, 'RGBA')
for _ in range(180):
    x = random.randint(0, WIDTH - 1)
    y = random.randint(0, HEIGHT - 1)
    size = random.choice([1, 2])
    color = (random.randint(200, 220), random.randint(170, 180), random.randint(50, 60))
    draw.ellipse((x - size, y - size, x + size, y + size), fill=(*color, 40))

# Save the final image
img.save('out.png')