import math
import random
from PIL import Image, ImageDraw

size = 400
num_frames = 48
duration = 60
frames = []

def create_base(size):
    img = Image.new('RGB', (size, size))
    draw = ImageDraw.Draw(img)
    top_color = (30, 70, 150)
    bottom_color = (200, 140, 50)
    for y in range(size):
        r = int(top_color[0] + (bottom_color[0] - top_color[0]) * y / size)
        g = int(top_color[1] + (bottom_color[1] - top_color[1]) * y / size)
        b = int(top_color[2] + (bottom_color[2] - top_color[2]) * y / size)
        draw.line((0, y, size, y), fill=(r, g, b))
    return img

base = create_base(size)

for i in range(num_frames):
    img = base.copy()
    draw = ImageDraw.Draw(img)
    
    # Volcanic crater
    crater_radius = 65 + int(10 * math.sin(i / num_frames * math.pi))
    draw.ellipse((size//2 - crater_radius, size*3//4, size//2 + crater_radius, size), fill=(180, 40, 40))
    
    # Lava flow (first half)
    if i < 24:
        lava_y = size * 3 // 4 - int(50 * math.sin(i / 24 * math.pi))
        draw.ellipse((size//2 - 40, lava_y, size//2 + 40, lava_y + 80), fill=(255, 120, 50))
    
    # Ash particles
    for _ in range(35):
        x = random.randint(size//4, 3*size//4)
        y = (size - i * 3) % size
        draw.ellipse((x-1, y-1, x+1, y+1), fill=(240, 240, 240))
    
    # Flower bloom (second half)
    if i >= 24:
        progress = (i - 24) / (num_frames - 24)
        r = int(255 * (1 - progress) + 70 * progress)
        g = int(100 * (1 - progress) + 200 * progress)
        b = int(0 * (1 - progress) + 230 * progress)
        
        for j in range(6):
            angle = i * 0.08 + math.pi/3 * j
            radius = 45 + int(20 * math.sin(i / num_frames * math.pi))
            x1 = size//2 + int(radius * math.cos(angle))
            y1 = size*3//4 - int(radius * math.sin(angle))
            draw.ellipse((x1-8, y1-8, x1+8, y1+8), fill=(r, g, b))
    
    frames.append(img)

frames[0].save('out.gif', save_all=True, append_images=frames[1:], duration=duration, loop=0)