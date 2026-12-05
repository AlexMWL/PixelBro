import numpy as np
from PIL import Image
import math
import random

WIDTH = 768
HEIGHT = 768
NUM_PARTICLES = 5000

# Create a light gradient background (muted blues/greys)
img_array = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
bg_start = [50, 60, 70]
bg_end = [80, 90, 100]

for y in range(HEIGHT):
    r_val = bg_start[0] + int((bg_end[0] - bg_start[0]) * y / HEIGHT)
    g_val = bg_start[1] + int((bg_end[1] - bg_start[1]) * y / HEIGHT)
    b_val = bg_start[2] + int((bg_end[2] - bg_start[2]) * y / HEIGHT)
    img_array[y, :, :] = [r_val, g_val, b_val]

# Generate particles with depth layering
particles = []
for _ in range(NUM_PARTICLES):
    x = random.uniform(0, WIDTH)
    y = max(0, min(HEIGHT - 1, int(random.gauss(80, 200))))  # Start near top
    size = random.uniform(1.0, 15.0)  # Larger variation in size
    
    if random.random() < 0.08:  # Higher ochre frequency
        color = (
            random.randint(190, 210),
            random.randint(140, 160),
            random.randint(50, 70)
        )
    else:
        if random.random() < 0.5:
            # Muted blue palette
            r = random.randint(30, 60)
            g = random.randint(40, 70)
            b = random.randint(50, 90)
            color = (r, g, b)
        else:
            # Muted grey palette
            r = random.randint(120, 180)
            g = random.randint(130, 190)
            b = random.randint(140, 200)
            color = (r, g, b)
    
    particles.append((x, y, size, color))

# Sort by vertical position to create depth layers (bottom first)
particles.sort(key=lambda p: -p[1])

for x, y, size, color in particles:
    if size < 0.5:
        continue
    
    # Draw particle with Gaussian falloff for smooth gradients
    r = max(0.5, size)
    x0, y0 = int(x), int(y)
    
    xmin = max(0, x0 - int(r))
    xmax = min(WIDTH, x0 + int(r))
    ymin = max(0, y0 - int(r))
    ymax = min(HEIGHT, y0 + int(r))
    
    for i in range(xmin, xmax):
        for j in range(ymin, ymax):
            dx = i - x0
            dy = j - y0
            d_sq = dx*dx + dy*dy
            
            if d_sq < r*r:
                # Gaussian falloff instead of linear
                weight = math.exp(-d_sq / (2 * r*r))
                
                cr, cg, cb = img_array[j, i]
                new_r = min(255, max(0, int(cr * (1 - weight) + color[0] * weight)))
                new_g = min(255, max(0, int(cg * (1 - weight) + color[1] * weight)))
                new_b = min(255, max(0, int(cb * (1 - weight) + color[2] * weight)))
                
                img_array[j, i] = [new_r, new_g, new_b]

img = Image.fromarray(img_array)
img.save('out.png')