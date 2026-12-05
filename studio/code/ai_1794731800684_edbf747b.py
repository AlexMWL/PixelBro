import math
from PIL import Image, ImageDraw, ImageFilter
import numpy as np
import random

width = height = 768
img = Image.new('RGB', (width, height), color=(0, 0, 0))
draw = ImageDraw.Draw(img)

start_color = (25, 45, 135)
end_color = (220, 160, 35)

def get_color(y):
    t = y / height
    r = int(start_color[0] * (1 - t) + end_color[0] * t)
    g = int(start_color[1] * (1 - t) + end_color[1] * t)
    b = int(start_color[2] * (1 - t) + end_color[2] * t)
    return (r, g, b)

shards = []
n_shards = 180
for _ in range(n_shards):
    cx = random.randint(50, width - 50)
    cy = random.randint(50, height - 50)
    
    n_vertices = random.randint(3, 8)
    base_radius = random.uniform(15, 85)
    vertices = []
    for i in range(n_vertices):
        angle = i * (2 * math.pi / n_vertices) + random.uniform(-math.pi/6, math.pi/6)
        radius = base_radius + random.uniform(-base_radius*0.4, base_radius*0.4)
        x = cx + radius * math.cos(angle)
        y = cy + radius * math.sin(angle)
        vertices.append((x, y))
    
    theta = random.uniform(-math.pi/6, math.pi/6)
    rotated_vertices = []
    for (x, y) in vertices:
        dx, dy = x - cx, y - cy
        nx = dx * math.cos(theta) - dy * math.sin(theta) + cx
        ny = dx * math.sin(theta) + dy * math.cos(theta) + cy
        rotated_vertices.append((nx, ny))
    
    avg_y = sum(y for (x, y) in rotated_vertices) / n_vertices
    color = get_color(avg_y)
    shards.append((rotated_vertices, color, avg_y))

shards.sort(key=lambda x: x[2])

for vertices, color, _ in shards:
    dx = random.randint(-1, 1)
    dy = random.randint(-1, 1)
    shadow_vertices = [(x + dx, y + dy) for (x, y) in vertices]
    shadow_color = tuple(max(0, int(c * 0.85)) for c in color)
    
    draw.polygon(shadow_vertices, fill=shadow_color)
    draw.polygon(vertices, fill=color)

img = img.filter(ImageFilter.GaussianBlur(radius=1))
img.save('out.png')