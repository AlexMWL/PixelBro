import math
from PIL import Image, ImageDraw
import random

SIZE = 400
TOTAL_FRAMES = 36
DURATION_MS = 50

base_background = Image.new('RGB', (SIZE, SIZE))
draw_bg = ImageDraw.Draw(base_background)

sky_top = (26, 59, 94)
sky_bottom = (135, 206, 250)
ground_top = (111, 78, 55)
ground_bottom = (156, 187, 109)

for y in range(SIZE):
    if y < SIZE // 2:
        ratio = y / (SIZE // 2)
        r = sky_top[0] + (sky_bottom[0] - sky_top[0]) * ratio
        g = sky_top[1] + (sky_bottom[1] - sky_top[1]) * ratio
        b = sky_top[2] + (sky_bottom[2] - sky_top[2]) * ratio
    else:
        ratio = (y - SIZE // 2) / (SIZE // 2)
        r = ground_top[0] + (ground_bottom[0] - ground_top[0]) * ratio
        g = ground_top[1] + (ground_bottom[1] - ground_top[1]) * ratio
        b = ground_top[2] + (ground_bottom[2] - ground_top[2]) * ratio
    for x in range(SIZE):
        base_background.putpixel((x, y), (int(r), int(g), int(b)))

random.seed(42)
initial_angles = [random.uniform(0, 2 * math.pi) for _ in range(30)]
center = (SIZE // 2, SIZE // 2)

frames = []
for frame_index in range(TOTAL_FRAMES):
    t = frame_index / (TOTAL_FRAMES - 1)
    scale = math.sin(math.pi * t)
    
    img = base_background.copy()
    draw = ImageDraw.Draw(img)
    
    ring_radii = [20, 40, 60, 80, 100]
    for r in ring_radii:
        current_r = r * scale
        if current_r < 5: 
            continue
            
        color = (74, 74, 74) if r < 40 else (199, 93, 27) if r < 80 else (248, 233, 166)
        
        for angle_deg in range(0, 360, 36):
            angle_rad = math.radians(angle_deg)
            x = center[0] + current_r * math.cos(angle_rad)
            y = center[1] + current_r * math.sin(angle_rad)
            draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=color)
    
    for i in range(30):
        angle = initial_angles[i] + frame_index * 0.1
        radius = random.uniform(5, 20)
        x = center[0] + radius * math.cos(angle)
        y = center[1] + radius * math.sin(angle)
        draw.ellipse((x - 1, y - 1, x + 1, y + 1), fill=(200, 200, 200))
    
    frames.append(img)

frames[0].save('out.gif', save_all=True, append_images=frames[1:], duration=DURATION_MS, loop=0)