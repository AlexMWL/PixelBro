from PIL import Image, ImageDraw
import numpy as np
import math
import random

width = 320
height = 320
total_frames = 36
frame_duration_ms = 50
sky_height = int(height * 0.75)

# Precompute background gradient (static)
bg_pixels = []
sky_top = (150, 200, 240)
sky_bottom = (220, 230, 250)
ground_top = (180, 120, 60)
ground_bottom = (140, 90, 30)

for y in range(height):
    if y < sky_height:
        ratio = y / (sky_height - 1)
        r = int(sky_top[0] * (1 - ratio) + sky_bottom[0] * ratio)
        g = int(sky_top[1] * (1 - ratio) + sky_bottom[1] * ratio)
        b = int(sky_top[2] * (1 - ratio) + sky_bottom[2] * ratio)
    else:
        ratio = (y - sky_height) / (height - sky_height - 1)
        r = int(ground_top[0] * (1 - ratio) + ground_bottom[0] * ratio)
        g = int(ground_top[1] * (1 - ratio) + ground_bottom[1] * ratio)
        b = int(ground_top[2] * (1 - ratio) + ground_bottom[2] * ratio)
    bg_pixels.extend([(r, g, b)] * width)

bg = Image.new('RGB', (width, height))
bg.putdata(bg_pixels)

# Precompute particle paths
num_particles = 10
particles = []
for _ in range(num_particles):
    x = random.randint(width // 2 - 50, width // 2 + 50)
    y = random.randint(height * 3 // 4 - 50, height * 3 // 4)
    vx = random.uniform(-0.5, 0.5)
    vy = random.uniform(-0.5, 0.5)
    particles.append([x, y, vx, vy])

frames = []
base_points = [
    (width//2 - 80, height*3//4),
    (width//2 + 80, height*3//4),
    (width//2, height//5)
]

for frame_index in range(total_frames):
    img = bg.copy()
    draw = ImageDraw.Draw(img)
    
    # Calculate pulse factor for smooth animation
    t = frame_index / total_frames * math.pi * 2
    pulse_factor = 1 + 0.1 * math.sin(t)
    
    # Draw mountain layers with slight offsets (stonework effect)
    colors = [(120, 120, 120), (190, 130, 50), (60, 180, 180)]
    for i in range(3):
        layer_points = []
        for x, y in base_points:
            dx = x - width//2
            dy = y - height*3//4
            new_x = width//2 + dx * pulse_factor
            new_y = height*3//4 + dy * pulse_factor
            layer_points.append((new_x, new_y))
        
        # Offset each layer slightly for depth
        offset_x = 2 * (i - 1)
        layer_points = [(x + offset_x, y) for x, y in layer_points]
        
        draw.polygon(layer_points, fill=colors[i])
    
    # Draw particles with smooth motion
    for p in particles:
        x = int(p[0] + p[2] * frame_index)
        y = int(p[1] + p[3] * frame_index)
        if 0 < x < width and 0 < y < height:
            draw.ellipse((x-2, y-2, x+2, y+2), fill=(255, 255, 255, 100))
    
    frames.append(img)

frames[0].save(
    'out.gif',
    save_all=True,
    append_images=frames[1:],
    duration=frame_duration_ms,
    loop=0
)