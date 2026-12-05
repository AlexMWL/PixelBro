import numpy as np
from PIL import Image
import random
import math

width = height = 768
center_x, center_y = width // 2, height // 2

x = np.arange(width)
y = np.arange(height)
X, Y = np.meshgrid(x, y)

dist = np.sqrt((X - center_x)**2 + (Y - center_y)**2)
max_dist = dist.max()
normalized_dist = dist / max_dist if max_dist > 0 else np.zeros_like(dist)

center_color = [50, 60, 80]
edge_color = [70, 80, 90]
background = np.zeros((height, width, 3), dtype=np.uint8)
for i in range(3):
    background[..., i] = (center_color[i] + (edge_color[i] - center_color[i]) * normalized_dist).astype(np.uint8)

theta = np.arctan2(Y - center_y, X - center_x)
petal_intensity = np.zeros_like(dist)
for _ in range(5):
    freq = random.randint(8, 16)
    amp = random.uniform(0.1, 0.2)
    petal_intensity += amp * np.sin(freq * theta)

orange_factor = (np.clip(petal_intensity, 0.2, None) - 0.2) / (1.0 - 0.2)
orange_factor = np.clip(orange_factor, 0, 1)

bg_r, bg_g, bg_b = background[..., 0], background[..., 1], background[..., 2]
r_new = bg_r + (255 - bg_r) * orange_factor
g_new = bg_g + (64 - bg_g) * orange_factor
b_new = bg_b + (-bg_b) * orange_factor

result = np.stack((np.clip(r_new, 0, 255).astype(np.uint8),
                   np.clip(g_new, 0, 255).astype(np.uint8),
                   np.clip(b_new, 0, 255).astype(np.uint8)), axis=-1)

noise = np.random.normal(0, 3, (width, height, 3))
result = np.clip(result + noise, 0, 255).astype(np.uint8)
img = Image.fromarray(result)
img.save('out.png')