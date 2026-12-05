import numpy as np
from PIL import Image, ImageDraw
import math
import random

size = 400
frames = 60
duration = 50
center = (200, 200)
max_radius = 180
num_rings = 8
earth_colors = [
    (180, 100, 40),   # deep brown inner
    (200, 130, 50),   # dark ochre
    (220, 160, 70),   # medium ochre
    (240, 190, 100)   # bright ochre outer
]
pale_blue = (173, 216, 230)

# Precompute background gradient once
sky_top = np.array([245, 228, 211])
sky_bottom = np.array([232, 201, 161])
ground_bottom = np.array([183, 110, 81])
bg = np.zeros((size, size, 3), dtype=np.uint8)
for y in range(size):
    if y < size * 0.6:
        frac = y / (size * 0.6)
        color = sky_top + (sky_bottom - sky_top) * frac
    else:
        frac = (y - size * 0.6) / (size * 0.4)
        color = sky_bottom + (ground_bottom - sky_bottom) * frac
    bg[y, :] = color.astype(np.uint8)

frames_list = []
for i in range(frames):
    img = Image.fromarray(bg.copy())
    draw = ImageDraw.Draw(img)
    
    # Background clouds with subtle movement
    cloud_offset_x = 50 + (i % 40) * 2.5
    for _ in range(3):
        x = int(cloud_offset_x + random.randint(-10, 10))
        y = random.randint(10, int(size*0.6))
        draw.ellipse((x-8, y-4, x+8, y+4), fill=(245, 245, 245), outline=None)
    
    # Flower animation
    t = i / frames
    scale_factor = 0.7 * (1 + math.cos(2 * math.pi * t)) + 0.3
    step = max_radius / num_rings
    
    for j in range(num_rings):
        r_outer = (j+1) * step
        current_r = int(r_outer * scale_factor)
        
        # Shimmer effect with time-dependent offset
        shimmer_offset = 2 * math.sin(5 * t + j * 0.1)
        x_offset = int(shimmer_offset * math.cos(j))
        y_offset = int(shimmer_offset * math.sin(j))
        
        if (i % frames) in [15, 16, 17] and j == num_rings - 1:
            color = pale_blue
        else:
            color = earth_colors[j % len(earth_colors)]
        
        # Draw ring with subtle distortion
        draw.ellipse(
            (
                center[0] - current_r + x_offset,
                center[1] - current_r + y_offset,
                center[0] + current_r + x_offset,
                center[1] + current_r + y_offset
            ),
            outline=color, width=2
        )
    
    # Add subtle glow during blue flash
    if (i % frames) in [15, 16, 17]:
        for _ in range(3):
            angle = random.uniform(0, math.pi * 2)
            radius = 4 + random.random() * 8
            x = center[0] + int(radius * math.cos(angle))
            y = center[1] + int(radius * math.sin(angle))
            draw.ellipse((x-1, y-1, x+1, y+1), fill=pale_blue)
    
    frames_list.append(img)

frames_list[0].save('out.gif', save_all=True, append_images=frames_list[1:], duration=duration, loop=0)